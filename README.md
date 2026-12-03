# echtpy

A local memory for building apps with Claude Code.

echtpy keeps every Claude Code session, prompt, tool call, commit and app error of a project, whole and linked. One command then walks from an error in the running app back to the line that failed, the commit that wrote the line, the session that made the commit, and the prompt behind it.

```
$ echtpy demo
The demo app raised the error below. echtpy traces it back to the commit, the session and the prompt behind it.

Error err_96ad5d57ce  InvoiceError: invoice 0: unknown currency 'JPY': add its decimals to DECIMALS  2026-12-03 02:57 UTC
  at tally/invoice.py:61 in totals  (version cdca595, clean tree)
  <- Commit cdca595  "Round totals per currency from a DECIMALS table"  2026-12-03 02:57 UTC
  <- Session 2053a070  2026-12-03, 1 prompt  (rule: commit_call_window)
  <- Prompt 1 of 1  "Totals must be rounded per currency. We bill in USD and EUR, both with 2 decimals. Keep a table o..."
     exact edit: found (Edit, tool call toolu_01Y6jmEKZmSLNPCDyJv2wHGc, prompt 1)
```

No model runs in that path. It is parsing, `git blame`, and a few queries over a Relate graph and the tables beside it.

This is an entry for the Relate by Neo4j Hackathon (December 2026).

## Try it: one command, no key

You need `git` and [`uv`](https://docs.astral.sh/uv/). Clone this repository, then:

```
uv run echtpy demo
```

The first run unpacks the demo app's git history from `demo/app.bundle` into `demo-app/` (git ignores it), so `git blame` has something to read. Then it prints the walk shown above, from the store committed in `demo/.echtpy/`.

In GitHub Codespaces, create a codespace on `main`. Its setup installs the pinned tools, and `echtpy demo` works as soon as the terminal opens.

More to try, all without a key:

```
uv run echtpy demo why tally/invoice.py:61       # from a line of code
uv run echtpy demo why 29a49a6                   # from a commit
uv run echtpy demo why "never guess"             # from a phrase in a prompt or a commit
uv run echtpy demo why tally/invoice.py:86 --history   # the earlier versions of a line, and who asked for each
uv run echtpy demo why error --show-query        # the queries behind the answer, ready to paste
uv run echtpy demo why error --sql               # the same answer from the tables alone
uv run echtpy demo eval                          # the recorded model evaluation, graded and replayed
uv run echtpy demo ingest                        # rebuild the store from the raw files
```

After `demo ingest`, git shows `demo/.echtpy/links.rl` as changed: a rebuilt Relate file has other bytes and the same graph. Every Parquet file comes out byte for byte the same.

The store is there to be inspected. With the Relate and DuckDB command lines (`mise install` gets the pinned versions):

```
relate query --database demo/.echtpy/links.rl --read-only \
  "MATCH (e:Error)-[:BLAMES]->(c:Commit)<-[m:MADE]-(s:Session) RETURN e.id, c.short, s.id, m.rule"

cd demo && duckdb -init .echtpy/views.sql -c "SELECT prompt_index, left(prompt, 60) FROM agent_runs ORDER BY started_at"
```

## How it works

Three tiers. Each one is rebuilt from the one before it, so deleting the tables and the links loses nothing.

| Tier | What | Where |
|---|---|---|
| Raw | Claude Code's transcript files, the git history, the app's error log | Where they already are. Never copied or changed |
| Tables | One Parquet file per table, read with DuckDB | `.echtpy/tables/` in the project |
| Links | One Relate graph file | `.echtpy/links.rl` |

`echtpy ingest` reads the raw tier and writes the other two. On the demo it takes 0.4 s. On a real private project (361 sessions, 50,408 tool calls, 276 commits) it takes 7.6 s. It builds new files aside and renames them over the old ones, so a reader never sees a half-written file. The files are renamed one after another: a reader that opens the store in that instant can see tables of the new build beside tables of the old one, and the next read is whole.

**Inside a run the data is tables.** One row per prompt (`agent_runs`), per model message (`agent_traces`), per model request (`api_calls`), per tool call (`tool_calls`) and per file a tool call read or changed (`file_touches`). Git gives `commits` and `commit_files`. The app's error log gives `errors`. Meeting transcripts and the tasks made from them give `meetings`, `segments`, `tasks` and `task_refs`.

**Between runs the data is links.** The graph holds what connects one session's work to another's:

```
(:Session)-[:HAS_RUN]->(:Run)             a run is one human prompt and everything it set off
(:Run)-[:READ]->(:File)
(:Run)-[:EDITED {n, tool_calls}]->(:File)
(:Session)-[:MADE {rule, run_id, tool_call_id}]->(:Commit)
(:Commit)-[:CHANGED {status}]->(:File)
(:Error)-[:AT {line, function}]->(:File)
(:Error)-[:BLAMES]->(:Commit)
(:Session)-[:CONTINUES {via}]->(:Session)
(:Meeting)-[:SAID]->(:Segment)            a segment is one speaker's turn in a meeting
(:Task)-[:FROM]->(:Segment)               a task is made from one sentence, by hand
(:Run)-[:CITES]->(:Task)                  the prompt names the task id
(:Commit)-[:FOR]->(:Task)                 the commit message names the task id
```

Every node carries the key of its table row. Rows read from transcripts and from the error log carry the file and line of the raw record they came from, and commits carry their hash. So an answer can be traced back to the raw record.

### The rule that ties a commit to a session

Claude Code does not record which commit a session made. echtpy works it out from the transcript, with three rules tried in order, and stores the rule that fired on the `MADE` link:

1. `hash_in_output`: the commit's short hash is printed in the result of a shell call whose command contains `git commit`.
2. `commit_call_window`: the commit was written inside a `git commit` shell call. Both its commit time and its author time fall in the call.
3. `shell_call_window`: the same, for any shell call in the repo, if that gives exactly one session.

A commit that no rule ties to exactly one session stays untied. A rebase, an amend or a cherry-pick gives an older commit a new commit time and keeps its author time, so rules 2 and 3 do not hand it to the session that only rewrote it. Rule 3 is the weakest: a commit a person makes by hand while the agent's shell call is running in the repo is tied to that session. The rule's name is printed with every answer for that reason. In the demo all five commits made by sessions are tied by rule 2, because the agent committed with `-q`, and the first commit, made by the recording script before any session, is untied.

A `Claude-Session:` trailer in a commit message is not a fourth rule. It points at an earlier session in a chain of continued sessions, so it becomes `CONTINUES`.

### The error hook

`echtpy init` copies `echtpy_hook.py` (20 lines of code, standard library only) to the root of your project. Put `import echtpy_hook` at the app's entry point. Every uncaught error is then appended to `.echtpy-log/errors.jsonl` with its type, message, the frames inside the repo, and the git version that was running. The traceback still prints as before.

If a file in the traceback changed after the app started, the hook logs no version. The code that ran was the older one, the file on disk is newer, and `why` then says the version is not known instead of blaming a commit that did not run.

At ingest, echtpy runs `git blame` on the failing line **at the version that ran**, not at today's version. That is the `BLAMES` link. If the line has been rewritten since, `why` still explains the code that actually failed.

### What `why` promises

The commit, the session, and the prompts in that session up to the commit. The exact edit is best effort and is labelled `found` or `not found`.

The reason: a shell command does not say which files it writes. An agent that changes a file with `sed -i` or `cat >` leaves no record that names the file. So `echtpy init` asks the agent to use its edit tools. In a first recording of the demo, made before that line was added to `init`, the agent used only the shell, and every exact edit was `not found`.

### The history of a line

`why <file:line> --history` walks back through the earlier versions of one line. Each version comes with the commit that wrote it, the session that made the commit and the prompt behind it:

```
$ echtpy demo why tally/invoice.py:86 --history
Line 86 of tally/invoice.py: 1 earlier version
  now  writer.writerow([customer, currency, str(round_total(total, currency))])
  <- Commit cdca595  "Round totals per currency from a DECIMALS table"  2026-12-03 02:57 UTC
  <- Session 2053a070  2026-12-03, 1 prompt  (rule: commit_call_window)
  <- Prompt 1 of 1  "Totals must be rounded per currency. We bill in USD and EUR, both with 2 decimals. Keep a table o..."
  was  writer.writerow([customer, currency, f"{total:.2f}"])
  <- Commit b4cd328  "Add --csv flag to print customer,currency,total lines"  2026-12-03 02:56 UTC
  <- Session 20b8556b  2026-12-03, 2 prompts  (rule: commit_call_window)
  <- Prompt 2 of 2  "Add a --csv flag that prints customer,currency,total lines instead of the table. Test it and commit."
  new in b4cd328: it replaced nothing
```

Git does the walking: blame the line, read what the commit replaced, pick the replaced line most like it, blame that one, and repeat. The store gives each commit's session and prompt. The walk follows a rename, stops at a merge commit, stops when none of the replaced lines is at least half alike, and stops after 25 versions. Most lines have no earlier version at all: 92 to 97% of them on the real project measured before building.

### One step further back: the sentence in a meeting

Work for a client often starts as one sentence in a call. echtpy can keep that sentence and tie the work to it. No model reads the meeting and nothing is guessed: a person, or the agent, picks the sentence and names the task.

```
echtpy meetings add call.json                 # a transcript file, in the shape Superwhisper prints
echtpy ingest
echtpy meetings show mtg-2026                 # every turn, with the id to copy
echtpy tasks add --from seg_mtg-2026_1 "Round totals per currency"     # prints task_1a2b3c4d
```

Then name the task id in a prompt or in a commit message. After the next `ingest`, `why` walks past the prompt to the task and the sentence:

```
$ echtpy why err_00000000f1
Error err_00000000f1  KeyError: 'JPY'  2026-12-09 10:30 UTC
  at money.py:5 in round_total  (version f406d9f, clean tree)
  <- Commit f406d9f  "round totals"  2026-12-09 09:00 UTC
  <- Session 11111111  2026-12-09, 1 prompt  (rule: hash_in_output)
  <- Prompt 1 of 1  "round totals per currency, see task_1a2b3c4d"
  <- Task task_1a2b3c4d  "Round totals per currency"
  <- Meeting "Weekly call with the shop"  2026-12-01  [00:03] Dana: "We bill in dollars and euros, two decimals each."
     exact edit: found (Write, tool call toolu_14cb09a6523c50cab2594d1d, prompt 1)
```

`echtpy why task_1a2b3c4d` goes the other way: from the task to the prompts that cite it and the commits made for it. `echtpy tasks` lists every task with its sentence.

**This part is not in the demo.** The demo has no meeting, and the walk above is the invented project that `tests/test_why_tasks.py` builds and checks line by line, on both engines. It has not been run on a real meeting.

**What is kept from a transcript.** Only the meeting's id, title and time, and each speaker's turns. Attendees and their email addresses, the summary, private notes and word timings are dropped before anything is written (`tests/test_meetings.py` plants them and checks they are gone). The kept file sits in `.echtpy-log/meetings/`, which `echtpy init` git-ignores. Speaker names and what was said are still private: do not publish them.

## Which Relate store mode, and why

A **single-file store**, opened in embedded mode through the `relate-db` Python package: `.echtpy/links.rl`. The committed one for the demo is `demo/.echtpy/links.rl` (40 KB).

- **One file to ship.** A project's whole linked history is one file that a judge, a colleague or an agent can open with `relate query --database ... --read-only`. No server to start.
- **Rebuilt and swapped, never updated in place.** Relate allows no reader beside a writer on a single file. A full rebuild of the links is fast (0.37 s for 4,267 nodes and 12,664 relationships on the real project above), so ingest writes a new file aside and renames it over the old one. Readers always open read-only.
- **Persistent.** The file is committed for the demo, and `echtpy demo ingest` rebuilds it from the raw files beside it.

The tables are Parquet files and not one DuckDB file for the same kind of reason. DuckDB 2.0 refuses a reader while a writer has the file open. Parquet files have no such lock, so several agents can read while ingest runs.

## Commands

| Command | What it does |
|---|---|
| `echtpy ingest` | Rebuilds tables and links for the current project. Safe to re-run |
| `echtpy why <file:line \| commit \| error \| err_id \| task_id \| "text">` | Prints the walk, with ids. No model. `--json`, `--sql`, `--show-query`, and `--history` for a line |
| `echtpy init` | Adds a short block to the project's `CLAUDE.md` so the agent knows where the memory is, git-ignores the store, and copies the error hook |
| `echtpy meetings [add FILE \| show ID]` | Lists the meeting transcripts, adds one, or prints one turn by turn with its segment ids. `--json` |
| `echtpy tasks [add --from SEGMENT "title"]` | Lists tasks with their sentence, prompts and commits, or makes one from a sentence. `--json` |
| `echtpy ask "<question>"` | A small model loop with read-only tools over the store. Needs `ANTHROPIC_API_KEY` |
| `echtpy eval [questions.json]` | Grades the recorded runs of two toolsets and replays their queries. No key. `--live` runs them again |
| `echtpy gate PATH...` | Fails when files hold secrets or private data |
| `echtpy demo [command]` | Runs any of the above against the committed demo |

### Use it on your own project

```
uv tool install /path/to/this/clone     # puts echtpy on PATH
cd your-project
echtpy init                             # CLAUDE.md block, .gitignore, echtpy_hook.py
echtpy ingest
echtpy why some/file.py:42
```

Your project's store holds your real Claude Code history. `echtpy init` git-ignores it. Keep it that way: see the privacy section below.

## `ask` and `eval`: what the graph adds, measured

`echtpy ask "<question>"` is a small model loop on Claude Opus 5.5. It has four tools: `describe` (what can be queried), `sql` (one read-only DuckDB `SELECT` over the tables), `cypher` (one read-only query over the graph) and `submit_answer`. A result holds at most 50 rows and 4,000 characters, and a run at most 8 steps. Each query tool runs its engine in a process of its own, which `ask` stops after 10 seconds or when it holds too much memory: over 1 GB for Cypher, over 1.5 GB for SQL. Every step is appended to a raw record, `.echtpy-log/asks/<run>.jsonl`, as it happens, and ingest folds those records into four tables: `ask_runs`, `ask_traces`, `ask_api_calls`, `ask_tool_calls`. The loop's tools cannot see those tables, so one run can never read another run's answer.

`echtpy eval` asks the same questions with two toolsets and compares them:

- **graph-first**: `describe`, `cypher`, `sql`. Its system prompt tells the model to start with the graph.
- **log-only**: `describe`, `sql`. The control: the tables alone.

Each of the 16 questions in `demo/questions.json` carries the SQL that knows its answer and the SQL for every other value of the same kind. Grading is plain code: an answer is right when its text names every true value in full and none of the others. No model judges, and grades are worked out from the store again every time `eval` runs.

### The result: on this demo, the graph gave the model no gain

One live run on Claude Opus 5.5, recorded on 2026-12-03 from 04:35 to 04:42 UTC. One run per question and toolset.

| | graph-first | log-only |
|---|---|---|
| Correct | 15 of 16 | 15 of 16 |
| Mean steps per question | 3.6 | 4.1 |
| Mean tool calls | 4.1 | 4.3 |
| Queries run | 33 (11 Cypher, 22 SQL) | 37 (all SQL) |
| Mean time per question | 11.8 s | 14.4 s |
| Tokens in / out | 158,005 / 8,832 | 161,365 / 9,268 |
| Estimated cost | $0.4948 | $0.4735 |

| Kind of question | graph-first | log-only |
|---|---|---|
| One hop (4) | 4 of 4 | 4 of 4 |
| Several hops (7) | 6 of 7 | 6 of 7 |
| Count (3) | 3 of 3 | 3 of 3 |
| Text (2) | 2 of 2 | 2 of 2 |

How to read it:

- **No gain in accuracy.** Both toolsets got 15 of 16, and both missed the same question in the same way.
- **No gain in cost.** Graph-first ran 4 fewer queries and took half a step less per question, and still cost 4.5% more. Its `describe` also lists the graph, so every later request in a run is longer.
- **The model preferred SQL even when told to start with the graph.** Opus used Cypher in 8 of its 16 graph-first runs. On the question the graph was built for, from an error to the prompt behind the failing line (q05), it used SQL alone with both toolsets, and got it right both times. In a rehearsal on Sonnet 5.5, before the system prompt told the model to start with the graph, the model with both tools ran 14 queries and every one was SQL.
- **Where Cypher was used, it sometimes saved steps.** Of the 8 runs that used it, 3 took fewer steps than log-only on the same question (q02: 3 against 6; q09: 4 against 5; q12: 3 against 4), 4 took the same, and 1 took more. With one run per question, a difference of one step is noise.
- **So the graph is not why the model can answer.** On a store this small, the tables answer everything. That matches what was measured before building (see Limits). The graph earns its place in `why`: the answer is a path, the query reads like the question, and the links are one file to ship.

What else the run showed:

- **One question is badly worded.** q08 asks which prompts changed a file "with an edit tool". The stored answer counts the Write that created the file. Both toolsets counted only Edit calls and named two of the three prompts. It stays as recorded.
- **The grades hold up when read.** The agent that built echtpy read all 32 answers beside the stored truth, outside the grading code. The grade agrees with that reading in 32 of 32. No person has checked them yet.
- **Two tool calls failed, and the model recovered from both**: a SQL query that named a missing column, and a Cypher `sum()` over a list.
- **Cost of the whole run:** 32 runs, 124 model requests, none failed or retried, $0.97 estimated from token counts at list prices. Prompt caching is on: 206,296 of the 319,370 input tokens were cache reads.

Limits of this evaluation: one small store, 16 questions written by the builder, one model, and one run per question and toolset.

### Check it yourself, with no key

`uv run echtpy demo eval` grades the recorded runs again and re-runs every recorded query against the committed store. Of 70 queries, 68 give the same rows, and the 2 that failed when they were recorded fail with the same error. Rows are compared in any order, because DuckDB does not fix the order of a query that has no `ORDER BY`.

Every step of every run is in the tables. The `replay` view gives each recorded query as a command to paste:

```
cd demo
duckdb -init .echtpy/views.sql -c "SELECT question_id, toolset, total_iterations, tool_call_count, estimated_cost_usd FROM ask_runs ORDER BY 1, 2"
duckdb -init .echtpy/views.sql -c "SELECT command FROM replay JOIN ask_runs USING (run_id) WHERE question_id = 'q09'"
```

To run it live again: `ANTHROPIC_API_KEY=... uv run echtpy demo eval --live`. It takes about 7 minutes and about a dollar, and `--max-usd` (default 10) stops it. New runs are added to the record, and `eval` grades the latest run of each question and toolset.

## The demo, and how it was recorded

The demo is a small invoice-totals app, `tally`, that Claude Code (version 2.1.334, model Opus 5.5) built in a clean container: a fresh Debian image, a new user, an empty Claude Code configuration directory, and no access to this machine's files.

`demo/record/session.sh` is the whole script. It plays five prompts in four sessions:

1. Build the app. Then, in the same session, add a `--csv` flag.
2. Round totals per currency from a table of decimals. "A currency that is not in the table is an error: never guess its decimals."
3. New invoices arrive with yen in them. The script runs the app, it fails, and the error hook logs it. The next session is told to ask echtpy where the failing line came from, and then to fix it. The agent ran `echtpy why error` itself and quoted the prompt from session 2 before it changed anything.
4. Add a `--currency` option.

What is committed under `demo/`:

| Path | What |
|---|---|
| `app.bundle` | The app's git history, 6 commits. `echtpy demo` unpacks it into `demo-app/` |
| `transcripts/` | The four Claude Code session transcripts |
| `.echtpy-log/errors.jsonl` | The 3 errors the hook logged |
| `.echtpy-log/asks/` | The raw record of every `ask` run of the evaluation |
| `.echtpy/` | The store built from all of the above: tables and `links.rl` |
| `questions.json` | The evaluation's questions, with the SQL that knows each answer |
| `record/` | The container file and scripts that record it again |

**What the published transcripts leave out.** User and assistant records are published whole: 134 records. Records of every other type (285 of them) are published as an outline: their type, ids, time and working directory, without their content. That content is Claude Code's own system prompt, its tool list and a copy of each request. It is not this project's to republish, and it is most of the bytes: 727,418 left out, 535,434 published. echtpy reads only the outline of those records, to time each request and to bound each session. A store built from the published transcripts has the same rows, in every column of every table, as one built from the full ones. `demo/recorded.json` holds the counts.

`demo/record/record.sh` records a new demo from nothing. It needs Docker and a model key and spends about a dollar. A new recording has new commit hashes and session ids, so the questions and the numbers in this README belong to the recording that is committed.

## Privacy, and the gate

Real Claude Code history cannot be published. Besides secrets that pass through a session, every transcript carries the user's own instruction files. So:

- A project's store and log are git-ignored by `echtpy init`.
- The only history in this repository is the demo, recorded under a clean configuration.
- `echtpy gate` reads everything that would be published and fails on what should not be there.

The gate reads text files, every cell of every Parquet file, every property in a Relate file, every object in a git bundle (commit messages, file contents, file names), and the raw bytes of anything else. Its rules:

| Rule | Finds |
|---|---|
| `secret` | Strings shaped like keys and tokens: API keys, private key blocks, passwords inside URLs, bearer tokens |
| `exact-secret` | Any 20 consecutive characters of a secret you name by environment variable (default `ANTHROPIC_API_KEY`). The gate refuses to run when that variable is unset |
| `home-path` | Paths under a home directory |
| `email` | Email addresses, other than the few the demo uses |
| `private-word` | Words from a list you give it |
| `unscannable` | Files it cannot read as text or as one of the formats above |

A finding names the file, the place in it and the rule. For a secret it shows the kind and the length, never a character of it, so the gate's own output is safe to paste into a log.

Before it was trusted, the gate was shown to fail: a key-shaped string planted in a transcript, a Parquet cell, a graph property and a bundled commit is found in each (`tests/test_gate.py`, `tests/test_committed_demo.py`). The committed demo passes with the real model key as the value to hunt for.

On the committed demo the gate reads 68 files: 1,039 lines of text, 8,393 Parquet cells, 237 graph values and 42 git objects. It finds nothing. Run it yourself with any stand-in secret: `ECHTPY_CHECK=any-value-of-20-characters-or-more uv run echtpy gate demo --secret-env ECHTPY_CHECK`.

## Limits

Said plainly, because they decide whether this is useful to you.

- **The case for the graph is not speed or reach.** On `why`, SQL over the tables gives the same answers as Cypher over the graph (`--sql` shows it, and `tests/test_why_parity.py` checks it), in about the same time. Three deeper walks were measured on a real project before building and none held up: the subagent tree is one level deep for 96% of subagents, sessions linked through shared files are unrelated past one step, and 92 to 97% of lines have no earlier version to walk back to. The case for the graph is the path as the answer, one file to ship, and a query that reads like the question.
- **Not every commit is tied to a session.** On the real private project above, 227 commits were made since its first recorded session, and 212 of them (93.4%) are tied to exactly one session: 116 by rule 1, 86 by rule 2 and 10 by rule 3. The rest stay untied.
- **A directory beside the repo is a checkout of it only on evidence.** Git lists it as a worktree, or a session committed there and git printed a commit of this repo. A worktree that was removed and never committed in is not recognised, and its sessions are left out.
- **Lines that cannot be read are skipped, not repaired.** Ingest prints how many transcript lines it skipped. A session that is being written while ingest runs can show one, and the next ingest reads it.
- **The exact edit is best effort.** Files written by shell commands have no exact edit.
- **A commit that was amended or rebased away loses its session.** If the commit that wrote a failing line is rewritten after the error, `why error` says that the commit is no longer in the history and names no session.
- **Code that was never committed cannot be blamed.** If the failing file was new and not yet added when the app ran, `why` says so and names no commit. The hook's "uncommitted changes" flag does not count new files.
- **A re-raised error is logged with the frames of the outer error.** Only frames inside the repo are kept.
- **Meetings and tasks are tested, not demonstrated.** They run on an invented project in the tests. The demo has none, and no real meeting has been through them. Only the Superwhisper transcript shape is read. A segment id uses the first 8 characters of the meeting id, so two meetings that share those are refused.
- **A task is tied to work only by its id.** If the id is in neither the prompt nor the commit message, there is no link. Nothing reads the meeting to find tasks.
- **Python apps only** for the error hook. `why` for lines, commits and text works for any language.
- **Claude Code only.** The transcript format is Claude Code's, and it is not a documented, stable format. Tested with Claude Code 2.1.334.
- **The gate is a net, not a proof.** It does not find a secret that is split across lines, encoded or compressed inside a file it reads as text. It matches key shapes at the start of a word.
- **`ask` is a small loop, not a product.** Eight steps at most, 50 rows and 4,000 characters per result. The memory of a query's process is read ten times a second, so a query that grows fast passes its cap by a few hundred MB before it is stopped.
- **One demo, one small app.** The evaluation's numbers come from 4 sessions and 6 commits. They show how the tools behave, not how they scale.
- **Cost columns are estimates** from list prices on 2026-12-02.

## What existed before this project

The rules ask for this, and so it is here and in the submission text.

Before echtpy I built a private system called echt, started on 2026-08-24. It is not public. echtpy shares ideas with it and no code: every file in this repository was written from 2026-12-02 on. The agent that wrote echtpy's code was barred from reading echt's repository and worked from written notes about echt's design.

| | echt (private, from 2026-08-24) | echtpy (this repository, from 2026-12-02) |
|---|---|---|
| Language | Rust | Python |
| How history comes in | Claude Code hooks send events to a server as they happen | Reads Claude Code's transcript files, git and an error log after the fact. No hooks into Claude Code, no server |
| Raw record | Object storage is the source of truth | The files stay where they already are |
| Derived store | An embedded SurrealDB index | Parquet tables read with DuckDB, and a Relate graph |
| Commit to session | A `Claude-Session:` commit trailer, and the git version before and after each tool call | Worked out from transcript timing with the three rules above |
| Walk from a commit to its prompt | Yes | Yes |
| Walk from an app error to its prompt | No. Crash events are stored, with no walk from one to a line, a commit and a prompt | Yes: the error hook, `git blame` at the version that ran, `why error` |
| A model loop and an evaluation over the store | A reader with its own evaluation | `ask` and `eval`, written new, with two toolsets, plain-code grading and replay |
| Relate, DuckDB | Not used | Both |
| Privacy gate, the recorded demo | No | Yes |

Ideas that carried over: keep the raw record whole and rebuild everything else from it; link sessions, prompts, tool calls and commits; answer "why does this code exist" with ids that can be checked.

## AI use

echtpy was built with Claude Code. The main session ran on Claude Fable 5.2 and delegated most of the code to subagents on other Claude models, mainly Claude Opus 5.5. Each build step was checked by a separate agent told to break it, and by the test suite.

The transcripts of that build are real private history and are not in this repository, for the reasons in the privacy section. The transcripts that are here, in `demo/transcripts/`, are the demo's: Claude Code on Opus 5.5 building the small app. The raw records of `echtpy ask` on Opus 5.5 are in `demo/.echtpy-log/asks/`.

## Credits

- The four trace tables (`agent_runs`, `agent_traces`, `api_calls`, `tool_calls`) follow the schema of [`early-signal-tech/duckdb-analytics-agent`](https://github.com/early-signal-tech/duckdb-analytics-agent) by Hoyt Emerson (MIT licence), described in his article "Building your first agent loop on DuckDB". The shape of the `ask` loop, with read-only tools, a cap on steps and every step written as rows, follows the same article. echtpy adds the columns that tie a row to a session, an agent, a working directory and a raw record.
- "The bitter lesson for agent memory" (hatchery.build, 2026-12-02) argued for keeping the raw log whole and letting the agent query it.
- [Relate](https://github.com/relatedb/relate) and [DuckDB](https://duckdb.org).

## Development

```
mise install          # uv 0.13.11, the Relate command line 1.5.0, the DuckDB command line 2.0.0
uv sync
uv run pytest -q      # no key needed
```

### Tested from a fresh clone

On 2026-12-03 the repository was cloned into two clean Linux containers and run with no model key.

| Container | What ran | Result |
|---|---|---|
| Debian trixie on arm64, with only git and uv installed | `uv run echtpy demo`, `demo eval`, `demo why` | All correct. The first answer came 6 s after the clone, with the download of Python and the packages in that time |
| The Codespaces base image (`mcr.microsoft.com/devcontainers/base:debian`) on amd64, under emulation | The Codespaces setup script, every command under "Try it", `demo ingest`, the `relate` and `duckdb` command lines on the committed store, and the whole test suite | All correct. Setup took 23 s, `echtpy demo` 1.5 s, and 446 tests passed |

It has not been run in a real GitHub Codespace: that needs the repository on GitHub. On a Mac the suite has 448 tests, because two hook tests also run under an older Python when one is installed.

Python 3.13, `relate-db` 1.5.0 (the Relate command line is pinned to the same version: an older one cannot read a newer store), DuckDB 2.x. `PLAN.md` is the design and what was measured before building.
