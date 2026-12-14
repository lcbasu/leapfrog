"""Voice-over with ElevenLabs (Rachelle, eleven_v3), the house voice (Sundial, Kavach, Peek films). PAID API: run only via `./build.sh voice`.
Reads ELEVENLABS_API_KEY from the environment or from ~/Developer/sundial-film/.env (never copied here).
Writes vo/<id>.wav (48 kHz mono, silence trimmed) and vo/durations.{json,js}. Cached per line: delete vo11/lines/<id>.mp3 to redo one."""
import json, os, re, subprocess, urllib.request

def key():
    if os.environ.get("ELEVENLABS_API_KEY"): return os.environ["ELEVENLABS_API_KEY"]
    env = os.path.expanduser("~/Developer/sundial-film/.env")
    return dict(l.strip().split("=", 1) for l in open(env) if "=" in l)["ELEVENLABS_API_KEY"]

VOICE = "G3Il95iGz0lclzMySk7L"  # Rachelle - TV & Radio Commercials
KEY = key()
s = json.load(open("script.json"))
os.makedirs("vo11/lines", exist_ok=True); os.makedirs("vo", exist_ok=True)
out = []
for sc in s["scenes"]:
    text = f"[{sc['tag']}] " + sc["line"]
    mp3 = f"vo11/lines/{sc['id']}.mp3"
    if not os.path.exists(mp3):
        body = json.dumps({"text": text, "model_id": "eleven_v3", "voice_settings": {"stability": 0.5, "similarity_boost": 0.8}}).encode()
        req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{VOICE}?output_format=mp3_44100_192", data=body,
                                     headers={"xi-api-key": KEY, "Content-Type": "application/json"})
        open(mp3, "wb").write(urllib.request.urlopen(req, timeout=180).read())
    wav = f"vo/{sc['id']}.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", mp3, "-af",
                    "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse,"
                    "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.12,areverse",
                    "-ar", "48000", "-ac", "1", wav], check=True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav], capture_output=True, text=True).stdout)
    out.append({"id": sc["id"], "seconds": round(dur, 2)}); print(sc["id"], out[-1]["seconds"], flush=True)
json.dump(out, open("vo/durations.json", "w"), indent=1)
open("vo/durations.js", "w").write("window.DUR=" + json.dumps({x["id"]: x["seconds"] for x in out}) + ";\n")
print("total", round(sum(x["seconds"] for x in out), 2), "chars", sum(len(x["line"]) for x in s["scenes"]))
