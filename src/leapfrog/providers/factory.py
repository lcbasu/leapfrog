"""Pick a provider by name; the only place that knows every backend."""

from __future__ import annotations

from leapfrog.errors import ConfigError
from leapfrog.providers.base import Provider
from leapfrog.providers.fake import FakeProvider
from leapfrog.providers.fireworks import FireworksProvider

PROVIDERS = ("fake", "fireworks")


def make_provider(
    name: str, *, timeout_seconds: float, max_retries: int, fake_latency_seconds: float = 0.0
) -> Provider:
    if name == "fake":
        return FakeProvider(latency_seconds=fake_latency_seconds)
    if name == "fireworks":
        return FireworksProvider(timeout_seconds=timeout_seconds, max_retries=max_retries)
    raise ConfigError(f"Unknown provider {name!r}. Use one of: {', '.join(PROVIDERS)}.")
