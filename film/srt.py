"""Captions (from estimated timings until the real voice exists): out/leapfrog.srt from the script's own words (not Whisper's spelling), timed by the measured voice.
Each line is split into sentences (and long sentences at commas); each piece gets its share of the line's
spoken span by length. Needs out/timeline.json (build.sh writes it) and vo/words.json.
    python3 srt.py
"""
import json, re

s = json.load(open("script.json")); W = json.load(open("vo/words.json")); tl = json.load(open("out/timeline.json"))
def ts(x):
    ms = round(x * 1000); return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
cues = []
for sc in s["scenes"]:
    v = tl["T"][sc["id"]]["voice"]; ws = W[sc["id"]]; a, b = v + ws[0][1], v + ws[-1][2]
    parts = []
    for sent in re.findall(r"[^.!?]+[.!?]?", sc["line"]):
        sent = sent.strip()
        if not sent: continue
        if len(sent) > 70:
            bits, cur = [], ""
            for c in re.split(r"(?<=[,:])\s+", sent):
                if cur and len(cur) + len(c) > 60: bits.append(cur); cur = c
                else: cur = (cur + " " + c).strip()
            bits.append(cur); parts += bits
        else: parts.append(sent)
    total = sum(len(p) for p in parts); t = a
    for p in parts:
        d = (b - a) * len(p) / total; cues.append((t, t + d, p)); t += d
with open("out/leapfrog.srt", "w") as f:
    for i, (a, b, p) in enumerate(cues, 1): f.write(f"{i}\n{ts(a)} --> {ts(b)}\n{p}\n\n")
print("captions", len(cues))
