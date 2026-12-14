import json, sys, subprocess
import numpy as np
def load(p): return np.frombuffer(subprocess.run(['ffmpeg','-loglevel','error','-i',p,'-f','f32le','-ac','1','-ar','16000','-'],capture_output=True).stdout, np.float32)
from faster_whisper import WhisperModel
m = WhisperModel("base.en", device="cpu", compute_type="int8")
s = json.load(open("script.json")); words = {}
for sc in s["scenes"]:
    segs, _ = m.transcribe(load(f"vo/{sc['id']}.wav"), word_timestamps=True, language="en")
    ws = [w for seg in segs for w in seg.words]
    words[sc["id"]] = [[w.word.strip(), round(w.start, 2), round(w.end, 2)] for w in ws]
    print(sc["id"], "|", " ".join(w[0] for w in words[sc["id"]]))
json.dump(words, open("vo/words.json", "w"))
open("vo/words.js", "w").write("window.WORDS=" + json.dumps(words) + ";\n")
