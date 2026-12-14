"""Turns the recorded fake run into data the film reads: assets/data.js.
Inputs (all committed, recorded 14 Dec 2026 with `uv run leapfrog run tests/fixtures/tinyshop`, fake provider):
  capture/fake-run.txt   the terminal output, each line stamped with its real time
  capture/tinyshop.patch the patch that run wrote
  capture/web/wNN.png    the web view replaying capture/events.jsonl (node capture/capture-web.mjs; gitignored)
    python3 prep.py
"""
import json
import os
import re

lines = []
for raw in open("capture/fake-run.txt").read().splitlines():
    m = re.match(r"\[\s*([\d.]+)s\] (.*)", raw)
    lines.append({"t": float(m.group(1)) if m else None, "s": m.group(2) if m else raw})
patch = [l for l in open("capture/tinyshop.patch").read().splitlines() if l.startswith(("+", "-")) and not l.startswith(("+++", "---"))]
shots = sorted(f[:-4] for f in os.listdir("capture/web") if f.endswith(".png")) if os.path.isdir("capture/web") else []
# capture-web.mjs takes a shot every ~0.535 s from 0.15 s after the page opens
web = [{"k": k, "t": round(0.15 + 0.535 * i, 2)} for i, k in enumerate(shots)]
score = json.load(open("capture/scorecard.json"))["repos"][0]
data = {"lines": lines, "patch": patch[:14], "web": web, "card": score}
open("assets/data.js", "w").write("window.DATA=" + json.dumps(data) + ";\n")
print("lines", len(lines), "patch", len(patch), "web", len(web))
