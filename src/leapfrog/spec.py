"""How to install and test one target repo: defaults for any repo, overrides from TOML."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from leapfrog.errors import ConfigError

REPO_PLACEHOLDER = "{repo}"
DEFAULT_PYTHON = "3.12"
DEFAULT_TEST_TIMEOUT_SECONDS = 600.0


@dataclass(frozen=True, slots=True)
class RepoSpec:
    """Everything needed to rebuild a repo's test environment from scratch.

    `install` lists `uv pip install` arguments for both environments; `{repo}` is replaced
    by a pristine copy of the repo. `install_v1` / `install_v2` replace it for one side when
    a dependency must move with Pydantic (e.g. FastAPI). Pydantic itself is pinned by an
    override on each side, so a repo's own `pydantic<2` pin cannot block the v2 run.
    """

    name: str
    source: str
    ref: str | None = None
    python: str = DEFAULT_PYTHON
    install: tuple[str, ...] = ("-e", REPO_PLACEHOLDER)
    install_v1: tuple[str, ...] | None = None
    install_v2: tuple[str, ...] | None = None
    test_deps: tuple[str, ...] = ("pytest",)
    pytest_args: tuple[str, ...] = ()
    deselect: tuple[str, ...] = ()
    pythonpath: tuple[str, ...] | None = None  # repo-relative; None means "src" when it exists
    codemod_paths: tuple[str, ...] = (".",)
    test_timeout_seconds: float = DEFAULT_TEST_TIMEOUT_SECONDS
    notes: str = field(default="", compare=False)

    def install_args(self, side: str, repo_dir: Path) -> list[str]:
        chosen = {"v1": self.install_v1, "v2": self.install_v2}.get(side) or self.install
        return [arg.replace(REPO_PLACEHOLDER, str(repo_dir)) for arg in chosen] + list(self.test_deps)

    def python_path(self, root: Path) -> list[Path]:
        entries = self.pythonpath if self.pythonpath is not None else (("src",) if (root / "src").is_dir() else ())
        return [root / entry for entry in entries]


_TUPLE_FIELDS = {
    "install",
    "install_v1",
    "install_v2",
    "test_deps",
    "pytest_args",
    "deselect",
    "pythonpath",
    "codemod_paths",
}
_ALLOWED = {f.name for f in fields(RepoSpec)}


def from_mapping(raw: dict[str, Any], where: str) -> RepoSpec:
    unknown = set(raw) - _ALLOWED
    if unknown:
        raise ConfigError(
            f"{where}: unknown key(s) {', '.join(sorted(unknown))}. Allowed: {', '.join(sorted(_ALLOWED))}."
        )
    for required in ("name", "source"):
        if not isinstance(raw.get(required), str) or not raw[required].strip():
            raise ConfigError(f"{where}: `{required}` must be a non-empty string.")
    values: dict[str, Any] = {}
    for key, value in raw.items():
        if key in _TUPLE_FIELDS:
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ConfigError(f"{where}: `{key}` must be a list of strings.")
            values[key] = tuple(value)
        elif key == "test_timeout_seconds":
            if not isinstance(value, int | float) or value <= 0:
                raise ConfigError(f"{where}: `test_timeout_seconds` must be a positive number.")
            values[key] = float(value)
        else:
            if not isinstance(value, str):
                raise ConfigError(f"{where}: `{key}` must be a string.")
            values[key] = value
    return RepoSpec(**values)


def load_manifest(path: Path) -> list[RepoSpec]:
    """Read `[[repo]]` tables from a benchmark manifest."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"Benchmark manifest {path} does not exist.") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc
    repos = data.get("repo")
    if not isinstance(repos, list) or not repos:
        raise ConfigError(f"{path} has no [[repo]] tables.")
    specs = [from_mapping(raw, f"{path} repo #{index + 1}") for index, raw in enumerate(repos)]
    names = [spec.name for spec in specs]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ConfigError(f"{path}: repo names must be unique; repeated: {', '.join(duplicates)}.")
    return specs
