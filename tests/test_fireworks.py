import asyncio
import json
import random

import httpx
import pytest

from leapfrog.errors import ConfigError, ProviderError
from leapfrog.prompt import build_messages
from leapfrog.providers.base import CompletionRequest, FileTask
from leapfrog.providers.fireworks import (
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    FireworksProvider,
    build_payload,
    parse_completion,
    retry_delay,
)

KEY = "fw-test-key-not-real"
TASK = FileTask(path="a.py", source="x = 1\n", attempt=0)
REQUEST = CompletionRequest(model="auto", messages=build_messages(TASK), max_output_tokens=256, task=TASK)


def ok_body(content="```python\nx = 2\n```", finish="stop", model="accounts/fireworks/models/glm-5p3"):
    return {
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
    }


def provider(handler, *, retries=2, sleeps=None):
    async def sleep(seconds):
        if sleeps is not None:
            sleeps.append(seconds)

    return FireworksProvider(
        api_key=KEY, max_retries=retries, transport=httpx.MockTransport(handler), sleep=sleep, rng=random.Random(7)
    )


def complete(p):
    async def go():
        try:
            return await p.complete(REQUEST)
        finally:
            await p.aclose()

    return asyncio.run(go())


def test_sends_an_openai_compatible_request_and_parses_usage():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=ok_body())

    completion = complete(provider(handler))
    assert seen["url"] == f"{DEFAULT_BASE_URL}/chat/completions"
    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["body"]["model"] == "auto"
    assert seen["body"]["max_tokens"] == 256
    assert seen["body"]["temperature"] == 0.0
    assert [m["role"] for m in seen["body"]["messages"]] == ["system", "user"]
    assert completion.text.startswith("```python")
    assert completion.model == "accounts/fireworks/models/glm-5p3"
    assert (completion.input_tokens, completion.output_tokens, completion.truncated) == (120, 30, False)


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, 408])
def test_retries_transient_statuses_with_backoff(status):
    calls, sleeps = [], []

    def handler(request):
        calls.append(request)
        return httpx.Response(status) if len(calls) < 3 else httpx.Response(200, json=ok_body())

    completion = complete(provider(handler, sleeps=sleeps))
    assert completion.output_tokens == 30
    assert completion.http_attempts == 3  # the trace shows how many requests one model call took
    assert len(calls) == 3
    assert len(sleeps) == 2
    assert 0.5 <= sleeps[0] <= 1.0
    assert 1.0 <= sleeps[1] <= 2.0


def test_honours_retry_after():
    sleeps, calls = [], []

    def handler(request):
        calls.append(request)
        return (
            httpx.Response(429, headers={"retry-after": "3"})
            if len(calls) == 1
            else httpx.Response(200, json=ok_body())
        )

    complete(provider(handler, sleeps=sleeps))
    assert sleeps == [3.0]


def test_retry_after_is_capped_and_garbage_falls_back():
    assert retry_delay(httpx.Response(429, headers={"retry-after": "9999"}), 1.0) == 60.0
    assert retry_delay(httpx.Response(429, headers={"retry-after": "soon"}), 1.5) == 1.5
    assert retry_delay(httpx.Response(429), 2.5) == 2.5


def test_rate_limit_after_all_retries_fails_only_the_file():
    with pytest.raises(ProviderError, match="rate limited") as info:
        complete(provider(lambda r: httpx.Response(429), retries=1))
    assert not info.value.fatal


@pytest.mark.parametrize(
    ("status", "message"),
    [(401, "rejected the key"), (403, "cannot use"), (404, "no model"), (402, "out of credits")],
)
def test_account_errors_are_fatal_and_never_echo_the_key(status, message):
    with pytest.raises(ProviderError, match=message) as info:
        complete(provider(lambda r: httpx.Response(status, json={"error": {"message": "nope"}})))
    assert info.value.fatal
    assert KEY not in str(info.value)


def test_bad_request_reports_the_api_reason_and_is_not_fatal():
    handler = lambda r: httpx.Response(400, json={"error": {"message": "prompt too long"}})  # noqa: E731
    with pytest.raises(ProviderError, match="400: prompt too long") as info:
        complete(provider(handler))
    assert not info.value.fatal


def test_bad_request_with_plain_text_or_empty_body():
    with pytest.raises(ProviderError, match="400: boom"):
        complete(provider(lambda r: httpx.Response(400, text="boom")))
    with pytest.raises(ProviderError, match="400: no details"):
        complete(provider(lambda r: httpx.Response(400, json={})))


def test_timeouts_retry_then_fail_softly():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderError, match="timed out") as info:
        complete(provider(handler, retries=2))
    assert len(calls) == 3
    assert not info.value.fatal


def test_unreachable_network_is_fatal_after_retries():
    def handler(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(ProviderError, match="Could not reach") as info:
        complete(provider(handler, retries=1))
    assert info.value.fatal


def test_recovers_from_one_dropped_connection():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("blip", request=request)
        return httpx.Response(200, json=ok_body())

    assert complete(provider(handler)).input_tokens == 120


def test_non_json_and_wrong_shapes_are_errors():
    with pytest.raises(ProviderError, match="not JSON"):
        complete(provider(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(ProviderError, match="unexpected response shape"):
        complete(provider(lambda r: httpx.Response(200, json=[1, 2])))
    with pytest.raises(ProviderError, match="no choices"):
        parse_completion({"choices": []}, "auto")
    with pytest.raises(ProviderError, match="empty message"):
        parse_completion({"choices": [{"message": {"content": None}}]}, "auto")


def test_truncation_and_missing_usage_are_reported():
    completion = parse_completion({"choices": [{"message": {"content": "x"}, "finish_reason": "length"}]}, "auto")
    assert completion.truncated
    assert (completion.input_tokens, completion.output_tokens, completion.model) == (0, 0, "auto")


def test_missing_key_explains_how_to_fix(monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    with pytest.raises(ConfigError, match="--provider fake"):
        FireworksProvider()


def test_key_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv(API_KEY_ENV, KEY)
    p = FireworksProvider()
    assert p.name == "fireworks"
    asyncio.run(p.aclose())


@pytest.mark.parametrize(
    ("kwargs", "message"), [({"timeout_seconds": 0}, "--timeout"), ({"max_retries": -1}, "--retries")]
)
def test_invalid_settings_are_rejected(kwargs, message):
    with pytest.raises(ConfigError, match=message):
        FireworksProvider(api_key=KEY, **kwargs)


def test_payload_is_deterministic():
    assert build_payload(REQUEST) == build_payload(REQUEST)


def test_reported_cost_is_read_when_present():
    body = {
        "model": "deepseek-v4p1-flash-1214-ultrafast",
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 32, "completion_tokens": 8, "cost": 2.4e-05},
    }
    assert parse_completion(body, "auto").cost_usd == pytest.approx(2.4e-05)
    body["usage"]["cost"] = "n/a"
    assert parse_completion(body, "auto").cost_usd is None


def test_reasoning_and_cache_details_are_read_when_present():
    body = ok_body()
    body["choices"][0]["message"]["reasoning_content"] = "Config becomes model_config."
    body["usage"]["completion_tokens_details"] = {"reasoning_tokens": 12}
    body["usage"]["prompt_tokens_details"] = {"cached_tokens": 100}
    completion = parse_completion(body, "auto")
    assert completion.reasoning == "Config becomes model_config."
    assert (completion.reasoning_tokens, completion.cached_tokens, completion.finish_reason) == (12, 100, "stop")
    body["usage"]["prompt_tokens_details"] = {"cached_tokens": True}
    assert parse_completion(body, "auto").cached_tokens is None
    assert parse_completion(ok_body(), "auto").reasoning_tokens is None


def test_a_reply_spent_entirely_on_reasoning_is_a_truncated_answer_not_an_error():
    body = {"choices": [{"message": {"content": None, "reasoning_content": "..."}, "finish_reason": "length"}]}
    completion = parse_completion(body, "auto")
    assert (completion.text, completion.truncated) == ("", True)
