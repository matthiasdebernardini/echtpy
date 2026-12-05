#!/usr/bin/env bash
# Runs the comparison: TRIALS trials of each arm in ARMS (default "echtpy git told instructed": echtpy
# with the notes as recorded, git alone, echtpy with the one line added to the recorded notes that says
# when to ask, and git alone with one note that says when to ask with git blame and git log, the
# control for the told arm's instruction), every agent given demo/record/compare-prompt.txt. Each trial is three fresh containers
# from the image record.sh builds: prepare (reads demo/), the agent (sees only the prepared repo and
# configuration), and the grade (no network).
# A results folder holds one model's trials: RESULTS (default demo/compare) gets each trial's
# grade.json and fix.diff in <arm>-<n>/. A run replaces only the arms it runs: it removes their trial
# folders first and keeps the other arms', so one arm can be added to an earlier run of the same
# model. Then the report and the privacy gate over RESULTS.
#
# usage: demo/record/compare.sh [TRIALS] [MODEL]      (defaults: 10, claude-opus-5-5)
#   ARMS=told demo/record/compare.sh 10                                       the told arm, into demo/compare
#   ARMS=instructed demo/record/compare.sh 10                                 the instructed arm, into demo/compare
#   RESULTS=demo/compare-sonnet demo/record/compare.sh 10 claude-sonnet-5-5   every arm on Sonnet, in its own folder
# Needs Docker, uv and ANTHROPIC_API_KEY in the environment. It spends model credit: every trial
# is one agent run of up to BUDGET_USD (default 2) dollars, one per arm and trial number.
# DRY_RUN=1 does everything but the agent call and needs no key. It never writes into demo/: its
# grades and the report stay in a temporary folder whose path is printed.
# The raw output of each trial (the agent's result JSON, its transcript, the repo it left) stays in
# a temporary folder whose path is printed: transcripts hold Claude Code's own system prompt, which
# is not published.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
TRIALS="${1:-10}"
MODEL="${2:-claude-opus-5-5}"
ARMS="${ARMS:-echtpy git told instructed}"
NARMS=0
SEEN=" "
for arm in $ARMS; do
  case "$arm" in
    echtpy|git|told|instructed) ;;
    *) echo "compare.sh: unknown arm $arm in ARMS (echtpy, git, told or instructed)" >&2; exit 2 ;;
  esac
  case "$SEEN" in
    *" $arm "*) echo "compare.sh: the arm $arm is twice in ARMS" >&2; exit 2 ;;
  esac
  SEEN="$SEEN$arm "
  NARMS=$((NARMS + 1))
done
if [ "$NARMS" = 0 ]; then
  echo "compare.sh: ARMS names no arm (echtpy, git, told or instructed)" >&2
  exit 2
fi
DRY=0
[ "${DRY_RUN:-}" = 1 ] && DRY=1
if [ "$DRY" = 0 ] && [ -z "${ANTHROPIC_API_KEY:-}" ]; then
  echo "compare.sh: ANTHROPIC_API_KEY is unset (set DRY_RUN=1 to run everything but the agent)" >&2
  exit 2
fi
PROMPT="$(cat demo/record/compare-prompt.txt)"
if [ "$DRY" = 1 ]; then
  AGENT_ENV=(-e DRY_RUN=1)
  GRADE_FLAG=(--dry-run)
  RESULTS="$(mktemp -d)"
else
  AGENT_ENV=(-e ANTHROPIC_API_KEY -e BUDGET_USD)
  GRADE_FLAG=()
  RESULTS="${RESULTS:-demo/compare}"
  # Before anything is removed or paid for: the folder must not hold another model's trials.
  python3 demo/record/compare.py check "$RESULTS" "$MODEL"
  # Only the trial folders of the arms this run makes, <arm>-<digits>: the other arms' stay.
  for arm in $ARMS; do
    for old in "$RESULTS/$arm"-*; do
      case "${old##*/"$arm"-}" in
        '' | *[!0-9]*) continue ;;
      esac
      rm -rf "$old"
    done
  done
fi
mkdir -p "$RESULTS"

docker build -q -f demo/record/Dockerfile -t echtpy-record .
NO_GRADE=0
for n in $(seq 1 "$TRIALS"); do
  for arm in $ARMS; do
    TRIAL="$(mktemp -d)"
    mkdir -p "$TRIAL/out"
    echo "== trial $n, $arm arm, in $TRIAL" >&2
    if docker run --rm -v "$PWD/demo:/demo:ro" -v "$PWD/demo/record:/record:ro" -v "$TRIAL:/trial" echtpy-record \
        python3 /record/compare.py prepare --demo /demo --record /record --arm "$arm" \
        --repo /trial/stage/repo --config /trial/stage/config --state /trial/state.json; then
      docker run --rm -i "${AGENT_ENV[@]}" -e COMPARE_PROMPT="$PROMPT" \
        -v "$TRIAL/stage:/stage:ro" -v "$TRIAL/out:/out" echtpy-record \
        bash -s -- "$arm" "$MODEL" < demo/record/trial.sh \
        || echo "trial $n: the $arm agent container failed" >&2
      docker run --rm --network none -v "$TRIAL:/trial" -v "$PWD/demo/record:/record:ro" echtpy-record \
        bash -c 'mkdir -p /work/tally
          if [ -f /trial/out/repo-after.tar ]; then tar -xf /trial/out/repo-after.tar -C /work/tally; fi
          python3 /record/compare.py grade --repo /work/tally --record /record --state /trial/state.json \
            --transcripts /trial/out/raw/transcripts --result /trial/out/raw/result.json \
            --arm "$1" --model "$2" --out /trial/out/grade.json "${@:3}"' \
        grade "$arm" "$MODEL" ${GRADE_FLAG[@]+"${GRADE_FLAG[@]}"} \
        || echo "trial $n: the $arm grade failed" >&2
    else
      echo "trial $n: preparing the $arm arm failed" >&2
    fi
    if [ -f "$TRIAL/out/grade.json" ]; then
      mkdir -p "$RESULTS/$arm-$n"
      cp "$TRIAL/out/grade.json" "$RESULTS/$arm-$n/"
      if [ -f "$TRIAL/out/fix.diff" ]; then cp "$TRIAL/out/fix.diff" "$RESULTS/$arm-$n/"; fi
    else
      NO_GRADE=$((NO_GRADE + 1))
    fi
  done
done

echo "Trials that produced no grade: $NO_GRADE of $((TRIALS * NARMS))"
python3 demo/record/compare.py report "$RESULTS"
if [ "$DRY" = 1 ]; then
  echo "Dry run: grades and diffs in $RESULTS; nothing was written to demo/"
else
  uv run echtpy gate "$RESULTS"
fi
