import io
from pathlib import Path

from leapfrog.events import Emitter, Event, JsonlRecorder, Tile, read_jsonl
from leapfrog.tui import TerminalView


def test_emitter_stamps_run_time_and_fans_out():
    times = iter([10.0, 12.5])
    seen_a, seen_b = [], []
    emitter = Emitter(seen_a.append, seen_b.append, clock=lambda: next(times))
    emitter.emit("tile", path="a.py", state=Tile.WORKING)
    assert seen_a == seen_b == [Event(kind="tile", at=2.5, data={"path": "a.py", "state": Tile.WORKING})]


def test_jsonl_round_trip(tmp_path: Path):
    path = tmp_path / "out" / "events.jsonl"
    recorder = JsonlRecorder(path)
    event = Event(kind="score", at=1.25, data={"label": "codemod", "passed": 3, "total": 10})
    recorder(event)
    recorder.close()
    assert read_jsonl(path) == [event]
    assert Event.from_json(event.to_json()) == event


def test_terminal_view_prints_verdicts_and_scores():
    out = io.StringIO()
    view = TerminalView(out)
    for event in (
        Event("phase", 0.0, {"name": "swarm", "detail": "Upgrading"}),
        Event("plan", 0.1, {"round": 1, "files": ["a.py", "b.py"]}),
        Event("tile", 0.2, {"path": "a.py", "state": "working"}),
        Event("tile", 0.3, {"path": "a.py", "state": "accepted", "reason": "+2 tests"}),
        Event("tile", 0.4, {"path": "b.py", "state": "rejected", "attempt": 1, "reason": "no change"}),
        Event("score", 0.5, {"label": "round 1", "passed": 2, "total": 4}),
        Event("usage", 0.6, {"calls": 2, "usd": 0.01}),
        Event("error", 0.7, {"message": "boom"}),
        Event("unknown", 0.8, {}),
    ):
        view(event)
    view.close()
    text = out.getvalue()
    assert "== Upgrading" in text
    assert "round 1: 2 file(s) to the swarm" in text
    assert "ok   a.py: +2 tests" in text
    assert "fail b.py (retry 1): no change" in text
    assert "round 1: 2/4 tests pass (50.0%)" in text
    assert "error: boom" in text
    assert "working" not in text  # in-progress states only update the live status line


class Tty(io.StringIO):
    def isatty(self):
        return True


def test_live_terminal_redraws_a_status_line():
    out = Tty()
    view = TerminalView(out)
    view(Event("tile", 0.2, {"path": "a.py", "state": "working"}))
    view(Event("usage", 0.3, {"calls": 1, "usd": 0.5}))
    view.close()
    assert "1 working · 1 calls · $0.5000" in out.getvalue()


def test_terminal_view_names_each_router_pick_once():
    import io

    from leapfrog.events import Event
    from leapfrog.tui import TerminalView

    out = io.StringIO()
    view = TerminalView(out)
    for path in ("a.py", "b.py"):
        view(Event(kind="route", at=1.0, data={"path": path, "requested": "auto", "model": "m-ultrafast"}))
    assert out.getvalue().count("auto routed to m-ultrafast") == 1
