import asyncio

from leapfrog.prompt import build_messages, extract_code
from leapfrog.providers.base import CompletionRequest, FileTask
from leapfrog.providers.fake import FakeProvider, migrate

CUSTOM_TYPE = (
    "class Money(Decimal):\n"
    "    @classmethod\n"
    "    # TODO[pydantic]: We couldn't refactor `__get_validators__`, please create the `__get_pydantic_core_schema__` manually.\n"
    "    # Check https://docs.pydantic.dev/latest/migration/#defining-custom-types for more information.\n"
    "    def __get_validators__(cls):\n"
    "        yield cls.validate\n"
)


def test_first_attempt_does_mechanical_rewrites():
    source = "from pydantic import parse_obj_as\nx = Order.parse_obj(p).dict()\ny = parse_obj_as(List[Item], rows)\nItem.__fields__\n"
    assert migrate(source, attempt=0) == (
        "from pydantic import TypeAdapter\nx = Order.model_validate(p).model_dump()\n"
        "y = TypeAdapter(List[Item]).validate_python(rows)\nItem.model_fields\n"
    )


def test_codemod_todo_above_model_config_is_resolved():
    source = (
        "    # TODO[pydantic]: The following keys were removed: `allow_mutation`.\n"
        "    # Check https://docs.pydantic.dev/dev-v2/migration/#changes-to-config for more information.\n"
        "    model_config = ConfigDict(allow_mutation=False)\n"
    )
    assert migrate(source, attempt=0) == "    model_config = ConfigDict(frozen=True)\n"


def test_custom_types_need_a_retry():
    assert migrate(CUSTOM_TYPE, attempt=0) == CUSTOM_TYPE
    migrated = migrate("from decimal import Decimal\n" + CUSTOM_TYPE, attempt=1)
    assert "__get_validators__" not in migrated
    assert "core_schema.no_info_plain_validator_function(cls.validate)" in migrated
    assert migrated.startswith("from decimal import Decimal\nfrom pydantic_core import core_schema\n")


def test_custom_type_import_is_added_once_even_without_imports():
    migrated = migrate(CUSTOM_TYPE, attempt=2)
    assert migrated.count("from pydantic_core import core_schema") == 1
    assert migrate(migrated, attempt=1) == migrated


def test_provider_answers_in_a_code_block_with_token_estimates():
    task = FileTask(path="a.py", source="x = A.parse_obj(p)\n", attempt=0)
    request = CompletionRequest(model="auto", messages=build_messages(task), max_output_tokens=100, task=task)
    completion = asyncio.run(FakeProvider().complete(request))
    assert extract_code(completion.text) == "x = A.model_validate(p)\n"
    assert completion.model == "auto"
    assert completion.input_tokens > 0
    assert completion.output_tokens > 0
    assert FakeProvider().name == "fake"
    asyncio.run(FakeProvider().aclose())


def test_latency_is_simulated():
    task = FileTask(path="a.py", source="x = 1\n", attempt=0)
    request = CompletionRequest(model="m", messages=build_messages(task), max_output_tokens=10, task=task)
    assert extract_code(asyncio.run(FakeProvider(latency_seconds=0.01).complete(request)).text) == "x = 1\n"
