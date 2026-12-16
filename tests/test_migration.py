from leapfrog import migration


def test_finds_v1_idioms_in_table_order():
    source = "class A(BaseModel):\n    class Config:\n        orm_mode = True\n\nA.parse_obj({}).dict()\n"
    assert migration.find_markers(source) == ("class Config", ".dict()", "parse_obj", "v1 config keys")


def test_clean_v2_code_has_no_markers():
    source = "from pydantic import BaseModel, ConfigDict\n\nclass A(BaseModel):\n    model_config = ConfigDict(frozen=True)\n"
    assert migration.find_markers(source) == ()


def test_needs_work_requires_pydantic_unless_the_idiom_is_standalone():
    assert migration.needs_work("from pydantic import BaseModel\nx.dict()\n")
    assert not migration.needs_work("payload.dict()\n")  # a .dict() call in a file that never imports pydantic
    assert migration.needs_work(
        "class Money:\n    @classmethod\n    def __get_validators__(cls):\n        yield cls.v\n"
    )
    assert migration.needs_work("# TODO[pydantic]: We couldn't refactor this\n")


def test_uses_pydantic_matches_both_import_forms():
    assert migration.uses_pydantic("import pydantic\n")
    assert migration.uses_pydantic("  from pydantic.fields import Field\n")
    assert not migration.uses_pydantic("import pydantic_core\n")


def test_guide_names_the_hard_cases():
    for phrase in ("__get_pydantic_core_schema__", "model_validator", "TypeAdapter", "pydantic-settings"):
        assert phrase in migration.GUIDE
