"""Find the repo, clone it if needed, copy it into sandboxes, and diff the result."""

from __future__ import annotations

import difflib
import re
import shutil
from pathlib import Path

from leapfrog import procs
from leapfrog.errors import SourceError

GITHUB_URL = re.compile(r"^https://github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$")
SHA_OR_REF = re.compile(r"^[\w./-]{1,100}$")
IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".leapfrog",
        ".tox",
        ".nox",
        "node_modules",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "build",
        "dist",
    }
)
GIT_TIMEOUT_SECONDS = 300.0
CLONE_ATTEMPTS = 2


def is_github_url(source: str) -> bool:
    return GITHUB_URL.match(source) is not None


def repo_name(source: str) -> str:
    match = GITHUB_URL.match(source)
    return match["repo"] if match else Path(source).resolve().name


async def resolve(source: str, ref: str | None, clones_dir: Path) -> Path:
    """A local directory as is, or a GitHub repo cloned (and pinned to `ref`) under `clones_dir`."""
    if ref is not None and not SHA_OR_REF.match(ref):
        raise SourceError(f"{ref!r} is not a valid git ref or commit SHA.")
    match = GITHUB_URL.match(source)
    if match is None:
        path = Path(source).expanduser()
        if not path.is_dir():
            raise SourceError(f"{source!r} is neither a directory nor a https://github.com/<owner>/<repo> URL.")
        return path.resolve()
    target = clones_dir / f"{match['owner']}__{match['repo']}"
    if not (target / ".git").is_dir():
        await _clone(source, target)
    if ref is not None:
        await _git(["checkout", "--quiet", "--force", ref], target, f"Could not check out {ref} in {source}.")
    return target.resolve()


async def _clone(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    last_output = ""
    for _ in range(CLONE_ATTEMPTS):
        shutil.rmtree(target, ignore_errors=True)
        result = await procs.run(
            ["git", "clone", "--quiet", "--filter=blob:none", url, str(target)],
            cwd=target.parent,
            timeout_seconds=GIT_TIMEOUT_SECONDS,
            env=procs.scrubbed_env({"GIT_TERMINAL_PROMPT": "0"}),
        )
        if result.code == 0:
            return
        last_output = result.output.strip()[-300:]
    raise SourceError(f"Could not clone {url}: {last_output or 'git failed'}. Check the URL and your network.")


async def _git(args: list[str], cwd: Path, message: str) -> None:
    result = await procs.run(["git", *args], cwd=cwd, timeout_seconds=GIT_TIMEOUT_SECONDS, env=procs.scrubbed_env())
    if result.code != 0:
        raise SourceError(f"{message} git said: {result.output.strip()[-300:]}")


def _ignore(directory: str, names: list[str]) -> set[str]:
    del directory
    return {name for name in names if name in IGNORED_DIRS or name.endswith(".egg-info")}


def copy_tree(source: Path, destination: Path) -> Path:
    """A clean copy of the repo: no VCS, caches or virtualenvs."""
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination, ignore=_ignore, symlinks=True)
    return destination


def python_files(root: Path) -> list[str]:
    """Every .py file under `root`, repo-relative, sorted, skipping ignored directories."""
    found: list[str] = []
    for path in root.rglob("*.py"):
        relative = path.relative_to(root)
        if any(part in IGNORED_DIRS or part.endswith(".egg-info") for part in relative.parts[:-1]):
            continue
        if path.is_file():
            found.append(relative.as_posix())
    return sorted(found)


def read(root: Path, relative: str) -> str:
    return (root / relative).read_text(encoding="utf-8")


def write(root: Path, relative: str, content: str) -> None:
    (root / relative).write_text(content, encoding="utf-8")


def unified_diff(before_root: Path, after_root: Path, files: list[str]) -> str:
    """One git-style patch (apply with `git apply`) covering every changed file."""
    chunks: list[str] = []
    for relative in sorted(files):
        before = read(before_root, relative).splitlines(keepends=True)
        after = read(after_root, relative).splitlines(keepends=True)
        if before == after:
            continue
        chunks.append(f"diff --git a/{relative} b/{relative}\n")
        chunks.extend(difflib.unified_diff(before, after, fromfile=f"a/{relative}", tofile=f"b/{relative}"))
    return "".join(chunks)
