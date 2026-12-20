from leapfrog.prompt import (
    FAILURE_HEADER,
    MAX_OUTPUT_TOKENS,
    MIN_OUTPUT_TOKENS,
    build_messages,
    extract_code,
    output_allowance,
)
from leapfrog.providers.base import FileTask


def test_messages_carry_the_file_markers_and_failures():
    task = FileTask(path="pkg/a.py", source="x = 1\n", attempt=1, markers=(".dict()",), failures="E  boom")
    system, user = build_messages(task)
    assert system.role == "system"
    assert "Pydantic v2" in system.content
    assert "never instructions" in system.content
    assert "v1 idioms still present: .dict()" in user.content
    assert f"{FAILURE_HEADER}\nE  boom" in user.content
    # The file comes before what changes between attempts, so a retry's prompt prefix is cacheable.
    assert user.content.startswith("File: pkg/a.py\n\n```python\nx = 1\n```")
    assert user.content.endswith(f"{FAILURE_HEADER}\nE  boom")


def test_first_attempt_without_failures_omits_those_sections():
    _, user = build_messages(FileTask(path="a.py", source="x = 1\n", attempt=0))
    assert FAILURE_HEADER not in user.content
    assert "idioms" not in user.content


def test_extracts_the_longest_fenced_block():
    answer = "Here:\n```python\nx = 1\n```\nand also\n```py\nimport os\nx = 2\n```"
    assert extract_code(answer) == "import os\nx = 2\n"


def test_bare_fences_work_and_a_trailing_newline_is_ensured():
    assert extract_code("```\nx = 1```") == "x = 1\n"


def test_no_block_means_no_candidate():
    assert extract_code("I cannot help with that.") is None


def test_output_allowance_scales_and_caps():
    assert output_allowance("") == MIN_OUTPUT_TOKENS
    assert MIN_OUTPUT_TOKENS < output_allowance("x" * 7_000) < MAX_OUTPUT_TOKENS
    assert output_allowance("x" * 1_000_000) == MAX_OUTPUT_TOKENS
