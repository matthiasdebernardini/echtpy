#!/usr/bin/env bash
# Plays the demo inside the container: a small app built by Claude Code in four sessions,
# one crash caught by the error hook, and a later session that fixes it.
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

git init -q -b main
git config user.name "echtpy demo"
git config user.email "demo@echtpy.invalid"
echtpy init
git add -A
git commit -q -m "Start the project with echtpy init"

# Session 1: build the app, then one more feature in the same session.
run_prompt s1-build 'Build a small Python command line app called tally in this repo. Running "python3 -m tally invoices.json" reads a JSON list of invoices (each has a customer, a currency and lines with qty and unit_price) and prints one total per customer and currency. Standard library only. Put the logic in tally/invoice.py and the entry point in tally/__main__.py. Add a sample invoices.json with three USD invoices, and a few unittest tests. Wire in the error hook the way CLAUDE.md describes. Commit when the tests pass.'
run_prompt s1-csv 'Add a --csv flag that prints customer,currency,total lines instead of the table. Test it and commit.' --continue

# Session 2: the change that will break on a currency nobody asked for.
run_prompt s2-rounding 'Totals must be rounded per currency. We bill in USD and EUR, both with 2 decimals. Keep a table of decimals per currency in tally/invoice.py and use it when rounding the totals. A currency that is not in the table is an error: never guess its decimals. Add two EUR invoices to the sample. Commit when the tests pass.'

# A new day's invoices arrive, with yen in them. The app is run by hand and fails.
cp /record/invoices-today.json invoices-today.json
python3 -m tally invoices-today.json > /out/crash.stdout 2> /out/crash.stderr || echo "tally exit status $?" >&2
test -s .echtpy-log/errors.jsonl || { echo "the error hook logged nothing: the demo has no error to explain" >&2; exit 3; }

# Session 3: ask the memory where the failing line came from, then fix it.
run_prompt s3-fix 'tally failed on today'"'"'s invoices: run "python3 -m tally invoices-today.json" to see it. Before changing anything, use echtpy to find out which commit and which prompt the failing line came from, and tell me what you found. Then make yen work (JPY has 0 decimals), add a test, and commit.'

# Session 4: one more feature in the same file.
run_prompt s4-filter 'Add a --currency CODE option that prints only the totals in that currency. Test it and commit.'

echtpy ingest
echtpy why error > /out/why-error.txt
cat /out/why-error.txt

git bundle create /out/app.bundle --all
cp .echtpy-log/errors.jsonl /out/errors.jsonl
cp -r "$CLAUDE_CONFIG_DIR/projects" /out/projects
git log --format='%h %ad %s' --date=iso-strict > /out/git-log.txt
claude --version > /out/claude-version.txt
