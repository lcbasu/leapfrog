import asyncio

import pytest

from leapfrog.errors import BudgetExceededError, ProviderError
from leapfrog.meter import Meter
from leapfrog.pricing import MODEL_PREFIX, Budget
from leapfrog.prompt import build_messages
from leapfrog.providers.base import Completion, CompletionRequest, FileTask

MODEL = f"{MODEL_PREFIX}gpt-oss-120b"
TASK = FileTask(path="a.py", source="x = 1\n", attempt=0)


class Stub:
    def __init__(self, completion=None, error=None):
        self.completion, self.error = completion, error

    @property
    def name(self):
        return "stub"

    async def complete(self, request):
        if self.error:
            raise self.error
        return self.completion

    async def aclose(self):
        return None


def request(max_out=1_000):
    return CompletionRequest(model=MODEL, messages=build_messages(TASK), max_output_tokens=max_out, task=TASK)


def test_billed_calls_settle_at_the_real_cost():
    meter = Meter(Stub(Completion("x", MODEL, 1_000_000, 1_000_000)), Budget(10.0), billed=True)
    asyncio.run(meter.complete(request()))
    assert meter.usage.usd == pytest.approx(0.75)
    assert meter.budget.spent == pytest.approx(0.75)
    assert meter.usage.calls == 1


def test_unbilled_calls_count_tokens_at_zero_dollars():
    meter = Meter(Stub(Completion("x", "fake", 10, 20)), Budget(0.000001), billed=False)
    asyncio.run(meter.complete(request()))
    assert (meter.usage.input_tokens, meter.usage.output_tokens, meter.usage.usd) == (10, 20, 0.0)


def test_missing_usage_is_charged_as_the_worst_case():
    meter = Meter(Stub(Completion("x", MODEL, 0, 0)), Budget(None), billed=True)
    asyncio.run(meter.complete(request(max_out=500)))
    assert meter.usage.output_tokens == 500
    assert meter.usage.input_tokens > 0


def test_failed_calls_release_their_reservation():
    budget = Budget(1.0)
    meter = Meter(Stub(error=ProviderError("boom")), budget, billed=True)
    with pytest.raises(ProviderError):
        asyncio.run(meter.complete(request()))
    assert budget.spent == 0.0
    budget.reserve(0.99)  # nothing is left reserved by the failed call


def test_a_call_whose_worst_case_crosses_the_cap_is_never_sent():
    stub = Stub(Completion("x", MODEL, 1, 1))
    meter = Meter(stub, Budget(0.0000001), billed=True)
    with pytest.raises(BudgetExceededError):
        asyncio.run(meter.complete(request()))
    assert meter.usage.calls == 0


def test_a_reported_cost_wins_over_list_prices():
    # Nexus Auto answers from models with no list price here (e.g. an ultra-fast variant); Fireworks bills usage.cost.
    completion = Completion("x", "deepseek-v4p1-flash-1214-ultrafast", 32, 8, cost_usd=0.000024)
    meter = Meter(Stub(completion), Budget(1.0), billed=True)
    asyncio.run(meter.complete(request()))
    assert meter.usage.usd == pytest.approx(0.000024)
    assert meter.budget.spent == pytest.approx(0.000024)


def test_a_call_that_does_not_fit_waits_for_calls_in_flight_instead_of_stopping():
    # Each worst case is $0.60 of a $1.00 cap, but each call really costs $0.0001: the second waits, then runs.
    class Slow(Stub):
        async def complete(self, request):
            await asyncio.sleep(0.02)
            return Completion("x", MODEL, 1, 1, cost_usd=0.0001)

    budget = Budget(1.0)
    meter = Meter(Slow(), budget, billed=True)
    worst = request(max_out=1_000_000)  # 1M output tokens at $0.60/M is a $0.60 worst case

    async def both():
        return await asyncio.gather(meter.complete(worst), meter.complete(worst))

    assert len(asyncio.run(both())) == 2
    assert budget.spent == pytest.approx(0.0002)
    assert not budget.in_flight


def test_a_call_that_cannot_fit_even_alone_still_stops_at_the_cap():
    meter = Meter(Stub(Completion("x", MODEL, 1, 1)), Budget(0.5), billed=True)
    with pytest.raises(BudgetExceededError):
        asyncio.run(meter.complete(request(max_out=1_000_000)))
