"""Wire one run together: provider, spend cap, events, engine. Shared by the CLI, bench and web view."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from leapfrog import telemetry
from leapfrog.engine import Options, Scorecard, Upgrade
from leapfrog.errors import LeapfrogError
from leapfrog.events import Emitter, JsonlRecorder, Sink
from leapfrog.meter import Meter
from leapfrog.pricing import Budget, price_for
from leapfrog.providers.factory import make_provider
from leapfrog.spec import RepoSpec

EVENTS_FILE = "events.jsonl"


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    name: str
    timeout_seconds: float
    max_retries: int
    max_usd: float | None
    fake_latency_seconds: float = 0.0

    @property
    def billed(self) -> bool:
        return self.name != "fake"


async def run_one(
    spec: RepoSpec, options: Options, provider_config: ProviderConfig, budget: Budget, *sinks: Sink
) -> Scorecard:
    """Run one repo. The budget is passed in so a benchmark shares one cap across repos."""
    if provider_config.billed:
        price_for(options.model)  # fail before any work if spend cannot be tracked
        price_for(options.escalate_model)
    provider = make_provider(
        provider_config.name,
        timeout_seconds=provider_config.timeout_seconds,
        max_retries=provider_config.max_retries,
        fake_latency_seconds=provider_config.fake_latency_seconds,
    )
    recorder = JsonlRecorder(options.out_dir / EVENTS_FILE)
    emitter = Emitter(recorder, *sinks)
    trace = telemetry.run(spec.name, model=options.model, escalate_model=options.escalate_model, provider=provider.name)
    try:
        with trace as span:
            card = await Upgrade(spec, options, Meter(provider, budget, billed=provider_config.billed), emitter).run()
            span.set(
                **{
                    "gen_ai.usage.input_tokens": card.input_tokens,
                    "gen_ai.usage.output_tokens": card.output_tokens,
                    "leapfrog.calls": card.calls,
                    "leapfrog.usd": card.usd,
                    "leapfrog.suite": card.suite,
                    "leapfrog.codemod_passed": card.codemod_passed,
                    "leapfrog.leapfrog_passed": card.leapfrog_passed,
                    "leapfrog.green": card.green,
                    "leapfrog.rounds": card.rounds,
                    "leapfrog.files_sent": card.files_sent,
                    "leapfrog.files_accepted": card.files_accepted,
                }
            )
    except LeapfrogError as exc:
        emitter.emit("error", message=str(exc))
        raise
    else:
        emitter.emit("done", scorecard=asdict(card))
        return card
    finally:
        recorder.close()
        await provider.aclose()


def default_dirs(base: Path, name: str) -> tuple[Path, Path, Path]:
    """(workdir, out_dir, clones_dir) for a repo under the Leapfrog state folder."""
    return base / "runs" / name, base / "out" / name, base / "clones"
