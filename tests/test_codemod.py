import asyncio
import sys
from pathlib import Path

import pytest

from leapfrog import codemod, procs
from leapfrog.errors import CodemodError


class Recorder:
    """Stands in for `procs.run`, recording each call and returning scripted results."""

    def __init__(self, results=None):
        self.calls: list[dict] = []
        self.results = list(results or [])

    async def __call__(self, args, *, cwd, timeout_seconds, env):
        self.calls.append({"args": args, "cwd": cwd, "timeout_seconds": timeout_seconds, "env": env})
        if self.results:
            return self.results.pop(0)
        return procs.ProcResult(0, "")


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg" / "models").mkdir(parents=True)
    (root / "pkg" / "models" / "shop.py").write_text("x = 1\n", encoding="utf-8")
    return root


def test_runs_bump_pydantic_with_expected_arguments(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    scratch = tmp_path / "work" / "scratch-codemod"
    recorder = Recorder()
    monkeypatch.setattr(procs, "run", recorder)

    asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models",), scratch))

    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    target = (root / "pkg/models").resolve()
    assert call["args"] == [
        sys.executable,
        "-m",
        "bump_pydantic",
        "--log-file",
        str(scratch / "bump-pydantic-0.log"),
        "models",
    ]
    assert call["cwd"] == target.parent
    assert call["timeout_seconds"] == codemod.CODEMOD_TIMEOUT_SECONDS


def test_creates_the_scratch_directory(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    scratch = tmp_path / "a" / "b" / "scratch"
    monkeypatch.setattr(procs, "run", Recorder())

    asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models",), scratch))

    assert scratch.is_dir()


def test_scrubs_the_environment_and_isolates_home(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    scratch = tmp_path / "scratch"
    monkeypatch.setenv("FIREWORKS_API_KEY", "secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    recorder = Recorder()
    monkeypatch.setattr(procs, "run", recorder)

    asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models",), scratch))

    env = recorder.calls[0]["env"]
    assert "FIREWORKS_API_KEY" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["HOME"] == str(scratch)


def test_runs_each_path_in_order_with_distinct_log_files(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    (root / "other").mkdir()
    scratch = tmp_path / "scratch"
    recorder = Recorder()
    monkeypatch.setattr(procs, "run", recorder)

    asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models", "other"), scratch))

    assert [call["cwd"] for call in recorder.calls] == [(root / "pkg/models").resolve().parent, (root / "other").resolve().parent]
    assert [call["args"][-1] for call in recorder.calls] == ["models", "other"]
    assert [call["args"][4] for call in recorder.calls] == [
        str(scratch / "bump-pydantic-0.log"),
        str(scratch / "bump-pydantic-1.log"),
    ]


def test_accepts_the_repo_root_itself(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    recorder = Recorder()
    monkeypatch.setattr(procs, "run", recorder)

    asyncio.run(codemod.run_bump_pydantic(root, (".",), tmp_path / "scratch"))

    call = recorder.calls[0]
    assert call["cwd"] == root.resolve().parent
    assert call["args"][-1] == root.resolve().name


@pytest.mark.parametrize("relative", ["../outside", "missing", "pkg/../../outside"])
def test_rejects_paths_outside_the_repo_or_missing(tmp_path: Path, monkeypatch, relative: str):
    root = _repo(tmp_path)
    (tmp_path / "outside").mkdir()
    recorder = Recorder()
    monkeypatch.setattr(procs, "run", recorder)

    with pytest.raises(CodemodError, match="not inside the repo"):
        asyncio.run(codemod.run_bump_pydantic(root, (relative,), tmp_path / "scratch"))
    assert recorder.calls == []


def test_rejects_absolute_paths_outside_the_repo(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    recorder = Recorder()
    monkeypatch.setattr(procs, "run", recorder)

    with pytest.raises(CodemodError, match="not inside the repo"):
        asyncio.run(codemod.run_bump_pydantic(root, (str(outside),), tmp_path / "scratch"))
    assert recorder.calls == []


def test_rejects_a_symlink_escaping_the_repo(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside)
    recorder = Recorder()
    monkeypatch.setattr(procs, "run", recorder)

    with pytest.raises(CodemodError, match="not inside the repo"):
        asyncio.run(codemod.run_bump_pydantic(root, ("escape",), tmp_path / "scratch"))
    assert recorder.calls == []


def test_nonzero_exit_raises_with_the_path_and_tail_of_the_output(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    recorder = Recorder([procs.ProcResult(2, "boom: cannot parse\n")])
    monkeypatch.setattr(procs, "run", recorder)

    with pytest.raises(CodemodError, match="bump-pydantic failed on pkg/models: boom: cannot parse"):
        asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models",), tmp_path / "scratch"))


def test_failure_output_is_truncated_to_the_last_800_characters(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    output = "a" * 1000 + "TAIL"
    recorder = Recorder([procs.ProcResult(1, output)])
    monkeypatch.setattr(procs, "run", recorder)

    with pytest.raises(CodemodError) as exc_info:
        asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models",), tmp_path / "scratch"))

    message = str(exc_info.value)
    assert message.endswith("TAIL")
    assert "a" * 801 not in message
    assert len(message.split(": ", 1)[1]) == 800


def test_a_timeout_is_reported_as_a_failure(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    recorder = Recorder([procs.ProcResult(procs.TIMEOUT_EXIT_CODE, "partial", timed_out=True)])
    monkeypatch.setattr(procs, "run", recorder)

    with pytest.raises(CodemodError, match="bump-pydantic failed on pkg/models: partial"):
        asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models",), tmp_path / "scratch"))


def test_stops_at_the_first_failing_path(tmp_path: Path, monkeypatch):
    root = _repo(tmp_path)
    (root / "other").mkdir()
    recorder = Recorder([procs.ProcResult(0, ""), procs.ProcResult(1, "nope")])
    monkeypatch.setattr(procs, "run", recorder)

    with pytest.raises(CodemodError, match="bump-pydantic failed on other: nope"):
        asyncio.run(codemod.run_bump_pydantic(root, ("pkg/models", "other", "pkg"), tmp_path / "scratch"))
    assert len(recorder.calls) == 2
