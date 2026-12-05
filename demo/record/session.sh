#!/usr/bin/env bash
# Plays the demo inside the container: a staged kickoff call with the client (call.json) and two
# tasks taken from it, then a small app built by Claude Code in four sessions, one crash caught by
# the error hook, and a later session that fixes it. Session 1 cites the CSV task in one prompt and
# commits in a later one; session 2 names the rounding task and commits in the same prompt. The
# walk from the error then reaches the client's sentence: error, commit, prompt, task, meeting.
# usage: session.sh MODEL     (needs ANTHROPIC_API_KEY in the environment; record.sh runs it)
set -euo pipefail
MODEL="${1:?usage: session.sh MODEL}"
BUDGET="${BUDGET_USD:-5}"
mkdir -p /out/results /work/tally
cd /work/tally

run_prompt() {  # name, prompt, extra claude options
  local name="$1" prompt="$2"; shift 2
  echo "== $name" >&2
  claude -p "$prompt" --model "$MODEL" --dangerously-skip-permissions \
    --max-budget-usd "$BUDGET" --output-format json "$@" > "/out/results/$name.json"
}

require_walk_to_client() {  # a file holding the output of echtpy why error
  # The rounding task, and under it the sentence of the call it came from: any other task is the wrong walk.
  grep -A1 -- "<- Task $ROUNDING_TASK " "$1" | grep -q -- '<- Meeting "' && return 0
  echo "echtpy why error does not reach $ROUNDING_TASK and its sentence in the call (see $1): the demo does not show the walk to the client" >&2
  return 1
}

git init -q -b main
git config user.name "echtpy demo"
git config user.email "demo@echtpy.invalid"
echtpy init
git add -A
git commit -q -m "Start the project with echtpy init"

# The kickoff call with the client, and the two tasks taken from what she asked for.
echtpy meetings add /record/call.json
CSV_TASK="$(echtpy tasks add --from seg_shopcall_2 "CSV output for finance")"
ROUNDING_TASK="$(echtpy tasks add --from seg_shopcall_4 "Round totals per currency, never guess decimals")"
for task_id in "$CSV_TASK" "$ROUNDING_TASK"; do
  [[ "$task_id" =~ ^task_[0-9a-f]{8}$ ]] || { echo "echtpy tasks add printed '$task_id', not a task id: the demo has no task to cite" >&2; exit 3; }
done

# Session 1: build the app, then the CSV task in the same session, committed only in a later prompt.
run_prompt s1-build 'Build a small Python command line app called tally in this repo. Running "python3 -m tally invoices.json" reads a JSON list of invoices (each has a customer, a currency and lines with qty and unit_price) and prints one total per customer and currency. Standard library only. Put the logic in tally/invoice.py and the entry point in tally/__main__.py. Add a sample invoices.json with three USD invoices, and a few unittest tests. Wire in the error hook the way CLAUDE.md describes. Commit when the tests pass.'
HEAD_BEFORE_CSV="$(git rev-parse HEAD)"
run_prompt s1-csv 'Add a --csv flag that prints customer,currency,total lines instead of the table. This is '"$CSV_TASK"' from the kickoff call. Test it, but do not commit yet.' --continue
if [[ "$(git rev-parse HEAD)" != "$HEAD_BEFORE_CSV" ]]; then
  # Not fatal: the walk from the error does not need it. The recording then lacks one case.
  echo "WARNING: s1-csv committed although told not to, so no task here is cited in one prompt and committed in a later one" | tee -a /out/warnings.txt >&2
fi
run_prompt s1-commit 'Commit it.' --continue

# Session 2: the change that will break on a currency nobody asked for.
run_prompt s2-rounding 'Totals must be rounded per currency. This is '"$ROUNDING_TASK"' from the kickoff call. We bill in USD and EUR, both with 2 decimals. Keep a table of decimals per currency in tally/invoice.py and use it when rounding the totals. A currency that is not in the table is an error: never guess its decimals. Add two EUR invoices to the sample. Commit when the tests pass.'

# A new day's invoices arrive, with yen in them. The app is run by hand and fails.
cp /record/invoices-today.json invoices-today.json
python3 -m tally invoices-today.json > /out/crash.stdout 2> /out/crash.stderr || echo "tally exit status $?" >&2
test -s .echtpy-log/errors.jsonl || { echo "the error hook logged nothing: the demo has no error to explain" >&2; exit 3; }
# Checked here, before two more sessions are paid for: the failing line has to lead to the client.
echtpy ingest > /dev/null
echtpy why error > /out/why-crash.txt
require_walk_to_client /out/why-crash.txt || exit 3

# Session 3: ask the memory where the failing line came from, then fix it.
run_prompt s3-fix 'tally failed on today'"'"'s invoices: run "python3 -m tally invoices-today.json" to see it. Before changing anything, use echtpy to find out which commit and which prompt the failing line came from, and what the client asked for, and tell me what you found. Then make yen work (JPY has 0 decimals), add a test, and commit.'

# Session 4: one more feature in the same file.
run_prompt s4-filter 'Add a --currency CODE option that prints only the totals in that currency. Test it and commit.'

echtpy ingest
echtpy why error > /out/why-error.txt
cat /out/why-error.txt
echtpy tasks > /out/tasks.txt

git bundle create /out/app.bundle --all
cp .echtpy-log/errors.jsonl /out/errors.jsonl
# Only an app that logs with Python's logging has this file.
if [[ -f .echtpy-log/logs.jsonl ]]; then cp .echtpy-log/logs.jsonl /out/logs.jsonl; fi
cp -r .echtpy-log/meetings /out/meetings
cp .echtpy-log/tasks.jsonl /out/tasks.jsonl
cp -r "$CLAUDE_CONFIG_DIR/projects" /out/projects
git log --format='%h %ad %s' --date=iso-strict > /out/git-log.txt
claude --version > /out/claude-version.txt

# The newest error is the one a bare "echtpy demo" explains, and sessions 3 and 4 may have logged
# another. Checked last, so a recording that fails here still leaves everything above in /out.
require_walk_to_client /out/why-error.txt || exit 3
