#!/usr/bin/env bash
# The real benchmark run on Fireworks, capped at $10, then the write-up's results table regenerated.
#   export FIREWORKS_API_KEY=...   (never committed; never echoed by this script)
#   scripts/real-run.sh
# Output: results/<UTC timestamp>/{bench.json,run.log,<repo>/events.jsonl,<repo>/leapfrog.patch} and
# docs/submission.html rows between the REAL-RESULTS markers. Paths inside are relative to the results
# folder and no home path survives (leapfrog.portable checks it), so the folder is safe to commit.
# Commit results/ and the doc yourself after reading them.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -z "${FIREWORKS_API_KEY:-}" ]; then
  echo "real-run: FIREWORKS_API_KEY is not set. Export it first; nothing was run." >&2
  exit 2
fi

MAX_USD=10
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT="results/$STAMP"
STATE=".leapfrog/real-$STAMP"
mkdir -p "$OUT"

echo "real-run: leapfrog bench --provider fireworks --max-usd $MAX_USD -> $OUT"
set +e
uv run leapfrog bench --provider fireworks --max-usd "$MAX_USD" --state-dir "$STATE" 2>&1 | tee "$OUT/run.log"
CODE=${PIPESTATUS[0]}
set -e

if [ ! -f "$STATE/out/bench.json" ]; then
  echo "real-run: no scorecard was written (exit $CODE); see $OUT/run.log" >&2
  exit "${CODE:-2}"
fi
# Same layout as the state folder's out/, so bench.json's relative patch paths still resolve.
cp "$STATE/out/bench.json" "$OUT/bench.json"
for d in "$STATE"/out/*/; do
  name=$(basename "$d"); mkdir -p "$OUT/$name"
  for f in events.jsonl scorecard.json leapfrog.patch; do
    if [ -f "$d/$f" ]; then cp "$d/$f" "$OUT/$name/$f"; fi
  done
done
# The log can quote paths (errors, clones); make everything relative and fail if a home path is left.
uv run python -m leapfrog.portable "$OUT" "$PWD"

python3 scripts/render_results.py "$OUT/bench.json" docs/submission.html | tee "$OUT/film-placeholders.txt"
echo "real-run: done (bench exit $CODE). Table updated in docs/submission.html; film numbers in $OUT/film-placeholders.txt"
exit 0
