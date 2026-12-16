"""A tiny local server for the live grid: stdlib only, bound to 127.0.0.1.

One run at a time. Events stream over Server-Sent Events from an in-memory log, so a
page opened mid-run (or reloaded) catches up from the first event. `--replay` streams a
recorded events.jsonl with its original timing, for demos without a key or a network.

Starting a run executes the target repo's tests, so POSTs must come from this page:
the Host header must be loopback (DNS-rebinding defence) and Origin must match it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any

from leapfrog import workspace
from leapfrog.errors import LeapfrogError
from leapfrog.events import Event, read_jsonl
from leapfrog.pricing import Budget
from leapfrog.providers.fireworks import API_KEY_ENV
from leapfrog.spec import RepoSpec

HOST = "127.0.0.1"
LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost"})
MAX_BODY_BYTES = 4_096
HEARTBEAT_SECONDS = 15.0
STATIC = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}
TERMINAL_KINDS = frozenset({"done", "error"})

RunFactory = Callable[[RepoSpec, Callable[[Event], None]], None]


class EventLog:
    """Append-only events for the current run; readers block until something new arrives."""

    def __init__(self) -> None:
        self._events: list[Event] = []
        self._cond = threading.Condition()
        self.running = False

    def reset(self) -> None:
        with self._cond:
            self._events = []
            self.running = True
            self._cond.notify_all()

    def append(self, event: Event) -> None:
        with self._cond:
            self._events.append(event)
            if event.kind in TERMINAL_KINDS:
                self.running = False
            self._cond.notify_all()

    def wait_after(self, index: int, timeout: float) -> list[Event]:
        with self._cond:
            self._cond.wait_for(lambda: len(self._events) > index, timeout=timeout)
            return self._events[index:]


def validate_source(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Paste a https://github.com/<owner>/<repo> URL or a local folder path.")
    source = raw.strip()
    if workspace.is_github_url(source) or Path(source).expanduser().is_dir():
        return source
    raise ValueError(f"{source!r} is neither a GitHub repo URL nor a folder on this machine.")


def make_handler(log: EventLog, start_run: RunFactory | None, info: dict[str, Any]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "leapfrog"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in LOOPBACK_NAMES

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def do_GET(self) -> None:
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "Open this page on 127.0.0.1."})
                return
            path = self.path.split("?", 1)[0]
            if path in STATIC:
                name, content_type = STATIC[path]
                body = resources.files("leapfrog.web").joinpath("static", name).read_bytes()
                self._send(HTTPStatus.OK, body, f"{content_type}; charset=utf-8")
            elif path == "/api/state":
                self._json(HTTPStatus.OK, {**info, "running": log.running})
            elif path == "/api/events":
                self._stream()
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def do_POST(self) -> None:
            if not self._host_ok() or self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
                self._json(HTTPStatus.FORBIDDEN, {"error": "Runs can only be started from the Leapfrog page."})
                return
            if self.path != "/api/run" or start_run is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found (replay mode cannot start runs)."})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                self._json(HTTPStatus.BAD_REQUEST, {"error": 'Send a small JSON body: {"source": ...}.'})
                return
            try:
                body = json.loads(self.rfile.read(length))
                source = validate_source(body.get("source") if isinstance(body, dict) else None)
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if log.running:
                self._json(HTTPStatus.CONFLICT, {"error": "A run is already in progress."})
                return
            log.reset()
            spec = RepoSpec(name=workspace.repo_name(source), source=source)
            threading.Thread(target=start_run, args=(spec, log.append), daemon=True).start()
            self._json(HTTPStatus.ACCEPTED, {"ok": True})

        def _stream(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            index = 0
            try:
                while True:
                    events = log.wait_after(index, HEARTBEAT_SECONDS)
                    if not events:
                        self.wfile.write(b": heartbeat\n\n")
                    for event in events:
                        self.wfile.write(f"data: {event.to_json()}\n\n".encode())
                    index += len(events)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    return Handler


def replay_into(
    log: EventLog, events: list[Event], speed: float = 1.0, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Feed recorded events into the log with their original spacing."""
    log.reset()
    previous = 0.0
    for event in events:
        sleep(max(0.0, (event.at - previous) / speed))
        previous = event.at
        log.append(event)


def serve(args: argparse.Namespace, *, port: int, replay: Path | None) -> None:
    from leapfrog.cli import options_for, provider_config  # noqa: PLC0415 - the CLI imports this module lazily
    from leapfrog.runner import run_one  # noqa: PLC0415

    log = EventLog()
    info: dict[str, Any] = {
        "provider": args.provider,
        "model": args.model,
        "replay": str(replay) if replay else None,
        "key_present": bool(os.environ.get(API_KEY_ENV)),
        "max_usd": args.max_usd,
    }
    start_run: RunFactory | None = None
    if replay is not None:
        events = read_jsonl(replay)
        threading.Thread(target=replay_into, args=(log, events), daemon=True).start()
    else:

        def start_run(spec: RepoSpec, sink: Callable[[Event], None]) -> None:
            try:
                asyncio.run(
                    run_one(spec, options_for(args, spec.name), provider_config(args), Budget(args.max_usd), sink)
                )
            except LeapfrogError:
                return  # run_one already emitted the error event the page shows
            except Exception as exc:  # a bug must still end the run on the page, not hang it
                sink(Event(kind="error", at=0.0, data={"message": f"Leapfrog crashed: {exc!r}. See the terminal."}))
                raise

    server = ThreadingHTTPServer((HOST, port), make_handler(log, start_run, info))
    print(f"Leapfrog is live at http://{HOST}:{port} ({'replaying ' + str(replay) if replay else args.provider})")
    try:
        server.serve_forever()
    finally:
        server.server_close()
