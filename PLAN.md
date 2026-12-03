# echtpy: plan

Written 2026-12-02. Python first; a Rust port comes after the product settles.

## What it is

A local memory for building apps with Claude Code. Every session, prompt, tool call, commit and app error is kept whole and linked, so one command can walk from an error or a line of code back to the commit, the session and the prompts behind it.

```
$ echtpy why app/invoice.py:88
Line 88 of app/invoice.py
  <- Commit 3f2a9c1  "round totals per currency"
  <- Session 41b7…   (2026-12-06, 14 prompts)
  <- Prompt 9 of 14  "totals are off by a cent for yen, fix the rounding"
```

It is an entry for the Relate by Neo4j Hackathon. Deadline: Friday 2026-12-11, 18:00 Pacific.

## Principles

1. **Keep the raw record whole.** Nothing is summarised or extracted when data comes in. Raw files stay where they are, untouched.
2. **Inside a run the data is tables. Between runs it is links.** Tables go in DuckDB's file format. Links go in Relate.
3. **Command line, not a server.** The agent uses `echtpy`, `duckdb` and `relate` directly. No custom MCP (Model Context Protocol, the plug-in route for agent tools) server.
4. **No model in the core path.** `why` is parsing and queries only. A small, cheap model loop is optional and measured.
5. **Every tier is rebuilt from the one before it.** Delete the tables and links, run ingest, and nothing is lost.
6. **Say what the numbers say.** Where plain SQL (Structured Query Language, table queries) does as well as the graph, the README says so.

## Three tiers

| Tier | What | Where |
|---|---|---|
| Raw | Claude Code transcript files, git history, an error log | Where they already are. Never copied or changed |
| Tables | One Parquet file (a compact table file format) per table | `.echtpy/tables/` in the project being worked on |
| Links | One Relate file | `.echtpy/links.rl` |

**Why Parquet and not one DuckDB file.** Tested on DuckDB 2.0.0: a reader is refused while a writer has the file open, and a writer is refused while a reader has it open. Parquet files have no such lock: four agents read them at once while a writer worked. So ingest builds new files aside and renames them over the old ones.

**Why the links file is rebuilt and swapped.** Relate allows no reader beside a writer on a single file. A full rebuild took 0.15 s on real history, so ingest writes a new file aside and renames it.

### Tables

The four trace tables follow Hoyt Emerson's `duckdb-analytics-agent` (MIT licence; credit it in the README). They are filled from Claude Code's transcripts. echtpy's own loop writes the same four shapes into separate tables (`ask_runs`, `ask_traces`, `ask_api_calls`, `ask_tool_calls`) that its tools cannot see, so one evaluation run can never read another run's answers. This was changed while building, on 2026-12-02: the first plan put both sources in the same four tables.

| Table | One row is |
|---|---|
| `agent_runs` | one human prompt and everything it set off |
| `agents` | one subagent or workflow agent, attached to the run that spawned it |
| `agent_traces` | one model message (one loop step) |
| `api_calls` | one request to the model, with tokens |
| `tool_calls` | one action and its result |
| `ask_runs`, `ask_traces`, `ask_api_calls`, `ask_tool_calls` | the same four shapes for `echtpy ask`'s own runs |
| `file_touches` | one file a tool call read, edited or wrote |
| `commits`, `commit_files` | from git |
| `errors` | one error raised by the app being built |

Views: `file_choices` (one row per run and file) and `replay` (the exact query of each loop step, ready to paste).

Columns to add that the reference lacks: `session_id`, `agent_id`, `parent_run_id`, `prompt_kind`, working directory and git branch, and `toolset` on `ask_runs`.

### Links

| Node | Key |
|---|---|
| `Session` | Claude Code session id |
| `Run` | one human prompt |
| `File` | path relative to the repository root |
| `Commit` | hash |
| `Error` | id from the error log |

| Relationship | From, to | How it is known |
|---|---|---|
| `HAS_RUN` | Session, Run | exact |
| `READ`, `EDITED` | Run, File | exact, from file tools |
| `CHANGED` | Commit, File | exact, from git |
| `MADE` | Session, Commit | rule, name of the rule stored on the relationship |
| `CONTINUES` | Session, earlier Session | from the `Claude-Session` commit trailer |
| `AT` | Error, File (with line) | exact, from the error log |
| `BLAMES` | Error, Commit | git blame at the version that ran |

Every node carries the key of its table row, so any answer can be traced back to the raw record.

## Commands

| Command | What it does |
|---|---|
| `echtpy ingest` | Builds tables and links for the current project. One process, safe to re-run |
| `echtpy why <file:line \| commit \| error \| "text">` | Prints the path with ids. No model |
| `echtpy ask "<question>"` | A loop of about 430 lines on `claude-opus-5-5` with read-only tools, plus a 76-line worker that runs each query in a process of its own. The first plan said 150 lines on `claude-haiku-5-5`: the fences, the timeouts and the raw record took the lines, and the model was changed so the answers are the ones a user would get |
| `echtpy eval` | Runs a question set with two toolsets and prints the comparison. Replays recorded runs with no key |
| `echtpy init` | Adds about ten lines to the project's `CLAUDE.md` so the agent knows where the memory is |

## What was proven on 2026-12-02

Four spikes ran on a real private project: 328 sessions, 275 commits. Code and reports are in `research/` (private, not committed).

| Part | Result |
|---|---|
| Transcripts into the trace tables | 3.7 s for the whole project. A second load added 0 rows. Counts matched an independent recount |
| Commit to session | 208 of 224 commits tied to exactly one session (92.9%), 0 conflicts |
| `why file:line` on 30 sampled lines | 30 found the commit, 25 the session, 4 the exact edit in that session |
| Links build | 4,126 nodes in 0.15 s, 5.7 MB (1.05 MB after `relate clone`) |
| SQL against Cypher on `why` | Same answers on 30 of 30. 3.5 ms against 4.0 ms |
| Agent loop | 177 lines, 5 tests pass with no key |

The tool as built, on the same project on 2026-12-03: 361 sessions and 276 commits ingested in 7.6 s. Of the 227 commits made since the first recorded session, 212 are tied to exactly one session (93.4%). The rule is stricter than the spike's: a commit must also be authored inside the call, so a rebase or an amend no longer ties it. The links file holds 4,267 nodes and 12,664 relationships, is built in 0.37 s and takes 1.2 MB.

### The rule that ties a commit to a session

1. The short hash printed in the result of a shell call whose command contains `git commit` (111 commits, 49.6%).
2. Else the commit time falls inside a `git commit` shell call (197 commits, 87.9%).
3. Else the commit time falls inside any shell call, if that gives exactly one session.

Rules 1 and 2 never disagreed. The `Claude-Session` trailer is not a fourth rule: it points at an earlier session in a chain of continued sessions, so it becomes `CONTINUES`.

### What `why` promises

The commit, the session, and the prompts in that session up to the commit. The exact edit is best effort and is labelled found or not found.

The reason: shell commands were 44.9% of tool calls, and only 66.2% of the file changes in commits were seen by an edit tool. Shell commands do not say which files they touch.

### What is not there

Three walks of unknown depth were measured. None holds up.

| Walk | Measured |
|---|---|
| Subagent tree back to the human prompt | One level deep for 11,869 of 12,323 subagents |
| Sessions linked through shared files | Past one step, 0 of the reached sessions were related |
| History of a line through rewrites | 92 to 97% of lines have no earlier version. Chains of 10 to 24 exist only in the most-changed files |

So the case for the graph is the path as the answer, one file to ship, and a query that reads like the question. It is not speed or reach. The README must say this.

## Scope

**Must have**

- `ingest`, `why` (line, commit, error, text), `init`
- A 20-line error hook for Python apps that writes file, line, message and the git version that ran
- `ask` and `eval`, with recorded runs committed so they replay with no key
- A demo recorded under a clean Claude Code configuration, with a privacy gate
- README, a video of two minutes or less, a Codespaces file

**Should have, in this order**

1. `why --history` for the most-changed files: the chain of commits and prompts that rewrote a line. About a quarter to a third of commits rewrote lines written by one of the three commits just before them ("the agent broke it, then fixed it").
2. A meeting transcript file as a source, and `tasks add --from <segment>`.
3. A Todoist mirror: create and close only.

These slip first. Items 2 and 3 are also the two things a judge cannot run without accounts.

Built on 2026-12-02, after every check of the must-haves passed:

- Item 1: `echtpy why <file:line> --history`. Git walks the line back; the store gives each version's commit, session and prompt.
- Item 2: `echtpy meetings add FILE` keeps a Superwhisper transcript with only its id, title, time and speaker turns. `echtpy tasks add --from <segment> "title"` logs a task. A prompt or a commit message that names the task id is tied to it. New tables `meetings`, `segments`, `tasks` and `task_refs`; new links `SAID`, `FROM`, `CITES` and `FOR`. `why` walks on to the task and the sentence, and `why task_<id>` goes the other way. It is tested on an invented project and is not in the demo.
- Item 3, the Todoist mirror, is not built. It needs an account token, and it cannot be checked without writing to a real account.

**Cut for now**

Extraction models (GLiNER, Jev), a custom MCP server, vector search, Rust, DuckDB's Quack server, the walk through shared files, hosted copies for judges.

## Days

| Day | Work |
|---|---|
| Thu 3 Dec | Repo skeleton with uv. `ingest`: tables as Parquet, git tables, links |
| Fri 4 | `why` for lines, commits and text. `init` |
| Sat 5 | Error hook. `why` from an error, end to end on a small app. **Checkpoint tonight** |
| Sun 6 | Record the clean demo. Privacy gate with a planted-secret test |
| Mon 7 | `ask` and `eval`, live. Results table |
| Tue 8 | Should-haves, in order |
| Wed 9 | README. Codespaces file. Fresh clone on clean Linux |
| Thu 10 | Video. Submission text. Submit |
| Fri 11 | Buffer until 18:00 Pacific |

**Checkpoint, Saturday night.** If `why` from an error does not work end to end on the small app, drop every should-have and spend Tuesday on the core.

Hours the spikes estimated to reach submission quality: tables 10 to 14, links 14, loop 6, line history 6.

## Build notes from the spikes

**Reading transcripts**

- A message's token usage repeats on every record of that message, and earlier records can carry partial counts. Take the largest value per message id.
- Use Claude Code's own string ids as keys (message id, tool call id). That is what makes loading repeatable.
- A human prompt is a top-level user record with no tool result, not marked meta, not a compaction summary. When `promptSource` is present it must be `typed`, `queued`, `suggestion_accepted` or `sdk`. This decided 86% of prompts.
- Subagents attach to their run through `toolUseId` in the `.meta.json` beside each subagent file. Workflow agents attach through the folder named in the Workflow tool result. 59% of model requests came from subagents and workflow agents.
- One repository's sessions live in several transcript folders, because the folder is named after the directory where the session started. Match on working directory, not on folder name.
- Paths can point into worktree directories that no longer exist. Map them back through git history.
- The file-history records in transcripts add nothing beyond the edit tools. Do not use them.
- Load through Arrow, not row by row (3.7 s against 17 s). Stream file by file: holding everything in memory peaked at 2.2 GB.
- Cost columns are estimates. Label them so.

**Relate (relate-db 1.5.0)**

- Pin the Python package and the command line to the same version. The 1.4.0 command line cannot read a directory store written by 1.5.0. It reads single files fine.
- Ship a single file. `relate clone --to-snapshot-format parquet` makes a compact one. `db.checkpoint` is not available from Python.
- Use shortest-path forms only. An open-ended "all paths" pattern over branching history timed out at 60 s.
- A filter inside a quantified path pattern with `ANY SHORTEST` timed out. Write the filtered relationship at build time.
- `WHERE all(...)` after `ANY SHORTEST` filters the path already chosen. Results are wrong and change between runs.

**The loop**

- A read-only DuckDB connection can still read local files through functions such as `read_text`. The query tool needs three fences: exactly one `SELECT`, a read-only open, and `enable_external_access=false` with the configuration locked.
- Cap results (50 rows, 4,000 characters) and set a `truncated` flag. Cap the loop at 8 steps.
- Put the "last step: submit your answer" note inside the final tool result, not after it.
- Turn off the SDK's own retries so every attempt gets a trace row.
- Add a statement timeout for DuckDB.
- Expected cost of a 15-question, two-toolset run on Haiku 5.5 at documented prices: $0.05 to $0.25. Measured live on 2026-12-03, on Opus 5.5 instead, with 16 questions and two toolsets: $0.97 for 32 runs and 124 requests.

## Decide on day one

1. **How the demo's git history ships.** Recommended: a git bundle file in the repo plus one command that unpacks it, so `why file:line` works for anyone who clones.
2. **Where the committed demo stores live.** Recommended: `demo/.echtpy/`.

## Before the repository goes public

- Only the clean demo is committed. Real Claude Code history never is. The privacy gate must fail on a planted fake key before it is trusted.
- A table in the README of what existed in the earlier private project (echt, started 2026-08-24) and what is new here. The same text goes in the submission form.
- A statement of AI use: built with Claude Code, which model, and where its transcripts sit in the repo.
- Credit for the trace table design (Hoyt Emerson, MIT).
- The GitHub topic `relate`.
- One command to a first result with no key, tested on a fresh clone on Linux.

## Where things are

| What | Where |
|---|---|
| Spike code (reusable) and its checks | `research/raw/echtpy-spikes/{tables,links,lineage,loop}` |
| Spike reports | `research/reports/echtpy-spikes/` |
| Everything else from the research | `research/README.md` |

The `.duckdb` and `.rl` files under `research/` hold private history. `research/` is ignored by git and must stay that way.
