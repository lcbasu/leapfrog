"""The benchmark: real public repos pinned on Pydantic v1, one shared spend cap, one number."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from leapfrog.engine import Options, Scorecard
from leapfrog.errors import LeapfrogError, ProviderError
from leapfrog.events import Sink
from leapfrog.pricing import Budget
from leapfrog.runner import ProviderConfig, run_one
from leapfrog.spec import RepoSpec

DEFAULT_MANIFEST = Path("bench/repos.toml")


@dataclass(slots=True)
class BenchResult:
    cards: list[Scorecard] = field(default_factory=list)
    failures: dict[str, str] = field(default_factory=dict)  # repo -> why it produced no scorecard


async def run_bench(
    specs: list[RepoSpec], options_for: Callable[[RepoSpec], Options], provider_config: ProviderConfig, *sinks: Sink
) -> BenchResult:
    """Repos run one after another so each swarm gets the whole machine and its clock is honest.

    A repo that cannot be set up is reported and skipped; the rest still run. A fatal model
    error (bad key, no credits) or reaching the shared spend cap stops the benchmark: later
    repos would fail the same way.
    """
    budget = Budget(provider_config.max_usd)
    result = BenchResult()
    for spec in specs:
        try:
            card = await run_one(spec, options_for(spec), provider_config, budget, *sinks)
        except LeapfrogError as exc:
            result.failures[spec.name] = str(exc)
            if isinstance(exc, ProviderError) and exc.fatal:
                break
            continue
        result.cards.append(card)
        if card.stopped_by_budget:
            break
    return result
