"""Run a subprocess with a hard timeout and a scrubbed environment."""

from __future__ import annotations

import asyncio
import os
import signal
from dataclasses import dataclass
from pathlib import Path

# Only these host variables reach a repo's code. Everything else (API keys, tokens, cloud
# credentials, VIRTUAL_ENV, PYTHONPATH) stays on the host side.
PASSTHROUGH_ENV = ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "UV_CACHE_DIR")
TIMEOUT_EXIT_CODE = -1


@dataclass(frozen=True, slots=True)
class ProcResult:
    code: int
    output: str
    timed_out: bool = False


def scrubbed_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {key: os.environ[key] for key in PASSTHROUGH_ENV if key in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONHASHSEED"] = "0"
    env["NO_COLOR"] = "1"
    if extra:
        env.update(extra)
    return env


async def run(args: list[str], *, cwd: Path, timeout_seconds: float, env: dict[str, str] | None = None) -> ProcResult:
    """Run `args` in its own process group so a timeout kills the whole tree (pytest workers too)."""
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env if env is not None else scrubbed_env(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        _kill_group(process.pid)
        stdout, _ = await process.communicate()
        return ProcResult(TIMEOUT_EXIT_CODE, stdout.decode(errors="replace"), timed_out=True)
    return ProcResult(process.returncode if process.returncode is not None else 0, stdout.decode(errors="replace"))


def _kill_group(pid: int) -> None:
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except ProcessLookupError:
        return
