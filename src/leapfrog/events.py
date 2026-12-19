"""What a run reports while it works: phases, one tile per file, scores, spend.

The terminal view, the web view and the recorded JSONL all consume the same events, so
a replay shows exactly what the live run showed.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from leapfrog.portable import portable


class Phase(StrEnum):
    SETUP = "setup"
    BASELINE = "baseline"
    CODEMOD = "codemod"
    SWARM = "swarm"
    DONE = "done"


class Tile(StrEnum):
    QUEUED = "queued"
    WORKING = "working"
    VERIFYING = "verifying"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class Event:
    kind: str  # phase | plan | tile | route | score | usage | done | error
    at: float  # seconds since the run started
    data: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True)

    @staticmethod
    def from_json(line: str) -> Event:
        raw = json.loads(line)
        return Event(kind=str(raw["kind"]), at=float(raw["at"]), data=dict(raw.get("data") or {}))


Sink = Callable[[Event], None]


class Emitter:
    """Stamps events with run time and fans them out to every sink, thread-safely."""

    def __init__(self, *sinks: Sink, clock: Callable[[], float] = time.monotonic) -> None:
        self._sinks = list(sinks)
        self._clock = clock
        self._start = clock()
        self._lock = threading.Lock()

    def emit(self, kind: str, **data: Any) -> None:
        event = Event(kind=kind, at=round(self._clock() - self._start, 3), data=data)
        with self._lock:
            for sink in self._sinks:
                sink(event)

    def elapsed(self) -> float:
        return self._clock() - self._start


class JsonlRecorder:
    """Appends every event to a file, for replay in the web view and for the evidence log.

    Paths are written relative to the file's folder and the home directory as `~`, so a log can be
    committed; live sinks still see the events unchanged.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._base = path.parent
        self._file = path.open("w", encoding="utf-8")

    def __call__(self, event: Event) -> None:
        written = Event(kind=event.kind, at=event.at, data=portable(event.data, self._base))
        self._file.write(written.to_json() + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()


def read_jsonl(path: Path) -> list[Event]:
    return [Event.from_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
