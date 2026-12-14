"""Test outcomes from pytest's JUnit XML, and which repo files a failure points at."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from xml.etree import ElementTree as ET

MAX_FAILURE_CHARS = 4_000  # per test: enough for the traceback tail, small enough for a prompt
FRAMES_PER_FAILURE = 1  # the innermost repo frame is where the fix usually belongs; outer frames only import it
_TRACE_PATH = re.compile(r'File "(?P<a>[^"]+\.py)", line \d+|^(?P<b>[^\s:"\'()]+\.py):\d+', re.MULTILINE)


_DOTTED = re.compile(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b")


_QUOTED = re.compile(r"`([A-Za-z_][\w.]*)`")
MAX_FILES_PER_NAME = 5  # a name found in more files than this (say `BaseModel`) points nowhere


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class TestReport:
    """Outcome and failure text per test id. Collection errors appear as failed pseudo-tests."""

    outcomes: dict[str, Outcome] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)

    @property
    def passed(self) -> frozenset[str]:
        return frozenset(test for test, outcome in self.outcomes.items() if outcome is Outcome.PASSED)

    def passed_in(self, suite: frozenset[str]) -> frozenset[str]:
        return self.passed & suite


def parse_junit(xml_text: str) -> TestReport:
    try:
        root = ET.fromstring(xml_text)  # noqa: S314 - our own pytest run wrote it
    except ET.ParseError as exc:
        raise ValueError(f"pytest wrote an unreadable JUnit report: {exc}") from exc
    outcomes: dict[str, Outcome] = {}
    failures: dict[str, str] = {}
    for case in root.iter("testcase"):
        test_id = _test_id(case)
        outcome, text = _outcome(case)
        outcomes[test_id] = outcome
        if text:
            failures[test_id] = text[-MAX_FAILURE_CHARS:]
    return TestReport(outcomes=outcomes, failures=failures)


def _test_id(case: ET.Element) -> str:
    classname, name = case.get("classname", ""), case.get("name", "")
    return f"{classname}::{name}" if classname else name


def _outcome(case: ET.Element) -> tuple[Outcome, str]:
    for tag, outcome in (("failure", Outcome.FAILED), ("error", Outcome.ERROR)):
        node = case.find(tag)
        if node is not None:
            return outcome, "\n".join(part for part in (node.get("message", ""), node.text or "") if part)
    if case.find("skipped") is not None:
        return Outcome.SKIPPED, ""
    return Outcome.PASSED, ""


def implicated_files(failure_text: str, root: Path, candidates: frozenset[str]) -> list[str]:
    """Repo files a failure points at, most specific first, limited to upgradable files.

    Traceback frames come first (innermost first). Then modules named in the message, such
    as `Unable to generate a schema for <class 'shop.money.Money'>`: Pydantic raises those
    from its own code, so the file that needs the fix appears in no frame.
    """
    frames: list[str] = []
    for match in _TRACE_PATH.finditer(failure_text):
        relative = _relative(match["a"] or match["b"], root)
        if relative in candidates and relative not in frames:
            frames.append(relative)
    frames.reverse()
    found = frames[:FRAMES_PER_FAILURE]
    modules = module_map(candidates)
    for dotted in _DOTTED.findall(failure_text):
        path = _longest_module(dotted, modules)
        if path is not None and path not in found:
            found.append(path)
    return found


def quoted_names(failure_text: str) -> frozenset[str]:
    """Identifiers an error message quotes in backticks, e.g. `__get_validators__` is deprecated."""
    return frozenset(_QUOTED.findall(failure_text))


def module_map(candidates: frozenset[str]) -> dict[str, str]:
    """Dotted module name -> file, for flat and src/ layouts."""
    mapping: dict[str, str] = {}
    for path in candidates:
        parts = path.removesuffix(".py").split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and parts[0] == "src":
            parts = parts[1:]
        if parts:
            mapping[".".join(parts)] = path
    return mapping


def _longest_module(dotted: str, modules: dict[str, str]) -> str | None:
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        found = modules.get(".".join(parts[:end]))
        if found is not None and end > 1:
            return found
    return None


def _relative(raw: str, root: Path) -> str:
    path = Path(raw)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return ""
    return path.as_posix().removeprefix("./")
