import asyncio
import sys
import time
from pathlib import Path

from leapfrog import procs


def test_runs_and_captures_output(tmp_path: Path):
    result = asyncio.run(procs.run([sys.executable, "-c", "print('hi')"], cwd=tmp_path, timeout_seconds=30))
    assert (result.code, result.output.strip(), result.timed_out) == (0, "hi", False)


def test_timeouts_kill_the_process_tree(tmp_path: Path):
    start = time.monotonic()
    script = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    result = asyncio.run(procs.run([sys.executable, "-c", script], cwd=tmp_path, timeout_seconds=0.5))
    assert result.timed_out
    assert result.code == procs.TIMEOUT_EXIT_CODE
    assert time.monotonic() - start < 10


def test_scrubbed_env_drops_secrets(monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = procs.scrubbed_env({"HOME": "/tmp/h"})
    assert "FIREWORKS_API_KEY" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["PATH"] == "/usr/bin"
    assert env["HOME"] == "/tmp/h"
    assert env["PYTHONHASHSEED"] == "0"


def test_child_never_sees_host_secrets(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "secret")
    code = "import os; print(os.environ.get('FIREWORKS_API_KEY', 'absent'))"
    result = asyncio.run(procs.run([sys.executable, "-c", code], cwd=tmp_path, timeout_seconds=30))
    assert result.output.strip() == "absent"
