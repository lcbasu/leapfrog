"""Write a bench.json scorecard into the real-run results table of docs/submission.html.

    python3 scripts/render_results.py results/<run>/bench.json [docs/submission.html]

Replaces everything between <!-- REAL-RESULTS:BEGIN --> and <!-- REAL-RESULTS:END -->, and prints the
numbers the film's placeholders need. Stdlib only, so it runs without the project's environment.
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

BEGIN, END = "<!-- REAL-RESULTS:BEGIN -->", "<!-- REAL-RESULTS:END -->"


def pct(part: int, whole: int) -> str:
    return f"{part / whole * 100:.1f}%" if whole else "n/a"


def rows(bench: dict, source: str) -> str:
    repos = bench["repos"]
    out = []
    for r in repos:
        patch = "written" if r["patch"] else "withheld"
        note = " · stopped by cap" if r.get("stopped_by_budget") else ""
        out.append(
            f'    <tr><td>{html.escape(r["repo"])}</td><td>{r["suite"]}</td>'
            f"<td>{pct(r['codemod_passed'], r['suite'])}</td><td>{pct(r['leapfrog_passed'], r['suite'])}</td>"
            f"<td>{r['files_accepted']}/{r['files_sent']}</td><td>{r['swarm_seconds']:.1f}</td>"
            f'<td>${r["usd"]:.4f}</td><td>{patch}{note}</td>'
            f'<td><span class="pill p-good">real · Fireworks</span></td></tr>'
        )
    suite = sum(r["suite"] for r in repos)
    out.append(
        f"    <tr><td><b>All {len(repos)}</b></td><td>{suite}</td>"
        f"<td>{pct(sum(r['codemod_passed'] for r in repos), suite)}</td>"
        f"<td><b>{pct(sum(r['leapfrog_passed'] for r in repos), suite)}</b></td>"
        f"<td>{sum(r['files_accepted'] for r in repos)}/{sum(r['files_sent'] for r in repos)}</td>"
        f"<td>{sum(r['swarm_seconds'] for r in repos):.1f}</td><td>${sum(r['usd'] for r in repos):.4f}</td>"
        f'<td colspan="2"><span class="src">{html.escape(source)}</span></td></tr>'
    )
    return "\n".join(out)


def render(bench_path: Path, doc_path: Path) -> dict[str, str]:
    bench = json.loads(bench_path.read_text(encoding="utf-8"))
    doc = doc_path.read_text(encoding="utf-8")
    start, stop = doc.find(BEGIN), doc.find(END)
    if start < 0 or stop < start:
        raise SystemExit(f"{doc_path}: results markers not found")
    doc = doc[: start + len(BEGIN)] + "\n" + rows(bench, f"Source: {bench_path}") + "\n    " + doc[stop:]
    doc_path.write_text(doc, encoding="utf-8")
    repos = bench["repos"]
    suite = sum(r["suite"] for r in repos)
    return {
        "REAL_PCT": pct(sum(r["leapfrog_passed"] for r in repos), suite),
        "CODEMOD_PCT": pct(sum(r["codemod_passed"] for r in repos), suite),
        "MINUTES": f"{sum(r['swarm_seconds'] for r in repos) / 60:.1f}",
        "USD": f"${sum(r['usd'] for r in repos):.2f}",
    }


if __name__ == "__main__":
    doc = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("docs/submission.html")
    for key, value in render(Path(sys.argv[1]), doc).items():
        print(f"{key}={value}")
