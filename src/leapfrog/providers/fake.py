"""A deterministic stand-in model: no network, no key, same answer every time.

It "migrates" a file by applying a fixed table of v1 -> v2 rewrites. The first attempt
knows only the mechanical rewrites; a retry (attempt 1+) also knows custom types. That
split is deliberate: on the bundled fixture the first pass leaves one file failing its
tests, so every run exercises retry and escalation exactly like a real model would.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass

from leapfrog.providers.base import Completion, CompletionRequest, estimate_tokens, prompt_chars, tokens_for_chars

FAKE_MODEL = "fake"
Rewrite = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class _Sub:
    pattern: re.Pattern[str]
    replacement: str

    def __call__(self, source: str) -> str:
        return self.pattern.sub(self.replacement, source)


def _sub(pattern: str, replacement: str) -> _Sub:
    return _Sub(re.compile(pattern, re.MULTILINE), replacement)


_TODO_BLOCK = r"^[ \t]*# TODO\[pydantic\]:[^\n]*\n(?:[ \t]*# Check https://docs\.pydantic\.dev[^\n]*\n)?"

MECHANICAL: tuple[Rewrite, ...] = (
    _sub(r"\.dict\(", ".model_dump("),
    _sub(r"\.json\(", ".model_dump_json("),
    _sub(r"\.parse_obj\(", ".model_validate("),
    _sub(r"\.parse_raw\(", ".model_validate_json("),
    _sub(r"\.__fields__\b", ".model_fields"),
    _sub(r"\.update_forward_refs\(", ".model_rebuild("),
    _sub(r"\bregex\s*=", "pattern="),
    _sub(r"\ballow_mutation\s*=\s*False", "frozen=True"),
    _sub(r"\borm_mode\s*=\s*True", "from_attributes=True"),
    _sub(r"parse_obj_as\(([^,()]+(?:\[[^\]]*\])?),\s*", r"TypeAdapter(\1).validate_python("),
    _sub(r"^(from pydantic import [^\n]*)\bparse_obj_as\b", r"\1TypeAdapter"),
    _sub(_TODO_BLOCK + r"(?=[ \t]*model_config)", ""),
)

_VALIDATORS_TODO = re.compile(
    r"^[ \t]*# TODO\[pydantic\]:[^\n]*`__get_validators__`[^\n]*\n(?:[ \t]*# Check https://docs\.pydantic\.dev[^\n]*\n)?",
    re.MULTILINE,
)
_VALIDATORS = re.compile(
    r"(?P<indent>[ \t]+)@classmethod\n"
    r"(?P=indent)def __get_validators__\(cls\):\n"
    r"(?P=indent)    yield cls\.(?P<fn>\w+)\n"
)


def _custom_type(source: str) -> str:
    """__get_validators__ -> __get_pydantic_core_schema__, the v2 hook for custom types."""

    def replace(match: re.Match[str]) -> str:
        indent, fn = match["indent"], match["fn"]
        return (
            f"{indent}@classmethod\n"
            f"{indent}def __get_pydantic_core_schema__(cls, source, handler):\n"
            f"{indent}    return core_schema.no_info_plain_validator_function(cls.{fn})\n"
        )

    migrated = _VALIDATORS_TODO.sub("", source)
    migrated = _VALIDATORS.sub(replace, migrated)
    if migrated == source:
        return source
    return _add_import(migrated, "from pydantic_core import core_schema")


def _add_import(source: str, line: str) -> str:
    if line in source:
        return source
    lines = source.splitlines(keepends=True)
    insert_at = max((i + 1 for i, text in enumerate(lines) if text.startswith(("import ", "from "))), default=0)
    return "".join([*lines[:insert_at], line + "\n", *lines[insert_at:]])


ESCALATED: tuple[Rewrite, ...] = (*MECHANICAL, _custom_type)


def migrate(source: str, attempt: int) -> str:
    """The fake model's whole skill: deterministic rewrites, more of them on a retry."""
    rewrites = MECHANICAL if attempt == 0 else ESCALATED
    for rewrite in rewrites:
        source = rewrite(source)
    return source


class FakeProvider:
    """Answers like a chat model (one fenced Python block) and reports estimated token usage."""

    def __init__(self, latency_seconds: float = 0.0) -> None:
        self._latency_seconds = latency_seconds

    @property
    def name(self) -> str:
        return FAKE_MODEL

    async def complete(self, request: CompletionRequest) -> Completion:
        if self._latency_seconds:
            await asyncio.sleep(self._latency_seconds)
        text = f"```python\n{migrate(request.task.source, request.task.attempt)}```\n"
        return Completion(
            text=text,
            model=request.model,
            input_tokens=tokens_for_chars(prompt_chars(request.messages)),
            output_tokens=estimate_tokens(text),
        )

    async def aclose(self) -> None:
        return None
