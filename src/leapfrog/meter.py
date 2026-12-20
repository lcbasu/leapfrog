"""Wraps a provider with the spend cap and token accounting every call goes through."""

from __future__ import annotations

import asyncio
import threading
import time

from leapfrog import telemetry
from leapfrog.errors import BudgetExceededError
from leapfrog.pricing import Budget, Price, Reservation, Usage, price_for, settle_price
from leapfrog.providers.base import Completion, CompletionRequest, Provider, prompt_chars, tokens_for_chars

# Reserve as if every 2 characters were a token: tokenisers never do worse than this on
# source code, so a reservation is a true upper bound on the prompt's cost.
RESERVE_CHARS_PER_TOKEN = 2.0
FREE = Price(input=0.0, output=0.0)
BUDGET_WAIT_REPORTED_SECONDS = 0.01


class Meter:
    """Reserve worst case, call, settle real cost. `billed=False` (the fake) counts tokens at $0."""

    def __init__(self, provider: Provider, budget: Budget, *, billed: bool) -> None:
        self._provider = provider
        self._budget = budget
        self._billed = billed
        self._lock = threading.Lock()
        self._settled: asyncio.Condition | None = None  # created on first use, inside the running loop
        self.usage = Usage()

    @property
    def budget(self) -> Budget:
        return self._budget

    async def complete(self, request: CompletionRequest) -> Completion:
        price = price_for(request.model) if self._billed else FREE
        worst_input = tokens_for_chars(prompt_chars(request.messages), RESERVE_CHARS_PER_TOKEN)
        started = time.monotonic()
        reservation = await self._reserve(price.usd(worst_input, request.max_output_tokens))
        waited = time.monotonic() - started
        with telemetry.chat(request, self._provider.name) as span:
            if waited >= BUDGET_WAIT_REPORTED_SECONDS:
                span.set(leapfrog__budget_wait_seconds=round(waited, 3))
            try:
                completion = await self._provider.complete(request)
            except BaseException:
                self._budget.release(reservation)
                await self._notify()
                raise
            input_tokens = completion.input_tokens or worst_input  # no usage reported: assume the worst
            output_tokens = completion.output_tokens or request.max_output_tokens
            actual = self._actual_usd(request, completion, input_tokens, output_tokens)
            self._budget.settle(reservation, actual)
            with self._lock:
                self.usage.add(input_tokens, output_tokens, actual)
            telemetry.record_completion(span, completion, actual, billed=self._billed)
        await self._notify()
        return completion

    async def _reserve(self, worst_case_usd: float) -> Reservation:
        """Reserve the call's worst case, waiting while calls in flight hold the rest of the cap.

        Worst cases are several times real costs, so with many calls in flight the cap can look
        full when little is spent. A call that does not fit waits for those to settle; the cap
        is reached only when it does not fit with nothing in flight. Spend still never crosses it.
        """
        if self._settled is None:
            self._settled = asyncio.Condition()
        async with self._settled:
            while True:
                try:
                    return self._budget.reserve(worst_case_usd)
                except BudgetExceededError:
                    if not self._budget.in_flight:
                        raise
                await self._settled.wait()

    async def _notify(self) -> None:
        if self._settled is not None:
            async with self._settled:
                self._settled.notify_all()

    def _actual_usd(
        self, request: CompletionRequest, completion: Completion, input_tokens: int, output_tokens: int
    ) -> float:
        """The provider's reported cost when it gives one, else tokens at the answering model's list price."""
        if not self._billed:
            return 0.0
        if completion.cost_usd is not None:
            return completion.cost_usd
        return settle_price(request.model, completion.model).usd(input_tokens, output_tokens)
