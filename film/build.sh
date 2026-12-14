#!/bin/bash
# Leapfrog film build: footage -> timings -> timeline -> picture -> score + effects -> mix -> captions.
#   ./build.sh draft [workers]   1080p30, NO voice: estimated timings, synth score + effects only -> out/leapfrog-draft-1080p.mp4
#   ./build.sh voice [workers]   1080p30 with the ElevenLabs voice (PAID API, tts11.py) -> out/leapfrog-demo-1080p.mp4
#   ./build.sh 4k [workers]      2160p60 with the voice (needs `voice` run first) -> out/leapfrog-demo-4k.mp4
# Needs: node + Playwright (node_modules -> ~/Developer/demo-video-skill/engine/node_modules), Chrome, ffmpeg,
# numpy (~/.demo-video-tts/.venv). The draft calls no paid API.
# Fonts in assets/fonts: Hedvig Letters Serif and Inter, both SIL OFL 1.1.
set -e
cd "$(dirname "$0")"
PY=~/.demo-video-tts/.venv/bin/python
MODE=${1:-draft}; WK=${2:-4}
[ -e node_modules ] || ln -s ~/Developer/demo-video-skill/engine/node_modules node_modules
[ -n "$(ls capture/web/*.png 2>/dev/null)" ] || node capture/capture-web.mjs
python3 make_narration.py
python3 prep.py
if [ "$MODE" = draft ]; then
  rm -f vo/*.wav            # a stale voice must not leak into a draft
  python3 estimate_vo.py
else
  $PY tts11.py              # PAID: ElevenLabs. Cached per line in vo11/lines.
  $PY whisper_check.py
fi
mkdir -p out stills
node -e "
const { chromium } = require('playwright'); const fs = require('fs'); const path = require('path');
(async () => { const b = await chromium.launch({ channel: 'chrome', headless: true }); const p = await b.newPage({ viewport: { width: 1920, height: 1080 } });
await p.goto('file://' + path.resolve('film.html')); await p.evaluate(() => window.READY);
for (const [k, f] of [['TIMELINE','timeline'],['EVENTS','events'],['DIEGETIC','diegetic']]) fs.writeFileSync('out/'+f+'.json', JSON.stringify(await p.evaluate((k) => window[k], k), null, 1));
await b.close(); })();"
$PY audio.py
if [ "$MODE" = 4k ]; then
  node render4k.mjs $WK 2
  python3 mix.py out/video-4k.mp4 out/leapfrog-demo-4k.mp4
else
  node render4k.mjs $WK 1
  python3 mix.py out/video-1080p.mp4 "out/leapfrog-$([ "$MODE" = draft ] && echo draft || echo demo)-1080p.mp4"
fi
python3 srt.py
echo BUILD-DONE
