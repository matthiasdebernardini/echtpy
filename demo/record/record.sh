#!/usr/bin/env bash
# Records the demo again from nothing: builds the clean container, lets Claude Code build the
# small app in it, copies the result into demo/, rebuilds the demo's store and runs the
# privacy gate over everything that would be published.
#
# usage: demo/record/record.sh [MODEL]      (default: claude-opus-5-5)
# Needs Docker, uv and ANTHROPIC_API_KEY in the environment. It spends model credit.
# A new recording has new commit hashes and session ids: demo/questions.json and the numbers
# in the README belong to the recording that is committed.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
MODEL="${1:-claude-opus-5-5}"
OUT="$(mktemp -d)"
# Said first: a recording that stops halfway has still been paid for, and this is where it is.
echo "The container's own output goes to $OUT" >&2

docker build -q -f demo/record/Dockerfile -t echtpy-record .
docker run --rm -e ANTHROPIC_API_KEY -v "$PWD/demo/record:/record:ro" -v "$OUT:/out" \
  echtpy-record bash /record/session.sh "$MODEL"

python3 demo/record/publish.py "$OUT" demo
# The unpacked history and the store are built from what was just copied in.
rm -rf demo-app demo/.echtpy
uv run echtpy demo ingest
uv run echtpy gate demo
if [ -s "$OUT/warnings.txt" ]; then cat "$OUT/warnings.txt" >&2; fi
echo "Recorded. The container's own output is in $OUT"
