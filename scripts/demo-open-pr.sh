#!/usr/bin/env bash
# Demo of `leapfrog run --open-pr`: copies the bundled Pydantic v1 fixture into a new
# private throwaway repo under your GitHub account, runs Leapfrog on it, and opens a
# draft pull request with the scorecard comment.
#
#   scripts/demo-open-pr.sh                 # Nexus Auto on Fireworks, cap $0.40 (about $0.01)
#   PROVIDER=fake scripts/demo-open-pr.sh   # offline fake model, $0
#
# Needs: gh (logged in), uv, and FIREWORKS_API_KEY in the environment or in .env.
# Delete the repo afterwards: gh repo delete <owner>/<repo> --yes  (needs the delete_repo scope).
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
provider="${PROVIDER:-fireworks}"
owner="$(gh api user -q .login)"
name="leapfrog-demo-$(date -u +%Y%m%d-%H%M%S)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

if [ "$provider" != "fake" ] && [ -z "${FIREWORKS_API_KEY:-}" ] && [ -f "$here/.env" ]; then
  set -a; . "$here/.env"; set +a
fi

cp -R "$here/tests/fixtures/tinyshop" "$work/$name"
cd "$work/$name"
git init -q -b main
git add .
git -c user.name="$owner" -c user.email="$owner@users.noreply.github.com" commit -qm "tinyshop on Pydantic v1"
gh repo create "$owner/$name" --private --source . --push --description "Leapfrog --open-pr demo; safe to delete" >/dev/null
echo "Created https://github.com/$owner/$name"

args=(run "$work/$name" --open-pr --state-dir "$work/state" --provider "$provider")
if [ "$provider" != "fake" ]; then
  args+=(--model auto --escalate-model auto --allow-router --max-usd 0.40)
fi
cd "$here"
uv run leapfrog "${args[@]}"
