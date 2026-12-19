import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from leapfrog import bench, report
from leapfrog.engine import Options, Scorecard
from leapfrog.errors import ProviderError, SandboxError
from leapfrog.runner import ProviderConfig
from leapfrog.spec import RepoSpec

CARD = Scorecard(
    repo="a",
    suite=10,
    codemod_passed=2,
    leapfrog_passed=9,
    files_codemod_changed=3,
    files_sent=5,
    files_accepted=4,
    files_escalated=1,
    rounds=2,
    calls=7,
    input_tokens=1_000_000,
    output_tokens=100_000,
    usd=0.0,
    model="auto",
    escalate_model="glm",
    codemod_seconds=1.0,
    swarm_seconds=90.0,
    total_seconds=100.0,
    green=False,
    patch=None,
    stopped_by_budget=False,
    remaining_failures=("t::x",),
)


def test_headline_pools_tests_across_repos():
    other = replace(
        CARD, repo="b", suite=30, codemod_passed=0, leapfrog_passed=30, swarm_seconds=30.0, green=True, patch="/p"
    )
    assert report.headline([CARD, other]) == (
        "Leapfrog 97.5% vs codemod alone 5.0% of 40 tests passing across 2 repos; swarm wall clock 2.0 min."
    )
    assert "across 1 repo;" in report.headline([CARD])
    assert report.headline([replace(CARD, suite=0, codemod_passed=0, leapfrog_passed=0)]).startswith(
        "Leapfrog 0.0% vs codemod alone 0.0%"
    )


def test_table_marks_withheld_patches():
    text = report.table([CARD, replace(CARD, repo="b", green=True, patch="/p")])
    assert "withheld (tests failing)" in text
    assert "written" in text
    assert "20.0%" in text
    assert "90.0%" in text


def test_cost_line_prices_tokens_at_the_chosen_model():
    line = report.cost_line([CARD], "accounts/fireworks/models/gpt-oss-120b")
    assert line == (
        "7 model calls, 1,000,000 input + 100,000 output tokens; at accounts/fireworks/models/gpt-oss-120b prices that is $0.2100."
    )


def test_write_json(tmp_path: Path):
    path = tmp_path / "out" / "scorecard.json"
    report.write_json([CARD], path)
    payload = json.loads(path.read_text())
    assert payload["repos"][0]["repo"] == "a"
    assert payload["headline"].startswith("Leapfrog 90.0%")


def _options(spec: RepoSpec) -> Options:
    root = Path("/tmp/unused") / spec.name
    return Options(model="auto", escalate_model="auto", workdir=root, out_dir=root, clones_dir=root)


def _run_bench(monkeypatch, outcomes):
    calls = []

    async def fake_run_one(spec, options, provider_config, budget, *sinks):
        calls.append((spec.name, budget))
        outcome = outcomes[spec.name]
        if isinstance(outcome, Exception):
            raise outcome
        return replace(CARD, repo=spec.name, **outcome)

    monkeypatch.setattr(bench, "run_one", fake_run_one)
    specs = [RepoSpec(name=name, source="/x") for name in outcomes]
    config = ProviderConfig(name="fake", timeout_seconds=1, max_retries=0, max_usd=5.0)
    return asyncio.run(bench.run_bench(specs, _options, config)), calls


def test_bench_shares_one_budget_and_skips_broken_repos(monkeypatch):
    result, calls = _run_bench(monkeypatch, {"a": {}, "b": SandboxError("no venv"), "c": {}})
    assert [card.repo for card in result.cards] == ["a", "c"]
    assert result.failures == {"b": "no venv"}
    assert calls[0][1] is calls[2][1]
    assert calls[0][1].max_usd == 5.0


@pytest.mark.parametrize(
    "outcomes",
    [{"a": ProviderError("bad key", fatal=True), "b": {}}, {"a": {"stopped_by_budget": True}, "b": {}}],
)
def test_bench_stops_on_fatal_errors_and_the_cap(monkeypatch, outcomes):
    _, calls = _run_bench(monkeypatch, outcomes)
    assert [name for name, _ in calls] == ["a"]


def test_billed_cost_line_reports_actual_spend():
    line = report.cost_line([CARD], "auto", billed=True)
    assert line.endswith(f"spent ${CARD.usd:.4f}.")
