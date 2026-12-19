"""The terminal view: a clock, a live count of tiles by state, and each file's verdict."""

from __future__ import annotations

import sys
from collections import Counter
from typing import TextIO

from leapfrog.events import Event, Tile

FINAL_STATES = frozenset({Tile.ACCEPTED, Tile.REJECTED, Tile.SKIPPED})
MARKS = {Tile.ACCEPTED: "ok  ", Tile.REJECTED: "fail", Tile.SKIPPED: "skip"}


class TerminalView:
    def __init__(self, stream: TextIO | None = None) -> None:
        self._out = stream or sys.stdout
        self._live = self._out.isatty()
        self._tiles: dict[str, str] = {}
        self._usd = 0.0
        self._calls = 0
        self._routed: set[str] = set()

    def __call__(self, event: Event) -> None:
        handler = getattr(self, f"_on_{event.kind}", None)
        if handler is not None:
            handler(event)

    def _line(self, at: float, text: str) -> None:
        if self._live:
            self._out.write("\r\x1b[2K")
        self._out.write(f"[{at:7.1f}s] {text}\n")
        self._status(at)

    def _status(self, at: float) -> None:
        if not self._live:
            return
        counts = Counter(self._tiles.values())
        parts = [f"{counts[state]} {state}" for state in Tile if counts[state]]
        self._out.write(
            f"\r\x1b[2K[{at:7.1f}s] {' · '.join(parts) or 'waiting'} · {self._calls} calls · ${self._usd:.4f}"
        )
        self._out.flush()

    def _on_phase(self, event: Event) -> None:
        self._line(event.at, f"== {event.data.get('detail', event.data.get('name'))}")

    def _on_plan(self, event: Event) -> None:
        files = event.data.get("files") or []
        self._line(event.at, f"round {event.data.get('round')}: {len(files)} file(s) to the swarm")

    def _on_tile(self, event: Event) -> None:
        path, state = str(event.data["path"]), Tile(event.data["state"])
        self._tiles[path] = state
        if state in FINAL_STATES:
            reason = event.data.get("reason") or ""
            attempt = int(event.data.get("attempt") or 0)
            retry = f" (retry {attempt})" if attempt else ""
            self._line(event.at, f"{MARKS[state]} {path}{retry}{': ' + reason if reason else ''}")
        else:
            self._status(event.at)

    def _on_route(self, event: Event) -> None:
        model = str(event.data.get("model"))
        if model not in self._routed:  # once per model, not once per call
            self._routed.add(model)
            self._line(event.at, f"{event.data.get('requested')} routed to {model}")

    def _on_score(self, event: Event) -> None:
        passed, total = int(event.data["passed"]), int(event.data["total"])
        share = passed / total * 100 if total else 0.0
        self._line(event.at, f"{event.data['label']}: {passed}/{total} tests pass ({share:.1f}%)")

    def _on_usage(self, event: Event) -> None:
        self._calls = int(event.data.get("calls", 0))
        self._usd = float(event.data.get("usd", 0.0))
        self._status(event.at)

    def _on_error(self, event: Event) -> None:
        self._line(event.at, f"error: {event.data.get('message')}")

    def close(self) -> None:
        if self._live:
            self._out.write("\n")
            self._out.flush()
