"""Deterministic checks a candidate must pass before its tests are even run.

The repo's tests are the verifier, so a candidate must never win by weakening them: a
test file may not lose test functions or asserts, and no file may gain skip/xfail marks.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

_SKIP_MARKS = re.compile(
    r"\bpytest\.(?:skip|xfail|importorskip)\b|@pytest\.mark\.(?:skip|skipif|xfail)\b|#\s*pragma:\s*no cover"
)


NO_CHANGE = "no change"


@dataclass(frozen=True, slots=True)
class Verdict:
    ok: bool
    reason: str = ""


OK = Verdict(ok=True)


def is_test_file(path: str) -> bool:
    pure = PurePosixPath(path)
    return (
        pure.name.startswith("test_")
        or pure.name.endswith("_test.py")
        or "tests" in pure.parts
        or pure.name == "conftest.py"
    )


def check(path: str, before: str, after: str) -> Verdict:
    if after == before:
        return Verdict(ok=False, reason=NO_CHANGE)
    try:
        tree_after = ast.parse(after)
    except SyntaxError as exc:
        return Verdict(ok=False, reason=f"not valid Python (line {exc.lineno})")
    if len(_SKIP_MARKS.findall(after)) > len(_SKIP_MARKS.findall(before)):
        return Verdict(ok=False, reason="adds a skip, xfail or no-cover mark")
    if is_test_file(path):
        tree_before = ast.parse(before)
        if _count_tests(tree_after) < _count_tests(tree_before):
            return Verdict(ok=False, reason="removes test functions")
        if _count_asserts(tree_after) < _count_asserts(tree_before):
            return Verdict(ok=False, reason="removes assertions")
    return OK


def _count_tests(tree: ast.AST) -> int:
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test")
    )


def _count_asserts(tree: ast.AST) -> int:
    asserts = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Assert))
    raises = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr in {"raises", "warns"})
    return asserts + raises
