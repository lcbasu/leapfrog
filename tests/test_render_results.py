"""scripts/render_results.py runs once, unattended, after the real run: it must work the first time."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "render_results.py"
spec = importlib.util.spec_from_file_location("render_results", SCRIPT)
assert spec
assert spec.loader
render_results = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render_results)


def card(repo, suite, codemod, leapfrog, **extra):
    return {
        "repo": repo,
        "suite": suite,
        "codemod_passed": codemod,
        "leapfrog_passed": leapfrog,
        "files_accepted": 2,
        "files_sent": 3,
        "swarm_seconds": 30.0,
        "usd": 0.5,
        "patch": "/x.patch" if leapfrog == suite else None,
        **extra,
    }


def test_rows_replace_the_placeholder_and_totals_add_up(tmp_path):
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps({"repos": [card("a", 10, 0, 10), card("b<", 30, 15, 20, stopped_by_budget=True)]}))
    doc = tmp_path / "doc.html"
    doc.write_text(f"<table>{render_results.BEGIN}\n<tr><td>real run pending</td></tr>\n{render_results.END}</table>")
    numbers = render_results.render(bench, doc)
    text = doc.read_text()
    assert "real run pending" not in text
    for expected in ("b&lt;", "stopped by cap", "withheld"):
        assert expected in text
    assert "<b>75.0%</b>" in text  # 30 of 40
    assert numbers == {"REAL_PCT": "75.0%", "CODEMOD_PCT": "37.5%", "MINUTES": "1.0", "USD": "$1.00"}
    render_results.render(bench, doc)  # idempotent: markers survive a second run
    assert text == doc.read_text()


def test_missing_markers_stop_the_script(tmp_path):
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps({"repos": [card("a", 0, 0, 0)]}))
    doc = tmp_path / "doc.html"
    doc.write_text("<p>no markers</p>")
    with pytest.raises(SystemExit, match="markers"):
        render_results.render(bench, doc)
    assert render_results.pct(1, 0) == "n/a"
