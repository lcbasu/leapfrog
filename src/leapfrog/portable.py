"""Make written results safe to commit: no absolute paths, no home directory.

Scorecards and event logs name files Leapfrog wrote (the patch, the output folder). On disk they
are written relative to the folder of the file that names them, so a results folder can be moved
or committed whole, and the user's home directory (`/Users/<name>`) never appears in it.

`python -m leapfrog.portable DIR [ROOT]` rewrites every text file under DIR the same way (paths
under ROOT, default the current folder, become relative); scripts/real-run.sh runs it on results/.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

HOME_MARK = "~"
TEXT_SUFFIXES = frozenset({".json", ".jsonl", ".log", ".txt", ".patch", ".md", ".html", ".csv"})


def _home() -> str:
    return str(Path.home())


def portable_text(text: str, base: Path) -> str:
    """Paths under `base` become relative to it; any other home path becomes `~/...`."""
    root = str(base.resolve())
    if text == root:
        return "."
    for prefix in {root, str(base)}:
        text = text.replace(prefix + "/", "")
    return text.replace(_home(), HOME_MARK)


def portable(value: Any, base: Path) -> Any:
    """`portable_text` applied to every string inside dicts, lists and tuples."""
    if isinstance(value, str):
        return portable_text(value, base)
    if isinstance(value, dict):
        return {key: portable(item, base) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [portable(item, base) for item in value]
    return value


def scrub_dir(folder: Path, root: Path) -> list[Path]:
    """Rewrite the text files under `folder` in place; return the ones that changed."""
    changed = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        clean = portable_text(text, root)
        if clean != text:
            path.write_text(clean, encoding="utf-8")
            changed.append(path)
    return changed


def main(argv: Sequence[str]) -> int:
    folder = Path(argv[0])
    root = Path(argv[1]) if len(argv) > 1 else Path.cwd()
    changed = scrub_dir(folder, root)
    print(f"portable: {len(changed)} file(s) under {portable_text(str(folder.resolve()), root)} made relative")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    sys.exit(main(sys.argv[1:]))
