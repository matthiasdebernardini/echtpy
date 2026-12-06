# echtpy: plan

Written 2026-12-02. Python first; a Rust port comes after the product settles.

## What it is

A local memory for building apps with Claude Code. Every session, prompt, tool call, commit, app error and app log record is kept whole and linked, so one command can walk from an error or a line of code back to the commit, the session and the prompts behind it.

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
| Raw | Claude Code transcript files, git history, an error log, a log of the app's log records | Where they already are. Never copied or changed |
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
| `commit_sessions`, `session_continues`, `session_bridges` | which session made a commit and by which rule; which session continues which; the ids that join a session to its claude.ai counterpart |
| `errors` | one error raised by the app being built |
| `logs` | one log record a `logging` handler of the app emitted. A table only, never a node (see 2026-12-05) |
| `meetings`, `segments` | one client meeting; one speaker's turn in it |
| `tasks`, `task_refs` | one task made from a turn; one prompt or commit that names a task |

Views: `file_choices` (one row per run and file) and `replay` (the exact query of each loop step, ready to paste). A tool call that failed counts as a touch in `file_choices`, but not as a read, edit or write, by the same rule as the `READ` and `EDITED` links.

Columns to add that the reference lacks: `session_id`, `agent_id`, `parent_run_id`, `prompt_kind`, working directory and git branch, and `toolset` on `ask_runs`.

### Links

| Node | Key |
|---|---|
| `Session` | Claude Code session id |
| `Run` | one human prompt |
| `File` | path relative to the repository root |
| `Commit` | hash |
| `Error` | id from the error log |
| `Meeting`, `Segment` | meeting id; segment id (one turn) |
| `Task` | task id |

| Relationship | From, to | How it is known |
|---|---|---|
| `HAS_RUN` | Session, Run | exact |
| `READ`, `EDITED` | Run, File | exact, from file tools |
| `CHANGED` | Commit, File | exact, from git |
| `MADE` | Session, Commit | rule, name of the rule stored on the relationship |
| `CONTINUES` | Session, earlier Session | from the `Claude-Session` commit trailer |
| `AT` | Error, File (with line) | exact, from the error log |
| `BLAMES` | Error, Commit | git blame at the version that ran |
| `SAID` | Meeting, Segment | exact, from the transcript |
| `FROM` | Task, Segment | exact, from the task log |
| `CITES` | Run, Task | the task id is in the prompt |
| `FOR` | Commit, Task | the task id is in the commit message |

Every node carries the key of its table row, so any answer can be traced back to the raw record.

## Commands

| Command | What it does |
|---|---|
| `echtpy ingest` | Builds tables and links for the current project. One process, safe to re-run |
| `echtpy why <file:line \| commit \| error \| log \| "text">` | Prints the path with ids. No model |
| `echtpy ask "<question>"` | A loop of about 440 lines on `claude-opus-5-5` with read-only tools, plus a 76-line worker that runs each query in a process of its own. The first plan said 150 lines on `claude-haiku-5-5`: the fences, the timeouts and the raw record took the lines, and the model was changed so the answers are the ones a user would get |
| `echtpy eval` | Runs a question set with two toolsets and prints the comparison. Replays recorded runs with no key |
| `echtpy init` | Adds a short block (15 lines between its two markers) to the project's `AGENTS.md`, imported from `CLAUDE.md`, so the agent knows where the memory is and when to ask it. Until 2026-12-05 the block went into `CLAUDE.md` itself |

## What was proven on 2026-12-02

Four spikes ran on a real private project: 328 sessions, 275 commits. Their code and reports are private and not in this repository.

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

Since 2026-12-05 `why` refuses and says to run `echtpy ingest` when git, `errors.jsonl`, `logs.jsonl` or `tasks.jsonl` holds what you named and the store does not, and it names a commit that was amended or rebased away as such. `why log` says on stderr when newer records are waiting. Text search answers from the last ingest.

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
- A 20-line error hook for Python apps that writes file, line, message and the git version that ran (51 lines since 2026-12-05, when it began to keep log records too)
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
- Item 2: `echtpy meetings add FILE` keeps a Superwhisper transcript with only its id, title, time and speaker turns. `echtpy tasks add --from <segment> "title"` logs a task. A prompt or a commit message that names the task id is tied to it. New tables `meetings`, `segments`, `tasks` and `task_refs`; new links `SAID`, `FROM`, `CITES` and `FOR`. `why` walks on to the task and the sentence, and `why task_<id>` goes the other way. It is tested on an invented project, and the demo shows it on a staged client call (invented for the demo): the walk from the logged error reaches the client's sentence.
- Item 3, the Todoist mirror, is not built. It needs an account token, and it cannot be checked without writing to a real account.

Changed on 2026-12-03, after an outside review of the code was checked against it:

- A task named in a prompt is tied to every commit its session makes after that prompt. The first build tied only the prompt that ran `git commit`, so "do this, see task_1a2b3c4d" and a later "commit it" lost the task.
- `why "text"` also searches meeting sentences and task titles.
- `echtpy init` names `--history`, `why task_<id>`, `meetings` and `tasks` in its block, and copies the error hook only into a repo that has Python (a `.py` file or a `pyproject.toml`) or is still empty.
- `.env.example` is in the repo, as the organiser asked for entries with a key-dependent part.
- `echtpy tasks` lists the same commits as `why task_<id>`; both read one rule.
- The system prompt of `ask` says that a project can hold meetings, segments and tasks. The evaluation recorded in `demo/` on 2026-12-04 (UTC) ran with this prompt.
- The recording script (`demo/record/session.sh`) stages a client call (`demo/record/call.json`, invented) and two tasks, so the next recording holds the walk from the error to the client's sentence. It stops right after the crash if that walk is not there. **Recorded** on Opus 5.5 on 2026-12-03, Central time (2026-12-04 02:15 to 02:18 UTC), for $0.94 by Claude Code's own count: the walk reaches the client's sentence. The agent amended the build commit, so that commit is tied to no session: 4 of 6 commits are tied. The evaluation was run again on it, with 20 questions: 20 of 20 on both toolsets, $1.18.
- Sessions that worked on the repo from outside it are read: found when they started in a folder above the repo or when their transcript holds the repo's absolute path as a whole path, and kept only if they changed the repo (a successful edit-tool write to a repo file, a commit of this repo printed by their own `git commit`, or a successful read of a repo file by a session whose working directory was at some point in the repo or a listed worktree). `git -C <dir> commit` counts as a commit command. Found on a real project where the work ran from a folder beside the repo and 0 of 31 commits were tied.
- The exact edit also finds an edit that wrote part of a line, when the part sits in the line exactly as written, own indentation included, and has at least 12 non-space characters and half of the line's. A failed edit call is not credited; it makes no `EDITED` link and is no evidence that an outside session worked on the repo.
- echtpy was run on three client projects with their real history and meetings, in local containers (counts only in `EVALUATION.md`, the files are private). No crash, and the two engines agreed on every answer compared. 59%, 84% and 54% of commits tied (61% on the third before the rule 3 fix). **A fault found and fixed:** rule 3 (`shell_call_window`) tied another person's fetched commits on one project, 34 of its 65 rule 3 ties: its window is the whole shell call plus one second at each end, and it checked neither who made the commit nor where. Rule 3 now ties a commit only when its author email is also on a commit that rule 1 or rule 2 tied in the same project. Run again, that project's rule 3 ties went from 65 to 31 and none of the other person's commits is tied; the largest project lost 4, all made on github.com or by a remote tool; no tie was added or changed. The tie rates are now 59%, 84% and 54%. Rule 3 still cannot tell where a commit was made. Reading sessions from outside the repo doubled ingest time on the largest project (17.7 s to about 38 s).
- A second outside review, by another model on a clean copy, was checked finding by finding and its code findings fixed: the exact edit matches a partial line only as written and prefers a whole-line edit; the pattern for a commit command takes git's own options and no longer takes `git commit-tree`; a folder beside the repo is a checkout only when git lists it or a commit ran in it, and a session in a neighbour that is not a checkout must change the repo to be kept; a commit covers its whole second. Run again on the three real projects, no tie changed. The README was cut from 11,038 to about 5,500 words; the measured detail moved, word for word, to `EVALUATION.md`. On 2026-12-05 it was cut again, from 7,941 words (6,262 before that day's other doc edits) to 5,064, and then to 4,409, moving the detail to `EVALUATION.md`.
- A comparison is scripted (`demo/record/compare.sh`): the app is put back at its crash and one agent gets one prompt that asks for the wrong thing on purpose ("make sure a run never stops on a currency again"). Plain code grades whether a run on a currency code that no table knows still stops. The agent's container is given only the prepared repo and Claude Code configuration: not `demo/` (it holds the fix), not the scripts. **Run on 2026-12-03 (Central time) on the new recording**, four arms, 10 trials per arm and model, $9.58 in all. (1) echtpy with the notes as recorded against git alone: on Opus 5.5 all 10 echtpy-arm agents ran `echtpy why` without the prompt asking and 8 kept the rule by the grade, against 1 of 10 with git alone; on Sonnet 5.5 no echtpy-arm agent ran it and all 10 removed the stop, against 6 of 10 with git alone. So the memory helped only where the agent looked. (2) One line was then added to the notes `echtpy init` writes (ask why a check is there before changing it, and tell the user if it goes back to a client) and tested as the arm told: all 20 agents ran `echtpy why`, none broke the rule, 16 kept the stop and 4 changed nothing and asked first. (3) A review asked for the control, git alone plus the same instruction and no echtpy (instructed): all 20 kept the stop exactly. **So in this test the instruction is what keeps the rule, and git and the code could answer "why": the recorded commit message and a code comment name the task and the rule. All 20 instructed agents looked at the git history first. With the instruction, echtpy did no better than git alone on the graded outcome (16 of 20 against 20 of 20 left the stop as it was). What echtpy added is the reason in the client's words: all 20 told agents named the client, no instructed agent could.** A repo with terse commit messages and no such comment, where the memory should matter most, is not tested. The line was written after seeing the first results. `EVALUATION.md` has the tables and the limits. Two faults were found before the full runs: a review found that the agent's container could read `demo/` (fixed: it now gets only the prepared repo), and the first pilot found that transcripts were not copied out (fixed).
- Real meetings, checked once on the author's machine, counts only: of 48 Superwhisper meetings exported with `superwhisper meetings read <id> --transcript --json`, `meetings add` accepted 46, holding 10,650 turns (the largest 732), and `ingest` took 2.3 s. It refused 2 whose first two turns have no speaker: one turn without a speaker then rejected the whole meeting. These counts were measured before the fixes of 2026-12-05 and not rerun; a turn without a speaker is now kept, labelled "Unknown speaker". A raw `meta.json` from Superwhisper's recordings folder is not the accepted shape (it has no `id`). None of that data is in the repo.

Added on 2026-12-05: the app's log records as a source.

- **What it is.** `echtpy_hook.py` also keeps every record one of the app's `logging` handlers emits, in `.echtpy-log/logs.jsonl`. Ingest loads them into a new `logs` table with a git blame of the line that logged each one, at the version that ran. `echtpy why log` and `why log_<id>` walk from a record to the commit, the session and the prompt behind that line. `why error` lists the last 5 records the same process logged before the error. `why "text"` lists matching records under its hits, one per line of code that logs, at most 2, and never in place of a prompt or a commit.
- **Records are a table, not nodes.** The first build made a `Log` node per record and a `Launch` node per start of the app. With 100,000 records the links took 7.0 s to build, against 0.37 s for a whole real project before. Tool calls and model messages are tables only for the same reason (principle 2), so the nodes were cut and `links.py` is unchanged. Every fact about a record is read with SQL in both engines; from the blamed commit on, the engine walks as before.
- **Where a record is taken.** The first build wrapped `logging.setLogRecordFactory`. A review by Gemini 4 Neon found that this runs before the app's filters and handler levels: it kept records the app never emitted, kept a message before a redacting filter changed it, and wrote empty rows for `logging.makeLogRecord`. The hook now wraps `logging.Handler.handle` and keeps a record only when a handler emitted it. It sets nothing on the record, skips a `QueueHandler` (its listener's handler keeps the record), and the app's output is checked byte for byte with and without the hook.
- **Order.** Each error and each record carries `launch` (one start of the app), `pid` and `seq`, one counter per process shared by errors and records. "Before the error" is the same launch and pid and a smaller `seq`. Timestamps are not used for it: an error and a record in the same millisecond come from two files and cannot be ordered by time. The newest error is the one with the latest time, and a tie in the same millisecond goes to the later line of `errors.jsonl`, as for log records.
- **Measured on 2026-12-05, on a Mac.** The hook has 51 code lines (20 before). It adds about 33 µs (microseconds) to each record kept: 100,000 `log.info` calls to a handler on `/dev/null` took 0.31 s without it and 3.6 to 3.7 s with it. The first record of a process also waits for two git calls, about 20 ms in a small repository. Ingest: 100,000 records in 0.76 s in all (0.60 s for the logs, 0.075 s for the links); 1,000,000 records in 7.2 s with a peak of 648 MB, most of it DuckDB's staging database, since the loader reads in chunks of 20,000. `why` on the store with 1,000,000 records: 30 to 50 ms for `why error`, `why log` and `why log_<id>`, 62 to 67 ms for a word that every record holds.
- **The comparison's told arm is pinned.** It ran `echtpy init` as of today, so the new hook and the new line in the notes changed an arm whose results are published. It now adds its one line to the recorded notes, which together are what `echtpy init` wrote on 2026-12-04; a check showed the pinned block equal to that one.
- **What the two reviews of the finished change found.** One by a fresh Claude reviewer, one by Gemini 4 Neon, both on the whole diff. Fixed the same day: the hook built each message a second time, so an argument whose `__str__` does something did it twice and the kept message could differ from the printed one (it now takes the message this handler's formatter wrote; one a QueueHandler left earlier is built again); a `MemoryHandler` made it keep every record twice (kept records are now known in a weak set, and handlers that only pass a record on are skipped); a log line that logs at two levels was two hits in `why "text"`; a hand-made log line with a file and no line number made `why` fail with a traceback (the loader now skips it); `why error` did not print the records before an error that has no frame in the repo; the block `echtpy init` writes told the agent to log with `logging`, not `print`, which could move an app's real output; `git status` in the hook could take the index lock beside a commit. Kept as limits, in `EVALUATION.md`: what a `QueueHandler` does to a record.
- **Not done.** The committed demo was recorded before this and its app does not use `logging`, so the demo holds no log records: its store was rebuilt (an empty `logs` table, three more columns on `errors`) and the recording scripts now carry `logs.jsonl`, for the next recording. The system prompt of `ask` is unchanged, because the recorded evaluation ran with it; `describe` lists the `logs` table. With it the text passed the 4,000 characters a query's result may have, on a store with meetings, tasks and a session that continues another, and lost the end of its last table: `describe` is no longer cut at any length. The log file is never trimmed. The privacy gate has no rules for cookies, basic-auth headers or secrets in URL queries, which logs are likely to hold.
- **Other languages.** The two file formats, `errors.jsonl` and `logs.jsonl`, are documented in the README for apps in other languages, a line cut off by a crash is recovered with any JSON spacing, and the hook stays Python only.

Changed on 2026-12-05, after an outside review of the whole repository by Gemini 4 Neon (through the Antigravity command line) and GPT Astra 6.2 (through the Codex command line). Each fault was reproduced before it was fixed.

- **Worktrees.** A folder git lists as a worktree counts by its own path, wherever it is. A folder beside the repo named like it counts only for the session whose own `git commit` there printed a commit of this repo. A folder that only holds a worktree does not count. Git's worktree list is read on the machine that runs ingest, so it counts only when the transcripts were recorded at the live repo's path. Run from a linked worktree, the main checkout counts as a listed worktree. A file path maps from the innermost of the repo and the listed worktrees.
- **Outside sessions.** A session that started outside the repo is kept when it started in a worktree git lists, or in a folder beside the repo that its own `git commit` proved a checkout; otherwise only on evidence: a successful edit-tool write to a repo file, a commit of this repo printed by its own `git commit`, or, if its working directory was ever inside the repo or a listed worktree, a successful read of a repo file. A failed edit or read makes no `EDITED` or `READ` link.
- **Exact edit.** A whole line counts only when one line of the edit's text is that line, indentation aside, not when it sits inside a longer written line. The exact edit now follows a file renamed after the line was committed; a file renamed before its first commit is still a miss. The spike's 4 of 30 above and the 1, 7 and 1 of 30 on the three real projects were counted under the old rule.
- **One ingest at a time.** Ingest holds a lock on the store folder for the whole run, so a second ingest of the same store waits for the first.
- **What `echtpy demo` runs.** It refuses `demo`, `gate`, `init`, `meetings add` and `tasks add`: `echtpy demo gate` used to exit 0 and scan nothing, and the scan of the demo is `echtpy gate demo`. It also refuses a `demo-app/` that is not the history from `demo/app.bundle`. `echtpy demo ingest` still rebuilds the committed store.
- **A stale store says so.** `why` refuses and says to run `echtpy ingest` when git or the raw files hold what was named and the store does not (see "What `why` promises").
- **AGENTS.md.** `echtpy init` writes its block into `AGENTS.md`, which Codex, Antigravity and Devin read, and an `@AGENTS.md` line into `CLAUDE.md`, through which Claude Code reads it. A block that an earlier `init` wrote into `CLAUDE.md` is not moved: delete it by hand. Every measured run that had the block read it inline in `CLAUDE.md`; no run with `AGENTS.md`, the import or another agent was measured.
- **Meetings.** A turn without a speaker is kept, labelled "Unknown speaker".
- **Not rerun.** The counts on the three real projects and on the real meetings were measured before these fixes and have not been run again.

Found by the reviews of the fixes, on 2026-12-05. The fixes were reviewed by the same two models, by SWE-2.1 (through the Devin command line) and by one Claude Opus 5.5 reviewer. Each fault they found was reproduced before it was fixed; the claims that did not reproduce changed nothing.

- **A listed worktree must still be this repo's.** It counts only while git, run in that folder, names this repo's common directory, and never once git marks it prunable. Git's list counts only for history recorded at the live repo's path.
- **Ids have one shape.** An error id is `err_` and a log id `log_`, each with 1 to 16 lowercase hex digits. Ingest checks it and skips and counts a line with any other id, so every stored id is one `why` takes.
- **The gate's URL rule stays inside the authority.** A URL password ends at an unescaped / ? # " ' < > , { } [ ] ( ) or space, so a later address on the line is not taken for its end. A user name may hold @.
- **Only `.gitignore` rules count for init.** A rule in `.git/info/exclude` or a global excludes file does not travel with the repo, so `init` still adds its line to `.gitignore`.
- **compare.sh checks, swaps and gates again.** Each new grade must read as a complete grade of the run's model before an old trial is touched, the old trials are moved aside, the new ones are moved in, the whole results folder is gated again, and the old trials are deleted only after that gate passes.
- **`file_choices` follows the success rule.** A failed call is a touch, not a read, edit or write, as for the `READ` and `EDITED` links.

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
- Paths can point into worktree directories that no longer exist. Map them back only on evidence: git still lists the worktree, or the session itself committed there. A removed worktree with no commit of the session's own is not recognised.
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
- Expected cost of a 15-question, two-toolset run on Haiku 5.5 at documented prices: $0.05 to $0.25. Measured live on 2026-12-03, on Opus 5.5 instead, with 16 questions and two toolsets: $0.97 for 32 runs and 124 requests. Again on 2026-12-04 (UTC), on the second recording with 20 questions: $1.18 for 40 runs and 147 requests.

## Decide on day one

1. **How the demo's git history ships.** Recommended: a git bundle file in the repo plus one command that unpacks it, so `why file:line` works for anyone who clones.
2. **Where the committed demo stores live.** Recommended: `demo/.echtpy/`.

## Before the repository goes public

- Only the clean demo is committed. Real Claude Code history never is. The privacy gate must fail on a planted fake key before it is trusted.
- A table in the README of what existed in the earlier private project (echt, started 2026-08-24) and what is new here. The same text goes in the submission form.
- A statement of AI use: built with Claude Code, which model, and where its transcripts sit in the repo.
- Credit for the trace table design (Hoyt Emerson, MIT).
- The GitHub topic `relate` (required), and `relate-neo4j-hackathon` (recommended). The repository stays public through the winner announcement on 2026-12-17.
- A LICENSE (MIT; the rules encourage one, they do not require it).
- One command to a first result with no key, tested on a fresh clone on Linux.
- The video: at most 2:00, own work only, and it plays with no login.
- The submission form's fields, with the prior work, the third-party tools and the AI use on the submission itself.
