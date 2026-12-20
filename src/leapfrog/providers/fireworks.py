"""Fireworks open-weight models through the OpenAI-compatible chat completions API.

Reliability: every request has a timeout; connection errors, timeouts, 408/409/425/429 and
5xx are retried with exponential backoff and jitter, honouring Retry-After. A bad key or an
unknown model is fatal (every later call would fail the same way); a rejected prompt fails
only its file. The key is read from FIREWORKS_API_KEY and never logged.
"""

from __future__ import annotations

import asyncio
import os
import random
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import httpx

from leapfrog.errors import ConfigError, ProviderError
from leapfrog.providers.base import Completion, CompletionRequest

API_KEY_ENV = "FIREWORKS_API_KEY"
BASE_URL_ENV = "FIREWORKS_BASE_URL"
DEFAULT_BASE_URL = "https://api.fireworks.ai/inference/v1"
CHAT_PATH = "/chat/completions"
DEFAULT_TIMEOUT_SECONDS = 120.0
CONNECT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 4
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0
RETRY_AFTER_CAP_SECONDS = 60.0
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
TEMPERATURE = 0.0  # migrations should be reproducible, not creative
FINISH_TRUNCATED = "length"

Sleep = Callable[[float], Awaitable[None]]


class FireworksProvider:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get(API_KEY_ENV, "")
        if not key.strip():
            raise ConfigError(
                f"{API_KEY_ENV} is not set. Create a key at fireworks.ai (Account > API Keys), "
                f"export {API_KEY_ENV}=..., or run with --provider fake."
            )
        if timeout_seconds <= 0:
            raise ConfigError("--timeout must be a positive number of seconds.")
        if max_retries < 0:
            raise ConfigError("--retries cannot be negative.")
        self._max_retries = max_retries
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not security
        self._client = httpx.AsyncClient(
            base_url=base_url or os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL,
            headers={"Authorization": f"Bearer {key.strip()}", "Content-Type": "application/json"},
            timeout=httpx.Timeout(timeout_seconds, connect=CONNECT_TIMEOUT_SECONDS),
            transport=transport,
        )

    @property
    def name(self) -> str:
        return "fireworks"

    async def complete(self, request: CompletionRequest) -> Completion:
        payload = build_payload(request)
        response, attempts = await self._post_with_retries(payload, request.model)
        return replace(parse_completion(response, request.model), http_attempts=attempts)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post_with_retries(self, payload: dict[str, Any], model: str) -> tuple[dict[str, Any], int]:
        for attempt in range(self._max_retries + 1):
            last = attempt == self._max_retries
            try:
                response = await self._client.post(CHAT_PATH, json=payload)
            except httpx.TimeoutException as exc:
                if last:
                    raise ProviderError("Fireworks timed out after retries. Re-run, or raise --timeout.") from exc
                await self._sleep(self._backoff(attempt))
                continue
            except httpx.TransportError as exc:
                if last:
                    raise ProviderError(
                        "Could not reach Fireworks after retries. Check the network and re-run.", fatal=True
                    ) from exc
                await self._sleep(self._backoff(attempt))
                continue
            if response.status_code in RETRYABLE_STATUS and not last:
                await self._sleep(retry_delay(response, self._backoff(attempt)))
                continue
            return _checked_json(response, model), attempt + 1
        raise AssertionError("unreachable: the last attempt always returns or raises")  # pragma: no cover

    def _backoff(self, attempt: int) -> float:
        ceiling = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2**attempt)
        return self._rng.uniform(ceiling / 2, ceiling)


def build_payload(request: CompletionRequest) -> dict[str, Any]:
    return {
        "model": request.model,
        "messages": [{"role": message.role, "content": message.content} for message in request.messages],
        "max_tokens": request.max_output_tokens,
        "temperature": TEMPERATURE,
    }


def retry_delay(response: httpx.Response, fallback: float) -> float:
    header = response.headers.get("retry-after", "")
    try:
        seconds = float(header)
    except ValueError:
        return fallback
    return min(max(seconds, 0.0), RETRY_AFTER_CAP_SECONDS)


def _checked_json(response: httpx.Response, model: str) -> dict[str, Any]:
    status = response.status_code
    if status == httpx.codes.UNAUTHORIZED:
        raise ProviderError(f"Fireworks rejected the key in {API_KEY_ENV}. Check it and re-run.", fatal=True)
    if status == httpx.codes.FORBIDDEN:
        raise ProviderError(
            f"This key cannot use {model!r} (403). Check the account's credits and model access.", fatal=True
        )
    if status == httpx.codes.NOT_FOUND:
        raise ProviderError(f"Fireworks has no model {model!r}. Check --model / --escalate-model.", fatal=True)
    if status == httpx.codes.PAYMENT_REQUIRED:
        raise ProviderError("Fireworks says the account is out of credits (402). Add credits and re-run.", fatal=True)
    if status == httpx.codes.TOO_MANY_REQUESTS:
        raise ProviderError("Still rate limited after retries. Lower --workers or wait a minute.")
    if status >= httpx.codes.BAD_REQUEST:
        raise ProviderError(f"Fireworks returned {status}: {_reason(response)}")
    try:
        body = response.json()
    except ValueError as exc:
        raise ProviderError("Fireworks returned a response that is not JSON. Re-run.") from exc
    if not isinstance(body, dict):
        raise ProviderError("Fireworks returned an unexpected response shape. Re-run.")
    return body


def _reason(response: httpx.Response) -> str:
    """The API's own explanation, short, never echoing request headers."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200] or "no details"
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    return str(message)[:200] if message else "no details"


def parse_completion(body: dict[str, Any], requested_model: str) -> Completion:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderError("Fireworks returned no choices. Re-run.")
    choice = choices[0]
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    finish = choice.get("finish_reason")
    if content is None and finish == FINISH_TRUNCATED:
        content = ""  # the model spent the whole output allowance reasoning: a truncated answer, not an error
    if not isinstance(content, str):
        raise ProviderError("Fireworks returned an empty message. Re-run.")
    raw_usage = body.get("usage")
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    reasoning = message.get("reasoning_content") if isinstance(message, dict) else None
    return Completion(
        text=content,
        model=str(body.get("model") or requested_model),
        input_tokens=int(usage.get("prompt_tokens") or 0),
        output_tokens=int(usage.get("completion_tokens") or 0),
        truncated=finish == FINISH_TRUNCATED,
        cost_usd=_reported_cost(usage),
        finish_reason=finish if isinstance(finish, str) else "",
        reasoning=reasoning if isinstance(reasoning, str) else "",
        reasoning_tokens=_detail(usage, "completion_tokens_details", "reasoning_tokens"),
        cached_tokens=_detail(usage, "prompt_tokens_details", "cached_tokens"),
    )


def _detail(usage: dict[str, Any], group: str, key: str) -> int | None:
    details = usage.get(group)
    value = details.get(key) if isinstance(details, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _reported_cost(usage: dict[str, Any]) -> float | None:
    """Fireworks reports the billed cost per call (usage.cost); Nexus Auto picks need it to be priced exactly."""
    cost = usage.get("cost")
    if isinstance(cost, bool) or not isinstance(cost, int | float) or cost < 0:
        return None
    return float(cost)
