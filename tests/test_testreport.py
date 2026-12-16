from pathlib import Path

import pytest

from leapfrog.testreport import Outcome, implicated_files, module_map, parse_junit, quoted_names

JUNIT = """<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">
<testcase classname="tests.test_a" name="test_ok" time="0.1"/>
<testcase classname="tests.test_a" name="test_bad[1-2]" time="0.1"><failure message="assert 1 == 2">tests/test_a.py:9: in test_bad
    assert f() == 2
E   assert 1 == 2</failure></testcase>
<testcase classname="tests.test_a" name="test_skip"><skipped message="later"/></testcase>
<testcase classname="" name="tests.test_b"><error message="collection failure">tests/test_b.py:1: in &lt;module&gt;
pkg/models.py:10: in &lt;module&gt;
E   PydanticUserError: `regex` is removed</error></testcase>
</testsuite></testsuites>"""


def test_parses_every_outcome():
    report = parse_junit(JUNIT)
    assert report.outcomes == {
        "tests.test_a::test_ok": Outcome.PASSED,
        "tests.test_a::test_bad[1-2]": Outcome.FAILED,
        "tests.test_a::test_skip": Outcome.SKIPPED,
        "tests.test_b": Outcome.ERROR,
    }
    assert report.passed == {"tests.test_a::test_ok"}
    assert "assert 1 == 2" in report.failures["tests.test_a::test_bad[1-2]"]
    assert report.passed_in(frozenset({"tests.test_a::test_ok", "gone"})) == {"tests.test_a::test_ok"}


def test_failure_text_keeps_the_tail():
    long = (
        '<testsuites><testcase classname="t" name="x"><failure message="m">'
        + "a" * 10_000
        + "END</failure></testcase></testsuites>"
    )
    text = parse_junit(long).failures["t::x"]
    assert text.endswith("END")
    assert len(text) == 4_000


def test_unreadable_reports_raise_value_error():
    with pytest.raises(ValueError, match="unreadable"):
        parse_junit("<testsuites>")


def test_innermost_repo_frame_wins(tmp_path: Path):
    text = parse_junit(JUNIT).failures["tests.test_b"]
    files = frozenset({"tests/test_b.py", "pkg/models.py"})
    assert implicated_files(text, tmp_path, files) == ["pkg/models.py"]


def test_absolute_frames_inside_the_repo_resolve(tmp_path: Path):
    text = f'File "{tmp_path}/pkg/a.py", line 3, in f\nFile "/usr/lib/python3.12/json.py", line 1'
    assert implicated_files(text, tmp_path, frozenset({"pkg/a.py"})) == ["pkg/a.py"]


def test_modules_named_in_messages_are_implicated(tmp_path: Path):
    text = "PydanticSchemaGenerationError: Unable to generate pydantic-core schema for <class 'shop.money.Money'>"
    assert implicated_files(text, tmp_path, frozenset({"src/shop/money.py", "src/shop/__init__.py"})) == [
        "src/shop/money.py"
    ]


def test_single_word_names_do_not_match_packages(tmp_path: Path):
    assert implicated_files("shop is broken", tmp_path, frozenset({"shop/__init__.py"})) == []


def test_module_map_handles_layouts():
    assert module_map(frozenset({"src/a/b.py", "a/__init__.py", "top.py"})) == {
        "a.b": "src/a/b.py",
        "a": "a/__init__.py",
        "top": "top.py",
    }


def test_quoted_names():
    assert quoted_names("`__get_validators__` is deprecated, use `__get_pydantic_core_schema__`") == {
        "__get_validators__",
        "__get_pydantic_core_schema__",
    }
