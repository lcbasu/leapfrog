import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from leapfrog.events import Event
from leapfrog.web import server
from leapfrog.web.server import EventLog, make_handler, replay_into, validate_source


@pytest.fixture
def live(tmp_path):
    log = EventLog()
    started = []

    def start_run(spec, sink):
        started.append(spec)
        sink(Event("phase", 0.0, {"name": "setup"}))
        sink(Event("done", 1.0, {"scorecard": {"green": True}}))

    info = {"provider": "fake", "model": "auto"}
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(log, start_run, info))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1], log, started
    httpd.shutdown()
    httpd.server_close()


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, data


def post_run(port, body, origin=True):
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = f"http://127.0.0.1:{port}"
    return request(port, "POST", "/api/run", body, headers)


def test_serves_the_page_and_assets(live):
    port, _, _ = live
    for path, needle in (("/", b"<title>Leapfrog</title>"), ("/app.js", b"EventSource"), ("/app.css", b"--paper")):
        status, body = request(port, "GET", path)
        assert status == 200
        assert needle in body
    assert request(port, "GET", "/nope")[0] == 404


def test_state_reports_provider_and_idle(live):
    port, _, _ = live
    status, body = request(port, "GET", "/api/state")
    assert status == 200
    assert json.loads(body) == {"provider": "fake", "model": "auto", "running": False}


def test_starts_a_run_and_streams_its_events(live, tmp_path: Path):
    port, log, started = live
    status, body = post_run(port, {"source": str(tmp_path)})
    assert (status, json.loads(body)) == (202, {"ok": True})
    log.wait_after(1, timeout=5)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/api/events")
    response = conn.getresponse()
    assert response.getheader("Content-Type") == "text/event-stream"
    lines = [response.fp.readline() for _ in range(4)]
    conn.close()
    events = [Event.from_json(line[len(b"data: ") :].decode()) for line in lines if line.startswith(b"data: ")]
    assert [e.kind for e in events] == ["phase", "done"]
    assert started[0].source == str(tmp_path)
    assert started[0].name == tmp_path.name


def test_rejects_cross_origin_and_rebinding(live, tmp_path: Path):
    port, _, started = live
    assert post_run(port, {"source": str(tmp_path)}, origin=False)[0] == 403
    evil = {"Origin": "http://evil.example", "Content-Type": "application/json"}
    assert request(port, "POST", "/api/run", {"source": str(tmp_path)}, evil)[0] == 403
    assert request(port, "GET", "/api/state", headers={"Host": "attacker.example"})[0] == 403
    assert started == []


@pytest.mark.parametrize("body", [{"source": ""}, {"source": "/definitely/not/here"}, {"nope": 1}, [1]])
def test_rejects_bad_sources(live, body):
    port, _, started = live
    status, data = post_run(port, body)
    assert status == 400
    assert json.loads(data)["error"]
    assert started == []


def test_rejects_empty_or_huge_bodies(live):
    port, _, _ = live
    headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
    assert request(port, "POST", "/api/run", None, headers)[0] == 400
    assert request(port, "POST", "/api/run", {"source": "x" * 5_000}, headers)[0] == 400
    assert request(port, "POST", "/api/other", {"source": "x"}, headers)[0] == 404


def test_one_run_at_a_time(live, tmp_path: Path):
    port, log, _ = live
    log.reset()  # pretend a run is in flight
    assert post_run(port, {"source": str(tmp_path)})[0] == 409


def test_replay_mode_cannot_start_runs(tmp_path: Path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(EventLog(), None, {}))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert post_run(httpd.server_address[1], {"source": str(tmp_path)})[0] == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_validate_source_accepts_github_and_folders(tmp_path: Path):
    assert validate_source(" https://github.com/o/r ") == "https://github.com/o/r"
    assert validate_source(str(tmp_path)) == str(tmp_path)
    with pytest.raises(ValueError, match="neither"):
        validate_source("https://gitlab.com/o/r")
    with pytest.raises(ValueError, match="Paste"):
        validate_source(None)


def test_event_log_tracks_running_and_waits():
    log = EventLog()
    log.reset()
    assert log.running
    assert log.wait_after(0, timeout=0.01) == []
    log.append(Event("error", 0.5, {"message": "x"}))
    assert not log.running
    assert [e.kind for e in log.wait_after(0, timeout=0.01)] == ["error"]


def test_replay_keeps_the_original_spacing():
    log, sleeps = EventLog(), []
    events = [Event("phase", 0.0), Event("tile", 1.5), Event("done", 2.0)]
    replay_into(log, events, speed=2.0, sleep=sleeps.append)
    assert sleeps == [0.0, 0.75, 0.25]
    assert log.wait_after(0, timeout=0.01) == events


def test_heartbeat_constant_is_sane():
    assert 1 <= server.HEARTBEAT_SECONDS <= 60
