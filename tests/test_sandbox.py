"""run_tests against the dev environment's own pytest; build_env with uv faked out."""

import asyncio
import sys
from pathlib import Path

import pytest
from conftest import make_repo

from leapfrog import procs, sandbox
from leapfrog.codemod import run_bump_pydantic
from leapfrog.errors import CodemodError, ConfigError, SandboxError
from leapfrog.providers.factory import make_provider
from leapfrog.sandbox import TIMEOUT_TEST_ID, Env, build_env, fingerprint, run_tests
from leapfrog.spec import RepoSpec
from leapfrog.testreport import Outcome

DEV_ENV = Env(side="v2", root=Path(sys.prefix))


def spec(**kwargs):
    return RepoSpec(name="demo", source="/x", **kwargs)


def suite_repo(tmp_path: Path, body: str) -> Path:
    return make_repo(tmp_path / "repo", {"tests/test_it.py": body})


def test_reports_outcomes_from_junit(tmp_path: Path):
    repo = suite_repo(tmp_path, "def test_ok():\n    assert True\n\ndef test_bad():\n    assert False\n")
    report = asyncio.run(run_tests(DEV_ENV, spec(), repo, tmp_path / "scratch"))
    assert report.outcomes == {"tests.test_it::test_ok": Outcome.PASSED, "tests.test_it::test_bad": Outcome.FAILED}


def test_deselect_and_pythonpath_are_applied(tmp_path: Path):
    repo = make_repo(
        tmp_path / "repo",
        {
            "src/pkg/__init__.py": "VALUE = 3\n",
            "tests/test_it.py": "from pkg import VALUE\n\ndef test_value():\n    assert VALUE == 3\n\ndef test_skip_me():\n    assert False\n",
        },
    )
    report = asyncio.run(run_tests(DEV_ENV, spec(deselect=("tests/test_it.py::test_skip_me",)), repo, tmp_path / "s"))
    assert report.outcomes == {"tests.test_it::test_value": Outcome.PASSED}


def test_no_tests_is_an_empty_report(tmp_path: Path):
    repo = make_repo(tmp_path / "repo", {"a.py": "x = 1\n"})
    assert asyncio.run(run_tests(DEV_ENV, spec(), repo, tmp_path / "s")).outcomes == {}


def test_a_hung_suite_times_out_as_one_error(tmp_path: Path):
    repo = suite_repo(tmp_path, "import time\n\ndef test_hang():\n    time.sleep(60)\n")
    report = asyncio.run(run_tests(DEV_ENV, spec(test_timeout_seconds=1.0), repo, tmp_path / "s"))
    assert report.outcomes == {TIMEOUT_TEST_ID: Outcome.ERROR}
    assert "longer than 1s" in report.failures[TIMEOUT_TEST_ID]


def test_bad_pytest_args_are_a_config_problem(tmp_path: Path):
    repo = suite_repo(tmp_path, "def test_ok():\n    pass\n")
    with pytest.raises(SandboxError, match="pytest rejected the arguments"):
        asyncio.run(run_tests(DEV_ENV, spec(pytest_args=("--no-such-flag",)), repo, tmp_path / "s"))


def test_a_crash_without_a_report_is_explained(tmp_path: Path):
    broken = Env(side="v2", root=tmp_path / "no-env")
    (broken.root / "bin").mkdir(parents=True)
    broken.python.write_text("#!/bin/sh\necho exploded\nexit 3\n")
    broken.python.chmod(0o755)
    with pytest.raises(SandboxError, match=r"did not produce a report.*exploded"):
        asyncio.run(run_tests(broken, spec(), tmp_path, tmp_path / "s"))


def test_unreadable_reports_are_sandbox_errors(tmp_path: Path):
    fake = Env(side="v2", root=tmp_path / "env")
    (fake.root / "bin").mkdir(parents=True)
    script = '#!/bin/sh\nfor a in "$@"; do case $a in --junitxml=*) echo \'<broken\' > "${a#--junitxml=}";; esac; done\nexit 1\n'
    fake.python.write_text(script)
    fake.python.chmod(0o755)
    with pytest.raises(SandboxError, match="unreadable JUnit report"):
        asyncio.run(run_tests(fake, spec(), tmp_path, tmp_path / "s"))


def test_fingerprint_changes_with_dependencies(tmp_path: Path):
    repo = make_repo(tmp_path, {"pyproject.toml": "[project]\nname='a'\n"})
    before = fingerprint(spec(), "v2", repo)
    assert fingerprint(spec(), "v1", repo) != before
    (repo / "pyproject.toml").write_text("[project]\nname='b'\n")
    assert fingerprint(spec(), "v2", repo) != before


def test_build_env_installs_with_the_pin_and_reuses(tmp_path: Path, monkeypatch):
    calls = []

    async def fake_run(args, **kwargs):
        calls.append(args)
        if args[1] == "venv":
            python = Path(args[-1]) / "bin" / "python"
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("")
        return procs.ProcResult(0, "")

    monkeypatch.setattr(procs, "run", fake_run)
    monkeypatch.setattr(sandbox, "uv_binary", lambda: "uv")
    repo = make_repo(tmp_path / "repo", {"pyproject.toml": ""})
    env = asyncio.run(build_env(spec(), "v1", repo, tmp_path / "env"))
    install = calls[1]
    assert install[:3] == ["uv", "pip", "install"]
    assert "--override" in install
    assert install[-1] == "pydantic>=1.10.13,<2"
    assert (tmp_path / "env" / "pydantic-override.txt").read_text() == "pydantic>=1.10.13,<2\n"
    assert asyncio.run(build_env(spec(), "v1", repo, tmp_path / "env")) == env
    assert len(calls) == 2  # the second call reused the stamped venv


@pytest.mark.parametrize(
    ("fail_at", "message"), [("venv", "Could not create a Python 3.12 venv"), ("pip", "Fix `install`")]
)
def test_build_env_failures_explain(tmp_path: Path, monkeypatch, fail_at, message):
    async def fake_run(args, **kwargs):
        return procs.ProcResult(1 if args[1] == fail_at else 0, "uv: nope")

    monkeypatch.setattr(procs, "run", fake_run)
    monkeypatch.setattr(sandbox, "uv_binary", lambda: "uv")
    (tmp_path / "env").mkdir()
    with pytest.raises(SandboxError, match=message):
        asyncio.run(build_env(spec(), "v2", tmp_path, tmp_path / "env"))


def test_missing_uv_says_how_to_install(monkeypatch):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    with pytest.raises(SandboxError, match=r"docs\.astral\.sh/uv"):
        sandbox.uv_binary()


def test_codemod_paths_must_stay_inside_the_repo(tmp_path: Path):
    with pytest.raises(CodemodError, match="not inside the repo"):
        asyncio.run(run_bump_pydantic(tmp_path, ("../elsewhere",), tmp_path / "s"))


def test_codemod_failures_are_reported(tmp_path: Path, monkeypatch):
    async def failing(args, **kwargs):
        return procs.ProcResult(1, "Traceback: boom")

    monkeypatch.setattr(procs, "run", failing)
    with pytest.raises(CodemodError, match=r"bump-pydantic failed on \.: Traceback: boom"):
        asyncio.run(run_bump_pydantic(tmp_path, (".",), tmp_path / "s"))


def test_codemod_rewrites_v1_code(tmp_path: Path):
    repo = make_repo(
        tmp_path / "repo",
        {
            "pkg/m.py": "from pydantic import BaseModel, Field\n\nclass A(BaseModel):\n    x: str = Field(..., regex='a')\n"
        },
    )
    asyncio.run(run_bump_pydantic(repo, ("pkg",), tmp_path / "s"))
    assert "pattern='a'" in (repo / "pkg" / "m.py").read_text()


def test_unknown_providers_are_rejected():
    with pytest.raises(ConfigError, match="Unknown provider"):
        make_provider("openai", timeout_seconds=1, max_retries=0)


def test_a_parent_folders_pytest_config_never_leaks_in(tmp_path: Path):
    # Regression: run copies live under the user's project, whose own pytest config
    # (with --cov addopts, say) was picked up for every repo that has none.
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--no-such-plugin-flag"\n')
    repo = suite_repo(tmp_path, "def test_ok():\n    assert True\n")
    report = asyncio.run(run_tests(DEV_ENV, spec(), repo, tmp_path / "scratch"))
    assert report.outcomes == {"tests.test_it::test_ok": Outcome.PASSED}


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("pytest.ini", "", True),
        ("pyproject.toml", "[tool.pytest.ini_options]\n", True),
        ("pyproject.toml", "[project]\nname='x'\n", False),
        ("tox.ini", "[pytest]\n", True),
        ("setup.cfg", "[tool:pytest]\n", True),
        ("setup.cfg", "[metadata]\n", False),
    ],
)
def test_detects_repo_pytest_config(tmp_path: Path, name, content, expected):
    (tmp_path / name).write_text(content)
    assert sandbox.has_pytest_config(tmp_path) is expected
