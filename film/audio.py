"""Score and sound effects for the Leapfrog film, synthesised locally from scratch (no samples, no API).
Copied from the Peek film's audio.py (itself from the Kavach and Sundial films; same instruments).

Score: bright and hopeful, 84 bpm. A low drone under the hook and the codemod; from the Leapfrog reveal a warm
C - G - Am - F with harp, strings and a gentle glockenspiel line; a lift into the result; it resolves
in C major on the close card.
Effects: one sound per cue in out/events.json. Writes vo/score.wav and vo/sfx.wav (48 kHz stereo).
Instruments are the Sundial ZATCA film's synthesis, unchanged.
"""
import json
import wave

import numpy as np

SR = 48000
tl = json.load(open("out/timeline.json"))
EV = json.load(open("out/events.json"))
T = {k: v["start"] for k, v in tl["T"].items()}
TOTAL = tl["total"] + 0.3
N = int(TOTAL * SR)
rng = np.random.default_rng(11)
def hz(m): return 440.0 * 2 ** ((m - 69) / 12)
def tt(d): return np.arange(int(d * SR)) / SR
def bus(): return [np.zeros(N), np.zeros(N)]
def add(b, sig, start, pan=0.0, gain=1.0):
    i = int(round(start * SR))
    if i < 0: sig = sig[-i:]; i = 0
    j = min(N, i + len(sig))
    if j <= i: return
    s = sig[: j - i] * gain
    b[0][i:j] += s * np.sqrt((1 - pan) / 2); b[1][i:j] += s * np.sqrt((1 + pan) / 2)

def fft_filter(x, lo=None, hi=None):
    n = 1 << int(np.ceil(np.log2(len(x)))); X = np.fft.rfft(x, n); f = np.fft.rfftfreq(n, 1 / SR); g = np.ones_like(f)
    if lo: g *= 1 / np.sqrt(1 + (lo / np.maximum(f, 1)) ** 4)
    if hi: g *= 1 / np.sqrt(1 + (f / hi) ** 4)
    return np.fft.irfft(X * g, n)[: len(x)]

def noise(d): return rng.standard_normal(len(tt(d)))
def hp(x, k=1):
    for _ in range(k): x = np.diff(x, prepend=0.0)
    return x

# ---------------- instruments ----------------
def pizz(m, d=0.55):
    t = tt(d); f = hz(m); s = np.zeros(len(t))
    for k in range(1, 11): s += np.sin(2 * np.pi * f * k * t) / k * np.exp(-t * (5 + k * 2.2))
    s += 0.25 * noise(d) * np.exp(-t * 400)
    return s * np.minimum(1, t / 0.003)

def harp(m, d=1.8):
    t = tt(d); f = hz(m); s = np.zeros(len(t))
    for k in range(1, 7): s += np.sin(2 * np.pi * f * k * t) / (k * k) * np.exp(-t * (1.6 + k * 1.1))
    return s * np.minimum(1, t / 0.002)

def glock(m, d=1.6):
    t = tt(d); f = hz(m)
    s = np.sin(2 * np.pi * f * t) * np.exp(-t * 2.2) + 0.35 * np.sin(2 * np.pi * f * 2.76 * t) * np.exp(-t * 7) + 0.15 * np.sin(2 * np.pi * f * 5.4 * t) * np.exp(-t * 14)
    return s * np.minimum(1, t / 0.0015)

def celesta(m, d=1.2):
    t = tt(d); f = hz(m)
    return (np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t) * np.exp(-t * 6)) * np.exp(-t * 3.0) * np.minimum(1, t / 0.002)

def marimba(m, d=0.7):
    t = tt(d); f = hz(m)
    return (np.sin(2 * np.pi * f * t) * np.exp(-t * 6) + 0.25 * np.sin(2 * np.pi * f * 3.93 * t) * np.exp(-t * 22)) * np.minimum(1, t / 0.002)

def flute(m, d):
    t = tt(d); f = hz(m)
    vib = 1 + 0.006 * np.sin(2 * np.pi * 5.2 * t) * np.minimum(1, t / 0.3)
    ph = 2 * np.pi * np.cumsum(f * vib) / SR
    s = np.sin(ph) + 0.12 * np.sin(2 * ph) + 0.04 * np.sin(3 * ph) + 0.015 * fft_filter(noise(d), 2000, 7000)
    return s * np.minimum(1, t / 0.06) * np.minimum(1, (d - t) / 0.08).clip(0)

def strings(m, d, att=0.35):
    t = tt(d); s = np.zeros(len(t))
    for det in (-0.09, 0.0, 0.08):
        f = hz(m) * 2 ** (det / 12); ph = 2 * np.pi * f * t + rng.uniform(0, 6.3)
        for k in range(1, 9): s += np.sin(k * ph) / k
    return s / 4 * np.minimum(1, t / att) * np.minimum(1, (d - t) / 0.5).clip(0)

def brass(m, d):
    t = tt(d); s = np.zeros(len(t)); f = hz(m)
    bright = np.minimum(1, t / 0.2)
    for k in range(1, 12): s += np.sin(2 * np.pi * f * k * t) / k * (bright ** (k / 3))
    return s / 3 * np.minimum(1, t / 0.08) * np.minimum(1, (d - t) / 0.6).clip(0)

def timpani(m, d=1.6):
    t = tt(d); f = hz(m) * (1 + 0.04 * np.exp(-t * 20))
    return (np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 2.5) + 0.4 * fft_filter(noise(d), 60, 600) * np.exp(-t * 18)) * np.minimum(1, t / 0.003)

def shaker(d=0.07):
    t = tt(d); return fft_filter(noise(d), 5000, 12000) * np.sin(np.pi * t / d) ** 2

def softkick():
    t = tt(0.3); f = 50 + 70 * np.exp(-t * 35)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 10)

def snap():
    t = tt(0.12); return fft_filter(noise(0.12), 1500, 6000) * np.exp(-t * 45) * 1.4

def swell(d):
    t = tt(d); return fft_filter(noise(d), 3000, 14000) * (t / d) ** 2.5

# ---------------- score ----------------
BEAT = 60 / 84; BAR = 4 * BEAT
DROP = T["brand"] + 0.1
CLOSE = T["close"]
S = {"pad": bus(), "harp": bus(), "mel": bus(), "low": bus(), "perc": bus()}
C = {  # name: (bass, pad voicing, arpeggio)
    "C": (36, [60, 64, 67, 72], [60, 64, 67, 72, 76, 72, 67, 64]),
    "G": (31, [59, 62, 67, 71], [55, 59, 62, 67, 71, 67, 62, 59]),
    "Am": (33, [57, 60, 64, 69], [57, 60, 64, 69, 72, 69, 64, 60]),
    "F": (29, [57, 60, 65, 69], [53, 57, 60, 65, 69, 65, 60, 57]),
    "Dm": (26, [57, 62, 65, 69], [50, 53, 57, 62, 65, 62, 57, 53]),
    "E": (28, [56, 59, 64, 68], [52, 56, 59, 64, 68, 64, 59, 56]),
}
PROG = ["C", "G", "Am", "F"]
MEL = [  # one 4-bar phrase over C G Am F: (bar, beat, midi, beats)
    (0, 0, 76, 1.5), (0, 1.5, 74, 0.5), (0, 2, 72, 2), (1, 0, 74, 1.5), (1, 1.5, 71, 0.5), (1, 2, 67, 2),
    (2, 0, 72, 1.5), (2, 1.5, 71, 0.5), (2, 2, 69, 1), (2, 3, 72, 1), (3, 0, 77, 1.5), (3, 1.5, 76, 0.5), (3, 2, 72, 2)]

# Intro: hook and codemod. A low A drone, a distant celesta figure on the hook, a heartbeat under the codemod.
add(S["low"], strings(33, DROP + 0.4, 1.5) + strings(45, DROP + 0.4, 1.5), 0, gain=0.16)
add(S["pad"], strings(57, T["codemod"] + 0.6, 1.2) + strings(64, T["codemod"] + 0.6, 1.2), 0, gain=0.05)
for k, (o, m) in enumerate([(0.6, 81), (1.3, 76), (2.0, 72), (3.4, 81), (4.1, 76), (4.8, 74)]): add(S["mel"], celesta(m, 1.6), o, pan=0.3 - 0.1 * k, gain=0.10)
hb = T["codemod"] + 0.2
while hb < DROP - 0.8:
    add(S["perc"], softkick(), hb, gain=0.5); add(S["perc"], softkick(), hb + 0.22, gain=0.32); hb += 0.92
add(S["pad"], strings(56, DROP - T["codemod"], 2.0) + strings(63, DROP - T["codemod"], 2.0), T["codemod"], gain=0.045)
add(S["perc"], swell(1.4), DROP - 1.4, gain=0.45)

# Main: from the reveal to the end.
end = CLOSE + 0.6
nb = int(np.ceil((end - DROP) / BAR))
for b in range(nb):
    s = DROP + b * BAR
    name = PROG[b % 4]
    tense = False
    if tense: name = ["Am", "E", "Am", "E"][b % 4]
    bass, pad, arp = C[name]
    for m in pad[:3]: add(S["pad"], strings(m, BAR + 0.6, 0.6), s, gain=0.06)
    add(S["low"], strings(bass + 12, BAR + 0.4, 0.3), s, gain=0.10)
    for q in range(8): add(S["harp"], harp(arp[q] + 12, 1.4), s + q * BEAT / 2, pan=-0.35 + 0.1 * q, gain=0.12 if b >= 1 else 0.07)
    if b >= 2 and not tense:
        for (mb, o, m, ln) in MEL:
            if mb != b % 4: continue
            add(S["mel"], glock(m, 1.6), s + o * BEAT, pan=0.2, gain=0.15)
            if (b // 4) % 2 == 1: add(S["mel"], flute(m - 12, ln * BEAT * 0.95), s + o * BEAT, pan=-0.15, gain=0.10)
    if b >= 1:
        add(S["perc"], softkick(), s, gain=0.42); add(S["perc"], softkick(), s + 2 * BEAT, gain=0.3)
        for q in range(8): add(S["perc"], shaker(), s + q * BEAT / 2, gain=0.16 if q % 2 else 0.08)
# into the result: a rising swell
add(S["perc"], swell(1.2), T["result"] - 1.0, gain=0.3)

# Finale on the close card
F0 = CLOSE + 0.15
tail = TOTAL - F0
for m in [48, 55, 60, 64, 67, 72]: add(S["pad"], strings(m, tail, 0.3), F0, gain=0.07)
add(S["low"], strings(36, tail, 0.2), F0, gain=0.14)
add(S["perc"], timpani(36, 2.5), F0, gain=0.5)
for k, m in enumerate([72, 76, 79, 84, 88, 91]): add(S["mel"], glock(m, 2.6), F0 + 0.05 + k * 0.09, pan=-0.5 + 0.2 * k, gain=0.16)
for k, m in enumerate([84, 88, 91, 96]): add(S["mel"], celesta(m, 2.2), F0 + 1.1 + k * 0.14, pan=0.3, gain=0.09)

S["pad"] = [fft_filter(x, 60, 3000) for x in S["pad"]]
S["low"] = [fft_filter(x, 30, 900) for x in S["low"]]
score = [sum(S[k][c] for k in S) for c in (0, 1)]
# no real app audio in this film, so tl["duck"] is empty and the envelope stays flat
env = np.ones(N); tt_ = np.arange(N) / SR
for a, b in tl["duck"]:
    env = np.minimum(env, 1 - 0.75 * np.clip(np.minimum((tt_ - (a - 0.6)) / 0.6, ((b + 0.2) - tt_) / 0.8), 0, 1))
score = [x * env for x in score]

# ---------------- sound effects ----------------
X = bus()
def whoosh(d=0.5, up=True):
    t = tt(d); n = noise(d)
    lo = fft_filter(n, 300, 1200); hi = fft_filter(n, 1500, 6000)
    e = np.sin(np.pi * np.clip(t / d, 0, 1)) ** 2
    mixp = np.clip(t / d, 0, 1) if up else 1 - np.clip(t / d, 0, 1)
    return (lo * (1 - mixp) + hi * mixp) * e
def bloop(f0, f1, d=0.09, dec=30):
    t = tt(d); f = f0 + (f1 - f0) * np.clip(t / (d * 0.6), 0, 1)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * dec) * np.minimum(1, t / 0.002)
def thump(f0=110, d=0.2):
    t = tt(d); f = f0 * (0.5 + 0.5 * np.exp(-t * 25))
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 18) + 0.2 * fft_filter(noise(d), 200, 2000) * np.exp(-t * 60)
def tick():
    t = tt(0.025); return fft_filter(noise(0.025), 2500, 9000) * np.exp(-t * 300) + 0.3 * np.sin(2 * np.pi * rng.uniform(2800, 3600) * t) * np.exp(-t * 400)
def mclick():
    return np.concatenate([tick() * 1.4, np.zeros(int(0.035 * SR)), tick() * 0.8])
def ring():  # a soft two-tone phone ring, about 0.75 s
    out = np.zeros(int(0.8 * SR))
    for j in range(6):
        t = tt(0.11); s = (np.sin(2 * np.pi * (1320 if j % 2 else 1760) * t) + 0.3 * np.sin(2 * np.pi * 2640 * t)) * np.sin(np.pi * t / 0.11)
        i = int(j * 0.125 * SR); out[i:i + len(s)] += s
    return out
def vib(d=0.36):  # phone vibration
    t = tt(d); return np.tanh(3 * np.sin(2 * np.pi * 165 * t)) * (0.6 + 0.4 * np.sin(2 * np.pi * 24 * t)) * np.sin(np.pi * t / d) ** 0.5

for e in EV:
    t0, ty, v = e["t"], e["type"], e.get("v", 1.0)
    pan = rng.uniform(-0.3, 0.3)
    if ty == "whoosh": add(X, whoosh(0.55), t0 - 0.2, pan=pan, gain=0.22 * v)
    elif ty == "ring": add(X, fft_filter(ring(), 500, 5000), t0, pan=0.35, gain=0.09)
    elif ty == "strike": add(X, fft_filter(noise(0.35), 800, 5000) * np.sin(np.pi * tt(0.35) / 0.35) ** 2, t0, pan=0.3, gain=0.16); add(X, thump(90, 0.3), t0 + 0.25, gain=0.45)
    elif ty == "pop": add(X, bloop(380 + 60 * e.get("k", 0), 900 + 80 * e.get("k", 0)), t0, pan=pan, gain=0.30 * v)
    elif ty == "thud": add(X, thump(62, 0.5), t0, gain=0.55); add(X, strings(33, 1.6, 0.02), t0, gain=0.05)
    elif ty == "chime":
        for j, m in enumerate([79, 84, 88]): add(X, glock(m, 1.6), t0 + j * 0.08, pan=-0.2 + 0.2 * j, gain=0.17 * v)
    elif ty == "tick": add(X, tick(), t0, pan=pan * 0.5, gain=0.16 * rng.uniform(0.7, 1.0))
    elif ty == "click": add(X, mclick(), t0, gain=0.32)
    elif ty == "flip": add(X, whoosh(0.22, up=False), t0 - 0.05, gain=0.25); add(X, bloop(500, 760, 0.06), t0 + 0.14, gain=0.18)
    elif ty == "send": add(X, whoosh(0.35), t0 - 0.1, pan=0.5, gain=0.25); add(X, bloop(700, 1300, 0.08, 25), t0 + 0.12, pan=0.5, gain=0.2)
    elif ty == "amber": add(X, marimba(72, 0.6), t0, gain=0.24); add(X, marimba(68, 0.8), t0 + 0.17, gain=0.24)
    elif ty == "alarm":
        for j, m in enumerate([76, 72, 76, 72]): add(X, marimba(m, 0.45), t0 + j * 0.16, pan=(-0.2 if j % 2 else 0.2), gain=0.26)
        add(X, thump(70, 0.4), t0, gain=0.5)
    elif ty == "buzz": add(X, fft_filter(vib(), 80, 2000), t0, pan=-0.3, gain=0.35)
    elif ty == "alertrow": add(X, bloop(520, 980, 0.1), t0, gain=0.24)
    elif ty == "paste": add(X, whoosh(0.25), t0 - 0.08, gain=0.18); add(X, tick(), t0, gain=0.3)
    elif ty == "think":
        for j in range(int(e.get("d", 0.6) / 0.08)): add(X, tick(), t0 + j * 0.08, gain=0.06)
    elif ty == "verdict": add(X, marimba(64, 0.6), t0, gain=0.26); add(X, marimba(60, 0.8), t0 + 0.16, gain=0.26)
    elif ty == "check": add(X, marimba([79, 83, 86][e.get("k", 0) % 3], 0.7), t0, pan=0.1, gain=0.26)
    elif ty == "node": add(X, bloop(300 + 80 * e.get("k", 0), 720 + 90 * e.get("k", 0), 0.1, 22), t0, pan=pan, gain=0.2)
    elif ty == "count": add(X, marimba(79 + (e.get("k", 0) % 5), 0.3), t0, pan=-0.3 + 0.06 * e.get("k", 0), gain=0.12)
    elif ty == "final": add(X, thump(60, 0.5), t0, gain=0.4)

# ---------------- write ----------------
t = np.arange(N) / SR
def room(x, seed, dec=3.2, amt=0.03):
    n_ir = int(1.8 * SR); it = np.arange(n_ir) / SR
    ir = np.random.default_rng(seed).standard_normal(n_ir) * np.exp(-it * dec); ir[0] = 0
    n = 1 << int(np.ceil(np.log2(len(x) + n_ir)))
    return np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(ir, n), n)[: len(x)] * amt
def write(path, L, R, fade_in=0.2, fade_out=2.5, peak=0.89):
    f = np.minimum(1, t / fade_in) * np.minimum(1, (TOTAL - t) / fade_out).clip(0)
    L, R = L * f, R * f
    p = max(np.abs(L).max(), np.abs(R).max()); L, R = L / p * peak, R / p * peak
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.stack([L, R], 1) * 32767).astype("<i2").tobytes())
L, R = score[0] + room(score[0], 1), score[1] + room(score[1], 2)
write("vo/score.wav", np.tanh(L * 1.1), np.tanh(R * 1.1))
L, R = X[0] + room(X[0], 3, 5, 0.02), X[1] + room(X[1], 4, 5, 0.02)
write("vo/sfx.wav", L, R, fade_out=0.5)
print("score + sfx", round(TOTAL, 2), "s; events", len(EV))
