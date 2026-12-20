"""Opt-in Sentry Agent Tracing: one trace per upgrade, in Sentry's gen_ai span shape.

Off unless SENTRY_DSN is set (and the `sentry` extra is installed); when off, every helper here
is a no-op and Leapfrog behaves exactly as before. The trace of one run looks like:

    invoke_agent Leapfrog swarm                 the run (one trace per repo)
    ├── execute_tool build_env / run_suite_v1 / bump_pydantic / run_suite_codemod
    └── round N
        ├── invoke_agent Leapfrog file worker   one per file (Leapfrog retry worker on a retry)
        │   ├── chat <model>                    the model call: tokens, billed cost, routed model
        │   ├── execute_tool check_candidate    code block present, valid Python, tests not weakened
        │   └── execute_tool verify_candidate   the suite on a private copy with only this change
        ├── execute_tool verify_merge           the merged round, verified again
        └── execute_tool verify_together        changes that only work together

Each file's attempts share one gen_ai.conversation.id, so Sentry's Conversations view replays a
file's upgrade: the first try, the failing tests fed back, the retry. Prompts and answers (repo
source code) are recorded only with --trace-content or LEAPFROG_TRACE_CONTENT=1; token counts,
models, costs, timings and outcomes are always recorded. Trace headers are never sent to the
model provider. Spans follow docs.sentry.io/platforms/python/agent-tracing/manual-instrumentation
(read 20 Dec 2026).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import metadata
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sentry_sdk.traces import Span

    from leapfrog.providers.base import Completion, CompletionRequest

DSN_ENV = "SENTRY_DSN"
CONTENT_ENV = "LEAPFROG_TRACE_CONTENT"
ENVIRONMENT_ENV = "SENTRY_ENVIRONMENT"
PIPELINE = "leapfrog pydantic-v1-to-v2"
SWARM_AGENT = "Leapfrog swarm"
FILE_AGENT = "Leapfrog file worker"
RETRY_AGENT = "Leapfrog retry worker"
MAX_RESULT_CHARS = 2_000  # tool results are summaries; failure output is clipped
_TRUE = {"1", "true", "yes", "on"}

Attr = str | int | float | bool


@dataclass(slots=True)
class _State:
    enabled: bool = False
    record_content: bool = False
    run_id: str = ""


_state = _State()


def init(*, record_content: bool = False) -> bool:
    """Start tracing when SENTRY_DSN is set. Returns whether tracing is on. Never raises."""
    dsn = os.environ.get(DSN_ENV, "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk  # noqa: PLC0415 - optional dependency, imported only when tracing is asked for
    except ImportError:
        print(
            f"leapfrog: {DSN_ENV} is set but sentry-sdk is not installed; tracing is off. "
            "Install it with `uv sync --extra sentry`.",
            file=sys.stderr,
        )
        return False
    from sentry_sdk.integrations.stdlib import StdlibIntegration  # noqa: PLC0415

    sentry_sdk.init(
        dsn=dsn,
        # The stdlib integration would add a span per subprocess with its full command line (local
        # paths); the test runs are already traced as tools. httpx stays: it shows HTTP retries.
        disabled_integrations=[StdlibIntegration],
        traces_sample_rate=1.0,
        trace_propagation_targets=[],  # never add trace headers to calls to Fireworks or GitHub
        data_collection={"user_info": False, "stack_frame_variables": False},  # frames could hold the API key
        environment=os.environ.get(ENVIRONMENT_ENV) or "local",
        release=f"leapfrog@{_version()}",
    )
    _state.enabled = True
    _state.record_content = record_content or os.environ.get(CONTENT_ENV, "").strip().lower() in _TRUE
    return True


def enabled() -> bool:
    return _state.enabled


def flush() -> None:
    if _state.enabled:
        import sentry_sdk  # noqa: PLC0415

        sentry_sdk.flush(timeout=10)


def _version() -> str:
    try:
        return metadata.version("leapfrog")
    except metadata.PackageNotFoundError:  # pragma: no cover - always installed in practice
        return "0"


class Handle:
    """What instrumented code holds while a span is open. The no-op handle drops everything."""

    def __init__(self, span: Span | None = None) -> None:
        self._span = span

    def set(self, **attributes: Attr | None) -> None:
        if self._span is None:
            return
        for key, value in attributes.items():
            if value is not None:
                self._span.set_attribute(key.replace("__", "."), value)

    def fail(self, error_type: str, message: str = "") -> None:
        """Mark the span as an error (Sentry's Tool Errors widget counts these)."""
        if self._span is None:
            return
        self._span.status = "error"
        self._span.set_attribute("error.type", error_type)
        if message:
            self._span.set_attribute("sentry.status.message", message[:MAX_RESULT_CHARS])


NOOP = Handle()


@contextmanager
def _span(name: str, op: str, attributes: dict[str, Attr | None]) -> Iterator[Handle]:
    if not _state.enabled:
        yield NOOP
        return
    import sentry_sdk  # noqa: PLC0415

    clean = {key: value for key, value in attributes.items() if value is not None}
    # Workers run as concurrent asyncio tasks that inherit the same scope object; fork it first so
    # each task's span stack is its own and parallel workers never become each other's children.
    with sentry_sdk.new_scope(), sentry_sdk.start_span(name=name, attributes={"sentry.op": op, **clean}) as span:
        handle = Handle(span)
        try:
            yield handle
        except BaseException as exc:
            handle.fail(type(exc).__name__, str(exc))
            raise


def annotate(**attributes: Attr | None) -> None:
    """Set attributes on whatever span is open (an agent's, inside a worker)."""
    if not _state.enabled:
        return
    import sentry_sdk  # noqa: PLC0415

    span = sentry_sdk.get_current_span()
    if span is not None:
        Handle(span).set(**attributes)


# The run ----------------------------------------------------------------------------


@contextmanager
def run(repo: str, *, model: str, escalate_model: str, provider: str) -> Iterator[Handle]:
    """The root span of one upgrade: a new trace, the swarm as the top agent."""
    if not _state.enabled:
        yield NOOP
        return
    import sentry_sdk  # noqa: PLC0415

    with sentry_sdk.isolation_scope():  # a run (or each repo of a bench) is its own trace
        sentry_sdk.new_trace()
        _state.run_id = uuid.uuid4().hex[:12]
        with _span(
            f"invoke_agent {SWARM_AGENT}",
            "gen_ai.invoke_agent",
            {
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": SWARM_AGENT,
                "gen_ai.pipeline.name": PIPELINE,
                "gen_ai.provider.name": provider,
                "gen_ai.request.model": model,
                "leapfrog.repo": repo,
                "leapfrog.run_id": _state.run_id,
                "leapfrog.escalate_model": escalate_model,
            },
        ) as handle:
            yield handle


@contextmanager
def round_span(number: int, files: int) -> Iterator[Handle]:
    with _span(f"round {number}", "leapfrog.round", {"leapfrog.round": number, "leapfrog.files": files}) as handle:
        yield handle


def agent_name(attempt: int) -> str:
    return FILE_AGENT if attempt == 0 else RETRY_AGENT


def conversation_id(path: str) -> str:
    """One conversation per file per run: its attempts read as turns. Short and opaque, as Sentry asks."""
    digest = hashlib.sha256(path.encode()).hexdigest()[:10]
    return f"lf_{_state.run_id or 'local'}_{digest}"


@contextmanager
def agent(path: str, attempt: int, round_number: int) -> Iterator[Handle]:
    name = agent_name(attempt)
    with _span(
        f"invoke_agent {name}",
        "gen_ai.invoke_agent",
        {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": name,
            "gen_ai.pipeline.name": PIPELINE,
            "gen_ai.conversation.id": conversation_id(path),
            "leapfrog.file": path,
            "leapfrog.attempt": attempt,
            "leapfrog.round": round_number,
        },
    ) as handle:
        yield handle


# Model calls ------------------------------------------------------------------------


@contextmanager
def chat(request: CompletionRequest, provider: str) -> Iterator[Handle]:
    task = request.task
    system = next((m.content for m in request.messages if m.role == "system"), None)
    users = [m for m in request.messages if m.role != "system"]
    attributes: dict[str, Attr | None] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": provider,
        "gen_ai.request.model": request.model,
        "gen_ai.request.max_tokens": request.max_output_tokens,
        "gen_ai.agent.name": agent_name(task.attempt),
        "gen_ai.pipeline.name": PIPELINE,
        "gen_ai.conversation.id": conversation_id(task.path),
        "leapfrog.file": task.path,
        "leapfrog.attempt": task.attempt,
        "leapfrog.prompt_chars": sum(len(m.content) for m in request.messages),
        "leapfrog.source_chars": len(task.source),
        "leapfrog.failure_chars": len(task.failures),
        "leapfrog.repair": task.repair or None,
    }
    if _state.record_content:
        attributes["gen_ai.system_instructions"] = system
        attributes["gen_ai.input.messages"] = _messages([(m.role, m.content) for m in users])
    with _span(f"chat {request.model}", "gen_ai.chat", attributes) as handle:
        yield handle


def record_completion(handle: Handle, completion: Completion, cost_usd: float, *, billed: bool) -> None:
    """Response model, tokens and cost. The cost is what Leapfrog charged against --max-usd for this call."""
    source = "provider" if completion.cost_usd is not None else "list price"
    attributes: dict[str, Attr | None] = {
        "gen_ai.response.model": completion.model,
        "gen_ai.response.finish_reasons": json.dumps([completion.finish_reason or "stop"]),
        "gen_ai.usage.input_tokens": completion.input_tokens,
        "gen_ai.usage.output_tokens": completion.output_tokens,
        "gen_ai.usage.total_tokens": completion.input_tokens + completion.output_tokens,
        "gen_ai.usage.reasoning.output_tokens": completion.reasoning_tokens,
        "gen_ai.usage.cache_read.input_tokens": completion.cached_tokens,
        "leapfrog.http_attempts": completion.http_attempts,
        "leapfrog.reasoning_chars": len(completion.reasoning) if completion.reasoning else 0,
        "leapfrog.answer_chars": len(completion.text),
        "leapfrog.cost_source": source if billed else "unbilled",
    }
    handle.set(**attributes)
    # A numeric total makes Sentry keep our cost instead of estimating one (docs.sentry.io/product/agents/costs).
    handle.set(**{"gen_ai.cost.total_tokens": round(cost_usd, 8)})
    if _state.record_content:
        parts: list[dict[str, Any]] = []
        if completion.reasoning:
            parts.append({"type": "reasoning", "content": completion.reasoning})
        parts.append({"type": "text", "content": completion.text})
        handle.set(**{"gen_ai.output.messages": json.dumps([{"role": "assistant", "parts": parts}])})


def _messages(messages: Sequence[tuple[str, str]]) -> str:
    return json.dumps([{"role": role, "parts": [{"type": "text", "content": content}]} for role, content in messages])


# Tools ------------------------------------------------------------------------------

TOOL_DESCRIPTIONS = {
    "build_env": "Build a fresh uv virtualenv with the repo's dependencies and Pydantic pinned",
    "run_suite_v1": "Run the repo's tests on Pydantic v1 to define the suite",
    "bump_pydantic": "Apply the official bump-pydantic codemod",
    "run_suite_codemod": "Run the suite on Pydantic v2 after the codemod",
    "check_candidate": "Extract the model's file and check it: code block, valid Python, no weakened tests",
    "verify_candidate": "Run the suite on a private copy of the repo with only this file changed",
    "verify_merge": "Run the suite on the repo with every accepted change of the round merged",
    "verify_merge_retry": "Run the suite again after backing out the changes that broke the merge",
    "verify_together": "Run the suite with changes that gained nothing alone, applied together",
}


@contextmanager
def tool(name: str, arguments: dict[str, Any] | None = None, *, agent_name: str | None = None) -> Iterator[Handle]:
    with _span(
        f"execute_tool {name}",
        "gen_ai.execute_tool",
        {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.tool.description": TOOL_DESCRIPTIONS.get(name),
            "gen_ai.agent.name": agent_name or SWARM_AGENT,
            "gen_ai.pipeline.name": PIPELINE,
            "gen_ai.tool.call.arguments": json.dumps(arguments) if arguments is not None else None,
        },
    ) as handle:
        yield handle


def tool_result(handle: Handle, result: dict[str, Any]) -> None:
    handle.set(**{"gen_ai.tool.call.result": json.dumps(result)[:MAX_RESULT_CHARS]})
