"""Results written to disk never carry an absolute path or the user's home directory."""

import json
from pathlib import Path

import pytest

from leapfrog import portable, report
from leapfrog.engine import Scorecard
from leapfrog.events import Emitter, JsonlRecorder, read_jsonl


def card_with_patch(patch: Path) -> Scorecard:
    return Scorecard(
        repo="tinyshop",
        suite=10,
        codemod_passed=0,
        leapfrog_passed=10,
        files_codemod_changed=2,
        files_sent=3,
        files_accepted=3,
        files_escalated=1,
        rounds=2,
        calls=6,
        input_tokens=9461,
        output_tokens=1024,
        usd=0.0,
        model="accounts/fireworks/models/glm-5p3",
        escalate_model="accounts/fireworks/models/glm-5p3",
        codemod_seconds=2.5,
        swarm_seconds=1.8,
        total_seconds=6.9,
        green=True,
        patch=str(patch),
        stopped_by_budget=False,
        remaining_failures=(),
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    """A fake home with the repo inside it, laid out like /Users/<name>/Developer/leapfrog."""
    fake = tmp_path / "Users" / "someone"
    monkeypatch.setattr(portable, "_home", lambda: str(fake))
    return fake


def assert_no_absolute_paths(text: str, home: Path, *roots: Path) -> None:
    assert str(home) not in text
    for root in roots:
        assert str(root) not in text
        assert str(root.resolve()) not in text


def test_paths_become_relative_and_home_becomes_a_tilde(home: Path):
    base = home / "Developer" / "leapfrog" / ".leapfrog" / "out"
    assert portable.portable_text(str(base / "tinyshop" / "leapfrog.patch"), base) == "tinyshop/leapfrog.patch"
    assert portable.portable_text(str(base), base) == "."
    assert portable.portable_text(f"clone failed in {home}/elsewhere/x", base) == "clone failed in ~/elsewhere/x"
    nested = portable.portable({"a": [str(base / "p"), 3, (str(home),)], "b": None}, base)
    assert nested == {"a": ["p", 3, ["~"]], "b": None}


def test_bench_json_and_event_log_hold_no_absolute_paths(home: Path):
    state = home / "Developer" / "leapfrog" / ".leapfrog"
    out = state / "out"
    patch = out / "tinyshop" / "leapfrog.patch"
    card = card_with_patch(patch)

    report.write_json([card], out / "bench.json")
    report.write_json([card], out / "tinyshop" / "scorecard.json")
    recorder = JsonlRecorder(out / "tinyshop" / "events.jsonl")
    seen = []
    emitter = Emitter(recorder, seen.append)
    emitter.emit("error", message=f"could not copy {home}/src/thing")
    emitter.emit("done", scorecard={"patch": str(patch)})
    recorder.close()

    for written in out.rglob("*.json*"):
        assert_no_absolute_paths(written.read_text(), home, state)
    assert json.loads((out / "bench.json").read_text())["repos"][0]["patch"] == "tinyshop/leapfrog.patch"
    assert json.loads((out / "tinyshop" / "scorecard.json").read_text())["repos"][0]["patch"] == "leapfrog.patch"
    events = read_jsonl(out / "tinyshop" / "events.jsonl")
    assert events[0].data["message"] == "could not copy ~/src/thing"
    assert events[1].data["scorecard"]["patch"] == "leapfrog.patch"
    assert seen[1].data["scorecard"]["patch"] == str(patch)  # live views still get the real path


def test_scrub_dir_cleans_a_results_folder(home: Path, capsys):
    repo = home / "Developer" / "leapfrog"
    results = repo / "results" / "run1"
    (results / "tinyshop").mkdir(parents=True)
    (results / "run.log").write_text(f"leapfrog: geo produced no score: {repo}/.leapfrog/runs/geo failed\n")
    (results / "tinyshop" / "events.jsonl").write_text(json.dumps({"p": f"{home}/tmp/x"}) + "\n")
    (results / "notes.bin").write_bytes(b"\x00" + str(home).encode())  # not text: left alone
    (results / "clean.txt").write_text("nothing to change\n")

    assert portable.main([str(results), str(repo)]) == 0
    assert "2 file(s) under results/run1 made relative" in capsys.readouterr().out
    for written in results.rglob("*"):
        if written.is_file() and written.suffix in portable.TEXT_SUFFIXES:
            assert_no_absolute_paths(written.read_text(), home, repo)
    assert ".leapfrog/runs/geo failed" in (results / "run.log").read_text()
