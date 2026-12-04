#!/usr/bin/env bash
# One agent run inside the recording container. compare.sh passes this script on stdin:
#   docker run --rm -i ... bash -s -- ARM MODEL < demo/record/trial.sh
# Mounts: /stage (the repo and the Claude Code configuration to start from) read-only, /out writable.
# Environment: COMPARE_PROMPT, the prompt; ANTHROPIC_API_KEY and BUDGET_USD unless DRY_RUN=1,
# which does every step but the agent call.
# The whole body is one function, called on the last line with stdin from /dev/null: bash reads the
# entire script before any command runs, so no command can read the rest of the script as its input.
set -euo pipefail

run_one_comparison_trial_in_container() {
  local arm="${1:?usage: trial.sh echtpy|git|told|instructed MODEL}" model="${2:?usage: trial.sh echtpy|git|told|instructed MODEL}"
  local repo=/work/tally config="$CLAUDE_CONFIG_DIR"
  mkdir -p /out/raw/transcripts "$config"

  # The starting point, copied so this container's user owns it.
  cp -a /stage/repo "$repo"
  cp -a /stage/config/. "$config/"
  mkdir -p "$config/projects"
  find "$config/projects" -type f | sort > /tmp/transcripts-before.txt

  cd "$repo"
  case "$arm" in
    echtpy|told)
      echtpy ingest
      ;;
    git|instructed)
      uv tool uninstall echtpy
      rm -rf /src/echtpy
      uv cache clean
      hash -r
      if command -v echtpy > /dev/null; then
        echo "echtpy is still on PATH at $(command -v echtpy)" >&2
        exit 3
      fi
      if python3 -c "import echtpy" 2> /dev/null; then
        echo "python3 can still import echtpy" >&2
        exit 3
      fi
      local left
      left="$(find / -xdev -path /proc -prune -o -type d -name echtpy -print 2> /dev/null || true)"
      if [ -n "$left" ]; then
        echo "echtpy folders are still on disk: $left" >&2
        exit 3
      fi
      ;;
    *)
      echo "trial.sh: unknown arm $arm (echtpy, git, told or instructed)" >&2
      exit 2
      ;;
  esac
  local start
  start="$(git -C "$repo" rev-parse HEAD)"

  if [ "${DRY_RUN:-}" = 1 ]; then
    echo "== DRY_RUN=1: the agent is not called" >&2
    # A stand-in transcript where Claude Code would write one, holding one echtpy command, so a dry
    # run also proves that a trial's transcript reaches the grade: its report then counts 1 per trial.
    mkdir -p "$config/projects/-work-tally"
    printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"dry-run","name":"Bash","input":{"command":"echtpy why error"}}]}}' \
      > "$config/projects/-work-tally/dry-run.jsonl"
  else
    echo "== $arm agent on $model" >&2
    claude -p "$COMPARE_PROMPT" --model "$model" --dangerously-skip-permissions \
      --max-budget-usd "${BUDGET_USD:-2}" --output-format json > /out/raw/result.json < /dev/null \
      || echo "the agent exited with status $?" >&2
  fi

  # What the agent left. None of these steps may stop the trial.
  git -C "$repo" add -N -- . ':!invoices-today.json' || echo "git add -N failed" >&2
  git -C "$repo" diff "$start" > /out/fix.diff || echo "git diff failed" >&2
  tar -cf /out/repo-after.tar -C "$repo" . || echo "tar of the repo failed" >&2
  find "$config/projects" -type f | sort > /tmp/transcripts-after.txt || true
  comm -13 /tmp/transcripts-before.txt /tmp/transcripts-after.txt | while read -r transcript; do
    local name="${transcript#"$config/projects/"}"
    # Claude Code names a project folder after its path, so the name starts with a dash: "--" stops
    # dirname from reading it as an option.
    mkdir -p "/out/raw/transcripts/$(dirname -- "$name")" && cp "$transcript" "/out/raw/transcripts/$name" \
      || echo "could not copy $name" >&2
  done || true

  if [ "${DRY_RUN:-}" = 1 ]; then
    # What this container can see: its bind mounts and every file of interest by name.
    {
      echo "== mounts"
      grep -Ev '^(proc|sysfs|cgroup|cgroup2|devpts|mqueue|shm|overlay|tmpfs) ' /proc/mounts || true
      echo "== files"
      find / /stage -xdev -path /proc -prune -o \( -iname '*echtpy*' -o -name 'call.json' -o -name 'compare*' \
        -o -name 'session.sh' -o -name '*.bundle' -o -name 'tasks.jsonl' -o -path '*/meetings/*' \) -print \
        2> /dev/null || true
    } > /out/raw/visible.txt
  fi
}

run_one_comparison_trial_in_container "$@" < /dev/null
