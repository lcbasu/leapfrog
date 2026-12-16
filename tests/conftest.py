"""Shared test helpers: a scripted model and a fake test suite, so engine tests need no network or venv."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from leapfrog.errors import ProviderError
from leapfrog.providers.base import Completion, CompletionRequest
from leapfrog.sandbox import Env
from leapfrog.spec import RepoSpec
from leapfrog.testreport import Outcome, TestReport

FIXTURE = Path(__file__).parent / "fixtures" / "tinyshop"

Answer = str | ProviderError | Callable[[CompletionRequest], str]


@dataclass
class ScriptedProvider:
    """Answers per (path, attempt); unscripted files come back unchanged."""

    answers: dict[tuple[str, int], Answer] = field(default_factory=dict)
    requests: list[CompletionRequest] = field(default_factory=list)
    truncated: frozenset[str] = frozenset()

    @property
    def name(self) -> str:
        return "scripted"

    async def complete(self, request: CompletionRequest) -> Completion:
        self.requests.append(request)
        answer = self.answers.get((request.task.path, request.task.attempt), request.task.source)
        if isinstance(answer, ProviderError):
            raise answer
        text = answer(request) if callable(answer) else answer
        return Completion(
            text=f"```python\n{text}```",
            model=request.model,
            input_tokens=100,
            output_tokens=50,
            truncated=request.task.path in self.truncated,
        )

    async def aclose(self) -> None:
        return None


Check = Callable[[Path], bool]


@dataclass
class FakeSuite:
    """Each test passes when its check holds for the repo; failures point at `blame`."""

    v1: dict[str, Check]
    v2: dict[str, tuple[Check, str] | tuple[Check, str, str]]
    runs: list[Path] = field(default_factory=list)

    async def build_env(self, spec: RepoSpec, side: str, install_copy: Path, env_dir: Path) -> Env:
        del spec, install_copy
        return Env(side=side, root=env_dir)

    async def run_tests(self, env: Env, spec: RepoSpec, root: Path, scratch: Path) -> TestReport:
        del spec, scratch
        self.runs.append(root)
        outcomes: dict[str, Outcome] = {}
        failures: dict[str, str] = {}
        if env.side == "v1":
            for test_id, check in self.v1.items():
                outcomes[test_id] = Outcome.PASSED if check(root) else Outcome.FAILED
            return TestReport(outcomes, failures)
        for test_id, (check, blame, *message) in self.v2.items():
            if check(root):
                outcomes[test_id] = Outcome.PASSED
            else:
                outcomes[test_id] = Outcome.FAILED
                detail = message[0] if message else ""
                failures[test_id] = f'Traceback:\n  File "{root / blame}", line 1, in <module>\nAssertionError {detail}'
        return TestReport(outcomes, failures)


def contains(path: str, text: str) -> Check:
    return lambda root: text in (root / path).read_text(encoding="utf-8")


def lacks(path: str, text: str) -> Check:
    return lambda root: text not in (root / path).read_text(encoding="utf-8")


def make_repo(root: Path, files: dict[str, str]) -> Path:
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


@pytest.fixture
def fixture_repo() -> Path:
    return FIXTURE
