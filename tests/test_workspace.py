import asyncio
import subprocess
from pathlib import Path

import pytest
from conftest import make_repo

from leapfrog import procs, workspace
from leapfrog.errors import SourceError


def test_github_urls_are_recognised():
    assert workspace.is_github_url("https://github.com/pydantic/bump-pydantic")
    assert workspace.is_github_url("https://github.com/o/r.git")
    assert not workspace.is_github_url("http://github.com/o/r")
    assert not workspace.is_github_url("https://evil.com/github.com/o/r")
    assert not workspace.is_github_url("https://github.com/o/r; rm -rf /")


def test_repo_name(tmp_path: Path):
    assert workspace.repo_name("https://github.com/o/geojson-pydantic.git") == "geojson-pydantic"
    assert workspace.repo_name(str(tmp_path)) == tmp_path.name


def test_local_directories_resolve_as_is(tmp_path: Path):
    assert asyncio.run(workspace.resolve(str(tmp_path), None, tmp_path / "clones")) == tmp_path.resolve()


def test_missing_paths_and_bad_refs_fail_clearly(tmp_path: Path):
    with pytest.raises(SourceError, match="neither a directory"):
        asyncio.run(workspace.resolve(str(tmp_path / "nope"), None, tmp_path))
    with pytest.raises(SourceError, match="not a valid git ref"):
        asyncio.run(workspace.resolve(str(tmp_path), "main; echo", tmp_path))


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_clones_and_pins_a_ref(tmp_path: Path, monkeypatch):
    upstream = make_repo(tmp_path / "upstream", {"a.py": "x = 1\n"})
    _git("init", "-q", "-b", "main", cwd=upstream)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "one", cwd=upstream)
    first = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=upstream, capture_output=True, text=True, check=True
    ).stdout.strip()
    _git("add", "a.py", cwd=upstream)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "two", cwd=upstream)
    real_run = procs.run

    async def local_clone(args, **kwargs):  # the URL is GitHub's; the bytes come from the local repo
        if args[:2] == ["git", "clone"]:
            args = [*args[:-2], str(upstream), args[-1]]
        return await real_run(args, **kwargs)

    monkeypatch.setattr(procs, "run", local_clone)
    clone = asyncio.run(workspace.resolve("https://github.com/o/upstream", first, tmp_path / "clones"))
    assert clone == (tmp_path / "clones" / "o__upstream").resolve()
    assert not (clone / "a.py").exists()  # pinned to the first commit
    again = asyncio.run(workspace.resolve("https://github.com/o/upstream", None, tmp_path / "clones"))
    assert again == clone  # reused, not re-cloned


def test_failed_clones_and_checkouts_explain(tmp_path: Path, monkeypatch):
    async def failing(args, **kwargs):
        return procs.ProcResult(128, "fatal: repository not found")

    monkeypatch.setattr(procs, "run", failing)
    with pytest.raises(SourceError, match=r"Could not clone .*repository not found"):
        asyncio.run(workspace.resolve("https://github.com/o/missing", None, tmp_path / "clones"))
    (tmp_path / "clones" / "o__there" / ".git").mkdir(parents=True)
    with pytest.raises(SourceError, match="Could not check out abc"):
        asyncio.run(workspace.resolve("https://github.com/o/there", "abc", tmp_path / "clones"))


def test_copies_skip_vcs_caches_and_venvs(tmp_path: Path):
    repo = make_repo(
        tmp_path / "repo",
        {
            "pkg/a.py": "x\n",
            ".git/config": "",
            ".venv/lib/x.py": "",
            "pkg/__pycache__/a.pyc": "",
            "pkg.egg-info/PKG-INFO": "",
        },
    )
    copy = workspace.copy_tree(repo, tmp_path / "copy")
    assert workspace.python_files(copy) == ["pkg/a.py"]
    assert not (copy / ".git").exists()
    assert not (copy / "pkg.egg-info").exists()
    workspace.copy_tree(repo, tmp_path / "copy")  # an existing destination is replaced


def test_python_files_skip_ignored_dirs(tmp_path: Path):
    repo = make_repo(tmp_path, {"a.py": "", "build/b.py": "", "x.egg-info/c.py": "", "src/d.py": ""})
    assert workspace.python_files(repo) == ["a.py", "src/d.py"]


def test_unified_diff_applies_with_git(tmp_path: Path):
    before = make_repo(tmp_path / "before", {"a.py": "x = 1\ny = 2\n", "same.py": "z = 3\n"})
    after = make_repo(tmp_path / "after", {"a.py": "x = 1\ny = 3\n", "same.py": "z = 3\n"})
    patch = workspace.unified_diff(before, after, ["same.py", "a.py"])
    assert patch.startswith("diff --git a/a.py b/a.py\n")
    assert "same.py" not in patch
    (tmp_path / "p.patch").write_text(patch, encoding="utf-8")
    _git("init", "-q", cwd=before)
    _git("apply", str(tmp_path / "p.patch"), cwd=before)
    assert workspace.read(before, "a.py") == "x = 1\ny = 3\n"
