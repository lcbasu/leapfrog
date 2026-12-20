"""Token prices, a hard spend cap, and the cost of a run.

Prices are USD per million tokens from fireworks.ai/pricing, read 14 Dec 2026. Nexus Auto
("auto") routes each call to a model billed at that model's serverless rate; when the response
does not name a priced model, the call is charged at the most expensive listed model, so the cap
stays a true upper bound. Fireworks does not say which models the router may pick, so `auto` is
not open-weight-safe and needs an explicit opt-in (see `check_open_weight`).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from leapfrog.errors import BudgetExceededError, ConfigError

MODEL_PREFIX = "accounts/fireworks/models/"
AUTO_MODEL = "auto"
TOKENS_PER_PRICE_UNIT = 1_000_000


@dataclass(frozen=True, slots=True)
class Price:
    input: float  # USD per 1M input tokens
    output: float  # USD per 1M output tokens

    def usd(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens * self.input + output_tokens * self.output) / TOKENS_PER_PRICE_UNIT


PRICES: dict[str, Price] = {
    f"{MODEL_PREFIX}gpt-oss-120b": Price(input=0.15, output=0.60),
    f"{MODEL_PREFIX}deepseek-v4p1-flash": Price(input=0.30, output=1.20),
    f"{MODEL_PREFIX}minimax-m3": Price(input=0.30, output=1.20),
    f"{MODEL_PREFIX}glm-5p3": Price(input=1.40, output=4.40),
    f"{MODEL_PREFIX}qwen4-max": Price(input=1.50, output=4.50),
    f"{MODEL_PREFIX}kimi-k3": Price(input=3.00, output=15.00),
}
WORST_CASE_PRICE = Price(
    input=max(price.input for price in PRICES.values()),
    output=max(price.output for price in PRICES.values()),
)
PRICES[AUTO_MODEL] = WORST_CASE_PRICE

# Models whose weights are public, each with the Hugging Face repo its Fireworks model page links,
# read from fireworks.ai/models/<publisher>/<id> on 14 Dec 2026. Only these may run without opt-in.
# qwen4-max is priced above but left out: its page links no weights and names no license.
OPEN_WEIGHT_MODELS: dict[str, str] = {
    f"{MODEL_PREFIX}gpt-oss-120b": "openai/gpt-oss-120b",
    f"{MODEL_PREFIX}deepseek-v4p1-flash": "deepseek-ai/DeepSeek-V4.1-Flash",
    f"{MODEL_PREFIX}minimax-m3": "MiniMaxAI/MiniMax-M3",
    f"{MODEL_PREFIX}glm-5p3": "zai-org/GLM-5.3",
    f"{MODEL_PREFIX}kimi-k3": "moonshotai/Kimi-K3",
}
ROUTER_WARNING = (
    "warning: --model auto is Fireworks Nexus Auto, which picks a model per call and may route to "
    "models that are not open-weight. This run does not meet an open-weight-only rule."
)


def price_for(model: str) -> Price:
    """The price of a model id; `auto` and unknown router picks use the worst case."""
    if model in PRICES:
        return PRICES[model]
    if f"{MODEL_PREFIX}{model}" in PRICES:
        return PRICES[f"{MODEL_PREFIX}{model}"]
    raise ConfigError(
        f"No price is known for model {model!r}, so cost cannot be tracked. Use one of: {', '.join(sorted(PRICES))}."
    )


def _full_id(model: str) -> str:
    return model if model.startswith(MODEL_PREFIX) or model == AUTO_MODEL else f"{MODEL_PREFIX}{model}"


def check_open_weight(model: str, *, allow_router: bool) -> str | None:
    """Refuse a model that is not known open-weight. Returns a warning when the router is opted into."""
    full = _full_id(model)
    if full in OPEN_WEIGHT_MODELS:
        return None
    if full == AUTO_MODEL:
        if allow_router:
            return ROUTER_WARNING
        raise ConfigError(
            "--model auto (Nexus Auto) may route to models that are not open-weight, so it is off by default. "
            "Pass --allow-router to use it anyway, or pick an open-weight model: "
            f"{', '.join(sorted(OPEN_WEIGHT_MODELS))}."
        )
    raise ConfigError(
        f"Model {model!r} is not on the verified open-weight list, and Leapfrog runs open-weight models only. "
        f"Use one of: {', '.join(sorted(OPEN_WEIGHT_MODELS))}."
    )


def settle_price(requested: str, answered_by: str) -> Price:
    """Charge at the model that answered when it is priced, else at the requested model's price."""
    try:
        return price_for(answered_by)
    except ConfigError:
        return price_for(requested)


@dataclass(frozen=True, slots=True)
class Reservation:
    usd: float


class Budget:
    """A hard cap on spend that holds under concurrency.

    Each call reserves its worst case (full prompt plus the whole output allowance) before
    it is sent and settles to the real cost after. A call whose worst case would cross the
    cap is never sent, so total spend cannot exceed --max-usd even with 100 calls in flight.
    """

    def __init__(self, max_usd: float | None) -> None:
        if max_usd is not None and max_usd <= 0:
            raise ConfigError("--max-usd must be a positive dollar amount, e.g. --max-usd 5.")
        self._max_usd = max_usd
        self._spent = 0.0
        self._reserved = 0.0
        self._lock = threading.Lock()

    @property
    def max_usd(self) -> float | None:
        return self._max_usd

    @property
    def spent(self) -> float:
        with self._lock:
            return self._spent

    @property
    def in_flight(self) -> bool:
        """Whether any reservation is still waiting to settle."""
        with self._lock:
            return self._reserved > 1e-12

    def reserve(self, worst_case_usd: float) -> Reservation:
        with self._lock:
            if self._max_usd is not None and self._spent + self._reserved + worst_case_usd > self._max_usd:
                raise BudgetExceededError(
                    f"Spend cap ${self._max_usd:.2f} reached (${self._spent:.4f} spent, "
                    f"${self._reserved:.4f} in flight); the next call could cost up to ${worst_case_usd:.4f}. "
                    "Re-run with a higher --max-usd to finish the remaining files."
                )
            self._reserved += worst_case_usd
            return Reservation(worst_case_usd)

    def settle(self, reservation: Reservation, actual_usd: float) -> None:
        with self._lock:
            self._reserved -= reservation.usd
            self._spent += actual_usd

    def release(self, reservation: Reservation) -> None:
        """A call that failed before the model billed anything."""
        with self._lock:
            self._reserved -= reservation.usd


@dataclass(slots=True)
class Usage:
    """Running token and dollar totals for one run."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0

    def add(self, input_tokens: int, output_tokens: int, usd: float) -> None:
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.usd += usd


def estimate_usd(usage: Usage, model: str) -> float:
    """What these token counts would cost on `model` (used to price a fake run before a real one)."""
    return price_for(model).usd(usage.input_tokens, usage.output_tokens)
