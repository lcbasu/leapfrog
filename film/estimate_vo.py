"""Estimated voice timings for the silent draft, so the film can be timed before any voice exists.
Writes vo/durations.{json,js} and vo/words.{json,js} in the shape tts11.py and whisper_check.py write:
2.55 words per second, word times spread by length. The real voice replaces these files; no API is called.
    python3 estimate_vo.py
"""
import json
import os

WPS = 2.55
s = json.load(open("script.json"))
os.makedirs("vo", exist_ok=True)
dur, words = {}, {}
for sc in s["scenes"]:
    ws = sc["line"].split()
    d = round(len(ws) / WPS + 0.3, 2)
    total = sum(len(w) + 2 for w in ws)
    t, out = 0.0, []
    for w in ws:
        span = d * (len(w) + 2) / total
        out.append([w, round(t, 2), round(t + span * 0.9, 2)])
        t += span
    dur[sc["id"]], words[sc["id"]] = d, out
json.dump([{"id": k, "seconds": v, "estimated": True} for k, v in dur.items()], open("vo/durations.json", "w"), indent=1)
open("vo/durations.js", "w").write("window.DUR=" + json.dumps(dur) + ";\n")
json.dump(words, open("vo/words.json", "w"))
open("vo/words.js", "w").write("window.WORDS=" + json.dumps(words) + ";\n")
print("estimated voice", round(sum(dur.values()), 1), "s")
