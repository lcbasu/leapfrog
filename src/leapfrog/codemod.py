"""The baseline: the official bump-pydantic codemod, run exactly as its README says."""

from __future__ import annotations

import sys
from pathlib import Path

from leapfrog import procs
from leapfrog.errors import CodemodError

CODEMOD_TIMEOUT_SECONDS = 900.0


async def run_bump_pydantic(root: Path, paths: tuple[str, ...], scratch: Path) -> None:
    """Apply bump-pydantic in place to each path under `root` (Leapfrog's own install, not the repo's)."""
    scratch.mkdir(parents=True, exist_ok=True)
    for index, relative in enumerate(paths):
        target = (root / relative).resolve()
        if not target.is_relative_to(root.resolve()) or not target.exists():
            raise CodemodError(f"codemod path {relative!r} is not inside the repo. Fix `codemod_paths`.")
        result = await procs.run(
            # Options must precede the path, and the path must be relative to the working
            # directory: bump-pydantic's CLI rejects anything else.
            [
                sys.executable,
                "-m",
                "bump_pydantic",
                "--log-file",
                str(scratch / f"bump-pydantic-{index}.log"),
                target.name,
            ],
            cwd=target.parent,
            timeout_seconds=CODEMOD_TIMEOUT_SECONDS,
            env=procs.scrubbed_env({"HOME": str(scratch)}),
        )
        if result.code != 0:
            raise CodemodError(f"bump-pydantic failed on {relative}: {result.output.strip()[-800:]}")
