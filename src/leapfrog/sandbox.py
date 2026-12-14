"""Isolated test environments: one fresh virtualenv per Pydantic major, never the host's packages.

Each environment is built by `uv` from the repo's own metadata with Pydantic pinned by an
override. Tests run with a scrubbed environment (no host secrets), a private HOME, and a
hard timeout. This isolates packages and credentials; it is not a security boundary for
hostile code, so only point Leapfrog at repos you would run the tests of anyway.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from leapfrog import procs
from leapfrog.errors import SandboxError
from leapfrog.migration import V1_REQUIREMENT, V2_REQUIREMENT
from leapfrog.spec import RepoSpec
from leapfrog.testreport import Outcome, TestReport, parse_junit

INSTALL_TIMEOUT_SECONDS = 900.0
PYTEST_USAGE_ERROR = 4
PYTEST_NO_TESTS = 5
OUTPUT_TAIL_CHARS = 1_500
TIMEOUT_TEST_ID = "<suite timed out>"
PINS = {"v1": V1_REQUIREMENT, "v2": V2_REQUIREMENT}
DEPENDENCY_FILES = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "requirements-dev.txt",
    "poetry.lock",
)
PYTEST_CONFIGS: tuple[tuple[str, str | None], ...] = (
    ("pytest.ini", None),
    (".pytest.ini", None),
    ("pyproject.toml", "[tool.pytest.ini_options]"),
    ("tox.ini", "[pytest]"),
    ("setup.cfg", "[tool:pytest]"),
)
STAMP_FILE = "leapfrog-env.sha256"
FINGERPRINT_VERSION = 1


@dataclass(frozen=True, slots=True)
class Env:
    side: str  # "v1" | "v2"
    root: Path

    @property
    def python(self) -> Path:
        return self.root / "bin" / "python"


def uv_binary() -> str:
    found = shutil.which("uv")
    if found is None:
        raise SandboxError("Leapfrog builds test environments with uv. Install it: https://docs.astral.sh/uv/")
    return found


def fingerprint(spec: RepoSpec, side: str, repo: Path) -> str:
    """Everything that decides what an environment contains; equal fingerprints reuse the venv."""
    manifests = {
        name: (repo / name).read_text(encoding="utf-8", errors="replace")
        for name in DEPENDENCY_FILES
        if (repo / name).is_file()
    }
    payload = {
        "side": side,
        "pin": PINS[side],
        "python": spec.python,
        "install": spec.install_args(side, Path("<repo>")),
        "manifests": manifests,
        "version": FINGERPRINT_VERSION,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


async def build_env(spec: RepoSpec, side: str, install_copy: Path, env_dir: Path) -> Env:
    """A venv with the repo's dependencies, pytest, and Pydantic pinned to `side`; reused when unchanged."""
    env = Env(side=side, root=env_dir)
    stamp = env_dir / STAMP_FILE
    wanted = fingerprint(spec, side, install_copy)
    if env.python.is_file() and stamp.is_file() and stamp.read_text(encoding="utf-8") == wanted:
        return env
    uv = uv_binary()
    home_env = procs.scrubbed_env({"HOME": str(Path.home())})  # uv's cache lives under HOME
    env_dir.parent.mkdir(parents=True, exist_ok=True)
    created = await procs.run(
        [uv, "venv", "--quiet", "--clear", "--python", spec.python, str(env_dir)],
        cwd=env_dir.parent,
        timeout_seconds=INSTALL_TIMEOUT_SECONDS,
        env=home_env,
    )
    if created.code != 0:
        raise SandboxError(f"Could not create a Python {spec.python} venv for {spec.name}: {_tail(created.output)}")
    override = env_dir / "pydantic-override.txt"
    override.write_text(PINS[side] + "\n", encoding="utf-8")
    installed = await procs.run(
        [
            uv,
            "pip",
            "install",
            "--quiet",
            "--python",
            str(env.python),
            "--override",
            str(override),
            *spec.install_args(side, install_copy),
            PINS[side],
        ],
        cwd=install_copy,
        timeout_seconds=INSTALL_TIMEOUT_SECONDS,
        env=home_env,
    )
    if installed.code != 0:
        raise SandboxError(
            f"Installing {spec.name} with {PINS[side]} failed. Fix `install` in the spec. uv said: {_tail(installed.output)}"
        )
    stamp.write_text(wanted, encoding="utf-8")
    return env


async def run_tests(env: Env, spec: RepoSpec, root: Path, scratch: Path) -> TestReport:
    """Run the repo's suite in `root` with `env`; outcomes come from pytest's JUnit report."""
    scratch.mkdir(parents=True, exist_ok=True)
    junit = scratch / "junit.xml"
    junit.unlink(missing_ok=True)
    home = scratch / "home"
    home.mkdir(exist_ok=True)
    config = [] if has_pytest_config(root) else ["-c", str(_neutral_config(scratch))]
    args = [
        str(env.python),
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "--continue-on-collection-errors",
        f"--junitxml={junit}",
        "-o",
        "junit_family=xunit2",
        f"--rootdir={root}",
        *config,
        *spec.pytest_args,
    ]
    for test_id in spec.deselect:
        args += ["--deselect", test_id]
    extra = {
        "HOME": str(home),
        "PATH": os.pathsep.join([str(env.root / "bin"), procs.scrubbed_env().get("PATH", "")]),
        "PYTHONPATH": os.pathsep.join(str(path) for path in spec.python_path(root)),
        "VIRTUAL_ENV": str(env.root),
    }
    result = await procs.run(args, cwd=root, timeout_seconds=spec.test_timeout_seconds, env=procs.scrubbed_env(extra))
    if result.timed_out:
        return TestReport(
            outcomes={TIMEOUT_TEST_ID: Outcome.ERROR},
            failures={TIMEOUT_TEST_ID: f"The suite ran longer than {spec.test_timeout_seconds:.0f}s and was stopped."},
        )
    if result.code == PYTEST_USAGE_ERROR:
        raise SandboxError(f"pytest rejected the arguments for {spec.name}; fix `pytest_args`: {_tail(result.output)}")
    if result.code == PYTEST_NO_TESTS:
        return TestReport()
    if not junit.is_file():
        raise SandboxError(f"pytest did not produce a report for {spec.name}: {_tail(result.output)}")
    try:
        return parse_junit(junit.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise SandboxError(str(exc)) from exc


def has_pytest_config(root: Path) -> bool:
    """Whether pytest would find its config inside the repo (else it searches parent folders)."""
    for name, section in PYTEST_CONFIGS:
        path = root / name
        if path.is_file() and (section is None or section in path.read_text(encoding="utf-8", errors="replace")):
            return True
    return False


def _neutral_config(scratch: Path) -> Path:
    """An empty config, so a repo without one never picks up a parent folder's (Leapfrog's own, say)."""
    path = scratch / "pytest.ini"
    path.write_text("[pytest]\n", encoding="utf-8")
    return path


def _tail(output: str) -> str:
    return output.strip()[-OUTPUT_TAIL_CHARS:] or "(no output)"
