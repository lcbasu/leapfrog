"""What Pydantic v1 code looks like after the codemod, and what the models are told.

This module is the one owner of migration knowledge: the planner uses the markers to
find files the codemod left behind, and the prompt embeds the same guide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

NAME = "Pydantic v1 -> v2"
CODEMOD = "bump-pydantic"
V1_REQUIREMENT = "pydantic>=1.10.13,<2"  # 1.10.13 is the first v1 release that supports Python 3.12
V2_REQUIREMENT = "pydantic>=2,<3"


@dataclass(frozen=True, slots=True)
class Marker:
    """A v1 idiom that is removed or deprecated in v2."""

    name: str
    pattern: re.Pattern[str]


def _marker(name: str, pattern: str) -> Marker:
    return Marker(name, re.compile(pattern, re.MULTILINE))


MARKERS: tuple[Marker, ...] = (
    _marker("codemod TODO", r"#\s*TODO\[pydantic\]"),
    _marker("__get_validators__", r"\b__get_validators__\b"),
    _marker("__modify_schema__", r"\b__modify_schema__\b"),
    _marker("@validator", r"@(?:pydantic\.)?validator\b"),
    _marker("@root_validator", r"@(?:pydantic\.)?root_validator\b"),
    _marker("class Config", r"^\s+class Config\b"),
    _marker(".dict()", r"\.dict\("),
    _marker(".json()", r"\.json\("),
    _marker(".copy()", r"\.copy\(\s*(?:update|include|exclude|deep)\b"),
    _marker("parse_obj", r"\bparse_obj\b"),
    _marker("parse_raw", r"\bparse_raw\b"),
    _marker("parse_obj_as", r"\bparse_obj_as\b"),
    _marker("__fields__", r"\b__fields__\b"),
    _marker("update_forward_refs", r"\bupdate_forward_refs\b"),
    _marker(".schema()", r"\.schema\(|\.schema_json\("),
    _marker("construct()", r"\.construct\("),
    _marker("Field(regex=)", r"\bregex\s*="),
    _marker("Field(const=)", r"\bconst\s*=\s*True"),
    _marker("min_items/max_items", r"\b(?:min|max)_items\s*="),
    _marker(
        "v1 config keys",
        r"\b(?:orm_mode|allow_mutation|allow_population_by_field_name|schema_extra|anystr_strip_whitespace|validate_all)\b",
    ),
    _marker("pydantic.typing", r"\bpydantic\.typing\b"),
    _marker("ErrorWrapper", r"\bErrorWrapper\b"),
    _marker("ModelField", r"\bModelField\b"),
    _marker("BaseSettings import", r"from pydantic import[^\n]*\bBaseSettings\b"),
    _marker("ConstrainedTypes", r"\bConstrained(?:Str|Int|Float|List|Decimal|Bytes)\b"),
)

_IMPORTS_PYDANTIC = re.compile(r"^\s*(?:from|import)\s+pydantic\b", re.MULTILINE)


def uses_pydantic(source: str) -> bool:
    return _IMPORTS_PYDANTIC.search(source) is not None


# Idioms that need work even in a file that never imports pydantic (a custom type, say).
_STANDALONE = frozenset({"codemod TODO", "__get_validators__", "__modify_schema__"})


def needs_work(source: str) -> bool:
    """True when a file still holds v1 idioms the swarm should finish."""
    markers = find_markers(source)
    return bool(markers) and (uses_pydantic(source) or not _STANDALONE.isdisjoint(markers))


def find_markers(source: str) -> tuple[str, ...]:
    """Names of the v1 idioms still present, in table order. Empty means nothing obvious is left."""
    return tuple(marker.name for marker in MARKERS if marker.pattern.search(source))


GUIDE = """Migrate this file from Pydantic v1 to Pydantic v2. The official bump-pydantic codemod
has already run; finish what it left. Key changes:
- Config: `class Config` -> `model_config = ConfigDict(...)`; orm_mode -> from_attributes,
  allow_mutation=False -> frozen=True, allow_population_by_field_name -> populate_by_name,
  schema_extra -> json_schema_extra, anystr_strip_whitespace -> str_strip_whitespace,
  validate_all -> validate_default. Remove `# TODO[pydantic]` comments you resolve.
- Validators: @validator -> @field_validator (+ @classmethod; each_item has no equivalent,
  validate the items inside); always=True -> Field(validate_default=True);
  @root_validator -> @model_validator(mode="before"|"after"); after-validators take and return self.
- Methods: .dict() -> .model_dump(), .json() -> .model_dump_json(), .copy() -> .model_copy(),
  parse_obj -> model_validate, parse_raw -> model_validate_json, construct -> model_construct,
  schema() -> model_json_schema(), __fields__ -> model_fields, update_forward_refs -> model_rebuild,
  parse_obj_as(T, x) -> TypeAdapter(T).validate_python(x).
- Fields: regex= -> pattern=, const=True -> Literal type, min_items/max_items -> min_length/max_length.
  Optional[X] no longer implies a default: write `= None` where v1 relied on it.
- Custom types: __get_validators__ -> classmethod __get_pydantic_core_schema__(cls, source, handler)
  returning a pydantic_core.core_schema (e.g. no_info_plain_validator_function(cls.validate));
  __modify_schema__ -> __get_pydantic_json_schema__.
- BaseSettings moved to the pydantic-settings package; pydantic.typing, ErrorWrapper and ModelField
  are gone: use typing / pydantic_core / model_fields (FieldInfo) instead.
Keep behaviour and public names identical. Do not delete, skip or weaken tests."""
