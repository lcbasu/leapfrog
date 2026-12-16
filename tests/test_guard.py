import pytest

from leapfrog.guard import check, is_test_file

TEST_BEFORE = "def test_a():\n    assert f() == 1\n\ndef test_b():\n    with pytest.raises(E):\n        g()\n"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/x.py", True),
        ("pkg/test_a.py", True),
        ("pkg/a_test.py", True),
        ("conftest.py", True),
        ("pkg/a.py", False),
    ],
)
def test_detects_test_files(path, expected):
    assert is_test_file(path) is expected


def test_accepts_a_real_change():
    assert check("pkg/a.py", "x = A.dict()\n", "x = A.model_dump()\n").ok


def test_rejects_no_change_and_invalid_python():
    assert check("a.py", "x = 1\n", "x = 1\n").reason == "no change"
    assert check("a.py", "x = 1\n", "x = (\n").reason.startswith("not valid Python")


def test_rejects_new_skip_marks_anywhere():
    verdict = check("pkg/a.py", "x = 1\n", "import pytest\npytest.skip('later')\nx = 2\n")
    assert verdict.reason == "adds a skip, xfail or no-cover mark"


def test_test_files_cannot_lose_tests_or_assertions():
    assert check("tests/t.py", TEST_BEFORE, "def test_a():\n    assert f() == 1\n").reason == "removes test functions"
    weaker = TEST_BEFORE.replace("assert f() == 1", "f()")
    assert check("tests/t.py", TEST_BEFORE, weaker).reason == "removes assertions"


def test_test_files_may_be_migrated():
    migrated = TEST_BEFORE.replace("f()", "f().model_dump()")
    assert check("tests/t.py", TEST_BEFORE, migrated).ok
