"""The provider interface every model backend implements."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

CHARS_PER_TOKEN = 3.5  # code tokenises denser than prose; used only where a provider reports no usage


@dataclass(frozen=True, slots=True)
class Message:
    role: str  # "system" | "user" | "assistant"
    content: str


@dataclass(frozen=True, slots=True)
class FileTask:
    """The structured job behind a prompt. Real models read the messages; the fake reads this."""

    path: str
    source: str
    attempt: int  # 0 = first try on the fast model; 1+ = retry with failure context on the escalation model
    markers: tuple[str, ...] = ()
    failures: str = ""
    previous_answer: str = ""  # with `repair`: the model's answer that could not be applied
    repair: str = ""  # why the previous answer could not be used; asks again for the whole file
    output_boost: int = 0  # extra output tokens, after an answer was cut off at the limit


@dataclass(frozen=True, slots=True)
class CompletionRequest:
    model: str
    messages: tuple[Message, ...]
    max_output_tokens: int
    task: FileTask


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    model: str  # the model that actually answered (a router may pick a different one)
    input_tokens: int
    output_tokens: int
    truncated: bool = False
    cost_usd: float | None = None  # the provider's own billed cost for the call, when it reports one
    finish_reason: str = ""  # as the provider reported it ("stop", "length", ...)
    reasoning: str = ""  # the model's thinking, when it returns it separately from the answer
    reasoning_tokens: int | None = None  # part of output_tokens, when the provider reports it
    cached_tokens: int | None = None  # part of input_tokens served from the prompt cache, when reported
    http_attempts: int = 1  # requests sent for this call, retries included


class Provider(Protocol):
    """Async so hundreds of files can be in flight at once on one event loop."""

    @property
    def name(self) -> str: ...

    async def complete(self, request: CompletionRequest) -> Completion: ...

    async def aclose(self) -> None: ...


def tokens_for_chars(chars: int, chars_per_token: float = CHARS_PER_TOKEN) -> int:
    return math.ceil(chars / chars_per_token)


def estimate_tokens(text: str) -> int:
    return tokens_for_chars(len(text))


def prompt_chars(messages: tuple[Message, ...]) -> int:
    return sum(len(message.content) for message in messages)
