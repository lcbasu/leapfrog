"""Final mix: the ElevenLabs voice (when vo/<id>.wav exists), the score (ducked under the voice) and the effects,
onto the rendered picture. With no voice files (the draft) it mixes score and effects only. Adapted from the Peek film.
    python3 mix.py out/video-1080p.mp4 out/leapfrog-draft-1080p.mp4
"""
import json, os, subprocess, sys

video, dest = sys.argv[1], sys.argv[2]
tl = json.load(open("out/timeline.json")); dg = json.load(open("out/diegetic.json"))
order = [sid for sid in tl["order"] if os.path.exists(f"vo/{sid}.wav")]
ins = ["-i", video, "-i", "vo/score.wav", "-i", "vo/sfx.wav"]
for sid in order: ins += ["-i", f"vo/{sid}.wav"]
for d in dg: ins += ["-i", d["file"]]
f = []
n0 = 3
for k, sid in enumerate(order):
    f.append(f"[{n0 + k}:a]aresample=48000,adelay={round(tl['T'][sid]['voice'] * 1000)}:all=1[l{k}]")
if order:
    f.append("".join(f"[l{k}]" for k in range(len(order))) + f"amix=inputs={len(order)}:normalize=0,apad[vraw]")
else:  # silent draft: no narration yet
    f.append(f"anullsrc=r=48000:cl=mono,atrim=0:{tl['total'] + 1}[vraw]")
# narrator: clean low end, warmth and presence, tame sibilance, even level, a touch of room
f.append("[vraw]highpass=f=75,equalizer=f=200:t=q:w=1:g=1.5,equalizer=f=3200:t=q:w=1.2:g=2.5,equalizer=f=7500:t=q:w=2:g=-2,"
         "deesser=i=0.4,acompressor=threshold=-22dB:ratio=3:attack=6:release=90:makeup=2,aecho=0.9:0.6:28|47:0.10|0.06,aformat=channel_layouts=stereo[v]")
# the app's own audio, as heard from a phone speaker in the room
d0 = n0 + len(order)
for k, d in enumerate(dg):
    trim = f"atrim=0:{d['dur']},afade=t=out:st={d['dur'] - 0.25}:d=0.25," if d.get("dur") else ""
    f.append(f"[{d0 + k}:a]aresample=48000,{trim}highpass=f=180,lowpass=f=6500,volume={d.get('gain', 1.0)},adelay={round(d['t'] * 1000)}:all=1[d{k}]")
if dg:
    f.append("".join(f"[d{k}]" for k in range(len(dg))) + f"amix=inputs={len(dg)}:normalize=0,acompressor=threshold=-20dB:ratio=2.5:attack=5:release=120:makeup=1.6,"
             "aecho=0.85:0.5:18|33:0.12|0.08,apad,aformat=channel_layouts=stereo[dg]")
    f.append("[v][dg]amix=inputs=2:normalize=0,asplit=3[speech][k1][k2]")
else:
    f.append("[v]asplit=3[speech][k1][k2]")
f.append("[1:a]volume=-17dB,equalizer=f=2500:t=q:w=1.5:g=-4[sc];[sc][k1]sidechaincompress=threshold=0.015:ratio=8:attack=15:release=450:makeup=1[scd]")
f.append("[2:a]volume=-9dB[fx];[fx][k2]sidechaincompress=threshold=0.05:ratio=2:attack=10:release=200:makeup=1[fxd]")
f.append("[speech][scd][fxd]amix=inputs=3:normalize=0,loudnorm=I=-14:TP=-1.0:LRA=9,aresample=48000[a]")
cmd = ["ffmpeg", "-y", "-loglevel", "error", *ins, "-filter_complex", ";".join(f), "-map", "0:v", "-map", "[a]",
       "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags", "+faststart", dest]
subprocess.run(cmd, check=True)
print("mixed", dest)
