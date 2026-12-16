import threading

import pytest

from leapfrog.errors import BudgetExceededError, ConfigError
from leapfrog.pricing import (
    AUTO_MODEL,
    MODEL_PREFIX,
    OPEN_WEIGHT_MODELS,
    PRICES,
    ROUTER_WARNING,
    WORST_CASE_PRICE,
    Budget,
    Price,
    Usage,
    check_open_weight,
    estimate_usd,
    price_for,
    settle_price,
)


def test_price_math_is_per_million_tokens():
    assert Price(input=1.0, output=4.0).usd(1_000_000, 500_000) == pytest.approx(3.0)


def test_auto_is_priced_at_the_worst_case():
    assert price_for(AUTO_MODEL) == WORST_CASE_PRICE
    assert all(WORST_CASE_PRICE.input >= p.input and WORST_CASE_PRICE.output >= p.output for p in PRICES.values())


def test_short_model_names_resolve():
    assert price_for("glm-5p3") == PRICES[f"{MODEL_PREFIX}glm-5p3"]


def test_unknown_models_cannot_be_priced():
    with pytest.raises(ConfigError, match="No price"):
        price_for("mystery-model")


def test_settle_uses_the_model_that_answered_when_known():
    cheap = f"{MODEL_PREFIX}gpt-oss-120b"
    assert settle_price(AUTO_MODEL, cheap) == PRICES[cheap]
    assert settle_price(AUTO_MODEL, "router-internal-name") == WORST_CASE_PRICE


def test_budget_blocks_a_call_that_could_cross_the_cap():
    budget = Budget(1.0)
    first = budget.reserve(0.6)
    with pytest.raises(BudgetExceededError, match="Spend cap"):
        budget.reserve(0.5)
    budget.settle(first, 0.1)  # the real cost was far below the reservation
    second = budget.reserve(0.5)
    budget.release(second)
    assert budget.spent == pytest.approx(0.1)


def test_unlimited_budget_never_blocks():
    budget = Budget(None)
    budget.settle(budget.reserve(1e9), 5.0)
    assert budget.max_usd is None
    assert budget.spent == 5.0


@pytest.mark.parametrize("cap", [0, -1])
def test_cap_must_be_positive(cap):
    with pytest.raises(ConfigError, match="positive"):
        Budget(cap)


def test_cap_holds_under_concurrency():
    budget = Budget(1.0)
    granted = []
    lock = threading.Lock()

    def worker():
        try:
            budget.reserve(0.1)
        except BudgetExceededError:
            return
        with lock:
            granted.append(1)

    threads = [threading.Thread(target=worker) for _ in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(granted) == 10


def test_usage_totals_and_estimates():
    usage = Usage()
    usage.add(1_000_000, 0, 0.0)
    usage.add(0, 1_000_000, 0.0)
    assert (usage.calls, usage.input_tokens, usage.output_tokens) == (2, 1_000_000, 1_000_000)
    assert estimate_usd(usage, f"{MODEL_PREFIX}gpt-oss-120b") == pytest.approx(0.75)


def test_open_weight_models_are_priced_and_pass_without_opt_in():
    for model in OPEN_WEIGHT_MODELS:
        assert model in PRICES
        assert check_open_weight(model, allow_router=False) is None
    assert check_open_weight("glm-5p3", allow_router=False) is None  # short names resolve too


def test_models_without_public_weights_are_refused():
    with pytest.raises(ConfigError, match="verified open-weight"):
        check_open_weight("qwen4-max", allow_router=True)


def test_the_router_needs_an_explicit_opt_in():
    with pytest.raises(ConfigError, match="--allow-router"):
        check_open_weight(AUTO_MODEL, allow_router=False)
    assert check_open_weight(AUTO_MODEL, allow_router=True) == ROUTER_WARNING
