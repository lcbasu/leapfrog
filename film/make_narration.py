"""Writes narration.txt (the voice script, one scene per paragraph) from script.json.
    python3 make_narration.py
"""
import json

s = json.load(open("script.json"))
with open("narration.txt", "w") as f:
    f.write("Leapfrog demo film: narration (draft, ~90 s). Voice: " + s["voice"] + "\n")
    f.write(s["placeholders"] + "\n\n")
    for k, sc in enumerate(s["scenes"], 1):
        f.write(f"{k}. {sc['id']} [{sc['tag']}]\n{sc['line']}\n   On screen: {sc['shows']}\n\n")
print("narration.txt", sum(len(sc["line"].split()) for sc in s["scenes"]), "words")
