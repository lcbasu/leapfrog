"""The scorecard as text and JSON: the one number first, then how it was reached."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from leapfrog.engine import Scorecard
from leapfrog.portable import portable
from leapfrog.pricing import Usage, estimate_usd

PERCENT = 100


def pct(rate: float) -> str:
    return f"{rate * PERCENT:.1f}%"


def headline(cards: list[Scorecard]) -> str:
    """The one number: share of the v1 test suite passing after Leapfrog vs after the codemod alone."""
    suite = sum(card.suite for card in cards)
    codemod = sum(card.codemod_passed for card in cards)
    leapfrog = sum(card.leapfrog_passed for card in cards)
    minutes = sum(card.swarm_seconds for card in cards) / 60
    repos = "repo" if len(cards) == 1 else "repos"
    return (
        f"Leapfrog {pct(leapfrog / suite if suite else 0)} vs codemod alone {pct(codemod / suite if suite else 0)} "
        f"of {suite} tests passing across {len(cards)} {repos}; swarm wall clock {minutes:.1f} min."
    )


def table(cards: list[Scorecard]) -> str:
    header = f"{'repo':<28}{'tests':>7}{'codemod':>10}{'leapfrog':>10}{'files':>7}{'escal.':>8}{'swarm s':>9}{'usd':>9}  patch"
    rows = [header, "-" * len(header)]
    for card in cards:
        rows.append(
            f"{card.repo:<28}{card.suite:>7}{pct(card.codemod_rate):>10}{pct(card.leapfrog_rate):>10}"
            f"{card.files_accepted:>4}/{card.files_sent:<2}{card.files_escalated:>8}{card.swarm_seconds:>9.1f}"
            f"{card.usd:>9.4f}  {'written' if card.patch else 'withheld (tests failing)'}"
        )
    return "\n".join(rows)


def cost_line(cards: list[Scorecard], price_model: str, *, billed: bool = False) -> str:
    """A billed run reports what it spent; a fake run prices its estimated tokens at `price_model`."""
    usage = Usage(
        calls=sum(card.calls for card in cards),
        input_tokens=sum(card.input_tokens for card in cards),
        output_tokens=sum(card.output_tokens for card in cards),
    )
    tokens = f"{usage.calls} model calls, {usage.input_tokens:,} input + {usage.output_tokens:,} output tokens"
    if billed:
        return f"{tokens}; spent ${sum(card.usd for card in cards):.4f}."
    return f"{tokens}; at {price_model} prices that is ${estimate_usd(usage, price_model):.4f}."


def write_json(cards: list[Scorecard], path: Path) -> None:
    """Paths inside (the patch) are written relative to the JSON's folder, so results can be committed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = portable({"headline": headline(cards), "repos": [asdict(card) for card in cards]}, path.parent)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
