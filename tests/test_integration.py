"""End to end on the bundled fixture: real venvs (uv), the real codemod, the deterministic fake model.

These build two virtualenvs from PyPI the first time (cached by uv afterwards), so they
are marked `integration`; CI runs them on every push.
"""

import json
import shutil
from pathlib import Path

import pytest

from leapfrog.cli import main
from leapfrog.events import read_jsonl

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("uv") is None, reason="uv is needed to build test environments"),
]


def test_fixture_goes_from_red_to_green(tmp_path: Path, fixture_repo: Path, capsys):
    code = main(
        [
            "run",
            str(fixture_repo),
            "--state-dir",
            str(tmp_path),
            "--price-model",
            "accounts/fireworks/models/gpt-oss-120b",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    out_dir = tmp_path / "out" / "tinyshop"
    card = json.loads((out_dir / "scorecard.json").read_text())["repos"][0]
    assert (card["suite"], card["codemod_passed"], card["leapfrog_passed"]) == (10, 0, 10)
    assert card["files_escalated"] == 1  # the custom type needs the retry, by design of the fake
    assert card["green"]
    assert card["patch"] == "leapfrog.patch"  # relative to the scorecard, so results can be committed
    for written in ("scorecard.json", "events.jsonl"):
        text = (out_dir / written).read_text()
        assert str(tmp_path) not in text
        assert str(tmp_path.resolve()) not in text
        assert str(Path.home()) + "/" not in text
    patch = (out_dir / card["patch"]).read_text()
    assert "+        return core_schema.no_info_plain_validator_function(cls.validate)" in patch
    assert "-    return order.dict()\n+    return order.model_dump()" in patch
    assert "Leapfrog 100.0% vs codemod alone 0.0% of 10 tests passing across 1 repo" in out
    assert "at accounts/fireworks/models/gpt-oss-120b prices" in out
    kinds = {event.kind for event in read_jsonl(tmp_path / "out" / "tinyshop" / "events.jsonl")}
    assert {"phase", "plan", "tile", "score", "usage", "done"} <= kinds
    assert not (fixture_repo / "tinyshop.egg-info").exists()  # the fixture itself is never touched


def test_a_second_run_reuses_the_environments(tmp_path: Path, fixture_repo: Path, capsys):
    assert main(["run", str(fixture_repo), "--state-dir", str(tmp_path)]) == 0
    stamp = tmp_path / "runs" / "tinyshop" / "env-v2" / "leapfrog-env.sha256"
    first = stamp.stat().st_mtime_ns
    assert main(["run", str(fixture_repo), "--state-dir", str(tmp_path)]) == 0
    assert stamp.stat().st_mtime_ns == first
    capsys.readouterr()


def test_pytest_usage_errors_are_reported(tmp_path: Path, fixture_repo: Path, capsys):
    spec = tmp_path / "spec.toml"
    spec.write_text('[[repo]]\nname = "tinyshop"\nsource = "x"\npytest_args = ["--no-such-flag"]\n', encoding="utf-8")
    assert main(["run", str(fixture_repo), "--spec", str(spec), "--state-dir", str(tmp_path)]) == 2
    assert "pytest rejected the arguments" in capsys.readouterr().err


def test_broken_installs_are_reported(tmp_path: Path, fixture_repo: Path, capsys):
    spec = tmp_path / "spec.toml"
    spec.write_text(
        '[[repo]]\nname = "tinyshop"\nsource = "x"\ninstall = ["no-such-package-leapfrog-test==0.0.0"]\n',
        encoding="utf-8",
    )
    assert main(["run", str(fixture_repo), "--spec", str(spec), "--state-dir", str(tmp_path)]) == 2
    assert "Fix `install` in the spec" in capsys.readouterr().err
