"""Sentry Agent Tracing: off without a DSN, and the right gen_ai span tree with one."""

import asyncio
import builtins
import json
from typing import ClassVar

import pytest
import sentry_sdk
from conftest import FakeSuite, ScriptedProvider, lacks
from sentry_sdk.transport import Transport
from test_engine import ALWAYS, Harness

from leapfrog import telemetry
from leapfrog.errors import ProviderError
from leapfrog.meter import Meter
from leapfrog.pricing import MODEL_PREFIX, Budget
from leapfrog.prompt import build_messages
from leapfrog.providers.base import Completion, CompletionRequest, FileTask

DSN = "https://public@o0.ingest.sentry.io/0"
MODEL = f"{MODEL_PREFIX}glm-5p3"


class Recorder(Transport):
    """Keeps every span Sentry would send, instead of sending it."""

    spans: ClassVar[list[dict]] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type == "span":
                for span in item.payload.json["items"]:
                    attributes = {key: value["value"] for key, value in span["attributes"].items()}
                    Recorder.spans.append({**span, "attributes": attributes})


@pytest.fixture
def traced(monkeypatch):
    """Tracing on, with spans recorded locally; returns a function giving the spans sent so far."""
    Recorder.spans = []
    monkeypatch.setenv(telemetry.DSN_ENV, DSN)
    monkeypatch.setenv("SENTRY_AGENT_HINTS", "0")
    real_init = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: real_init(**kwargs, transport=Recorder))
    monkeypatch.setattr(telemetry, "_state", telemetry._State())

    def spans():
        sentry_sdk.flush()
        return Recorder.spans

    yield spans
    monkeypatch.delenv(telemetry.DSN_ENV)
    real_init(dsn="")  # an empty DSN: the SDK is off again for the next test


def by_op(spans, op):
    return [span for span in spans if span["attributes"].get("sentry.op") == op]


def test_off_without_a_dsn(monkeypatch):
    monkeypatch.delenv(telemetry.DSN_ENV, raising=False)
    monkeypatch.setattr(telemetry, "_state", telemetry._State())
    assert telemetry.init() is False
    assert not telemetry.enabled()
    with telemetry.tool("run_suite_v1") as handle:
        handle.set(anything=1)
        handle.fail("boom")
    telemetry.flush()


def test_a_dsn_without_the_sdk_installed_warns_and_stays_off(monkeypatch, capsys):
    monkeypatch.setenv(telemetry.DSN_ENV, DSN)
    monkeypatch.setattr(telemetry, "_state", telemetry._State())
    real_import = builtins.__import__

    def no_sentry(name, *args, **kwargs):
        if name == "sentry_sdk":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_sentry)
    assert telemetry.init() is False
    assert "uv sync --extra sentry" in capsys.readouterr().err


def test_one_trace_per_run_with_an_agent_per_file_and_chat_and_tool_spans(tmp_path, monkeypatch, traced):
    assert telemetry.init()
    files = {"m.py": "from pydantic import BaseModel\nX.dict()\n"}
    suite = FakeSuite(v1={"t::m": ALWAYS}, v2={"t::m": (lacks("m.py", ".dict("), "m.py")})
    h = Harness(tmp_path, files, suite, monkeypatch)
    provider = ScriptedProvider(
        {("m.py", 0): "this is not python(\n", ("m.py", 1): "from pydantic import BaseModel\nX.model_dump()\n"}
    )
    with telemetry.run("demo", model=MODEL, escalate_model=MODEL, provider="scripted") as root:
        card = h.run(provider)
        root.set(leapfrog__green=card.green)
    spans = traced()

    assert len({span["trace_id"] for span in spans}) == 1
    (swarm,) = [span for span in spans if span.get("is_segment")]
    assert swarm["name"] == "invoke_agent Leapfrog swarm"
    assert swarm["attributes"]["leapfrog.green"] is True

    workers = [span for span in by_op(spans, "gen_ai.invoke_agent") if "leapfrog.file" in span["attributes"]]
    assert [(w["attributes"]["gen_ai.agent.name"], w["attributes"]["leapfrog.outcome"]) for w in workers] == [
        ("Leapfrog file worker", "rejected"),
        ("Leapfrog retry worker", "accepted"),
    ]
    rounds = {span["span_id"]: span for span in spans if span["attributes"].get("sentry.op") == "leapfrog.round"}
    assert all(w["parent_span_id"] in rounds for w in workers)  # never nested under a sibling worker
    assert len({w["attributes"]["gen_ai.conversation.id"] for w in workers}) == 1  # one file, one conversation

    chats = by_op(spans, "gen_ai.chat")
    assert len(chats) == 2
    assert {c["parent_span_id"] for c in chats} == {w["span_id"] for w in workers}
    first = chats[0]["attributes"]
    assert first["gen_ai.request.model"] == "auto"
    assert first["gen_ai.usage.input_tokens"] == 100
    assert first["gen_ai.usage.output_tokens"] == 50
    assert first["gen_ai.cost.total_tokens"] == 0.0
    assert first["leapfrog.cost_source"] == "unbilled"
    assert "gen_ai.input.messages" not in first  # content is opt-in

    tools = {}
    for span in by_op(spans, "gen_ai.execute_tool"):
        tools.setdefault(span["attributes"]["gen_ai.tool.name"], []).append(span)
    assert {"build_env", "run_suite_v1", "bump_pydantic", "run_suite_codemod", "check_candidate"} <= set(tools)
    broken = [span for span in tools["check_candidate"] if span["status"] == "error"]
    assert [span["attributes"]["error.type"] for span in broken] == ["syntax_error"]
    (verified,) = tools["verify_candidate"]
    assert json.loads(verified["attributes"]["gen_ai.tool.call.result"])["gained"] == 1
    assert verified["attributes"]["gen_ai.agent.name"] == "Leapfrog retry worker"


def test_content_is_recorded_only_when_asked(traced):
    assert telemetry.init(record_content=True)
    task = FileTask(path="a.py", source="x = 1\n", attempt=0)
    request = CompletionRequest(model=MODEL, messages=build_messages(task), max_output_tokens=64, task=task)

    class Reasoner:
        name = "fireworks"

        async def complete(self, request):
            return Completion(
                "```python\nx = 2\n```",
                "glm-5p3",
                40,
                20,
                cost_usd=0.0001,
                finish_reason="stop",
                reasoning="think",
                reasoning_tokens=5,
                cached_tokens=30,
                http_attempts=2,
            )

        async def aclose(self):
            return None

    asyncio.run(Meter(Reasoner(), Budget(1.0), billed=True).complete(request))
    (chat,) = by_op(traced(), "gen_ai.chat")
    attributes = chat["attributes"]
    assert attributes["gen_ai.system_instructions"].startswith("You are a senior Python engineer")
    assert json.loads(attributes["gen_ai.input.messages"])[0]["role"] == "user"
    parts = json.loads(attributes["gen_ai.output.messages"])[0]["parts"]
    assert [part["type"] for part in parts] == ["reasoning", "text"]
    assert attributes["gen_ai.usage.reasoning.output_tokens"] == 5
    assert attributes["gen_ai.usage.cache_read.input_tokens"] == 30
    assert attributes["gen_ai.response.model"] == "glm-5p3"
    assert attributes["gen_ai.cost.total_tokens"] == pytest.approx(0.0001)
    assert attributes["leapfrog.cost_source"] == "provider"
    assert attributes["leapfrog.http_attempts"] == 2


def test_a_failed_call_marks_its_span_as_an_error(traced):
    assert telemetry.init()
    task = FileTask(path="a.py", source="x = 1\n", attempt=1)
    request = CompletionRequest(model=MODEL, messages=build_messages(task), max_output_tokens=64, task=task)

    class Failing:
        name = "fireworks"

        async def complete(self, request):
            raise ProviderError("Fireworks returned an empty message. Re-run.")

        async def aclose(self):
            return None

    with pytest.raises(ProviderError):
        asyncio.run(Meter(Failing(), Budget(1.0), billed=True).complete(request))
    (chat,) = by_op(traced(), "gen_ai.chat")
    assert chat["status"] == "error"
    assert chat["attributes"]["error.type"] == "ProviderError"
    assert chat["attributes"]["gen_ai.agent.name"] == "Leapfrog retry worker"
