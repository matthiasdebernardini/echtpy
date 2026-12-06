# echtpy

Your app stops on a check. Before anyone removes it, `echtpy why error` shows the commit that wrote the failing line, the Claude Code session and prompt tied to that commit and, when the work came from a client call, the sentence the client said.

echtpy is a local memory for building apps with Claude Code. It keeps every session, prompt, tool call, commit, app error and app log record of a project whole, in Parquet tables and one Relate graph file, and walks them with no model.

```
$ echtpy demo
The demo app raised the error below. echtpy traces it back through the commit, the session and the prompt to the task and the client's sentence behind it.

Error err_c2e5bb4129  InvoiceError: invoice 0: unknown currency 'JPY' (known: EUR, USD)  2026-12-04 02:17 UTC
  at tally/invoice.py:25 in currency_decimals  (version 4a4f7e9, clean tree)
  <- Commit 4a4f7e9  "Round totals per currency from a decimals table (task_59ee4c9e)"  2026-12-04 02:17 UTC
  <- Session 895b3fa1  2026-12-04, 1 prompt  (rule: commit_call_window)
  <- Prompt 1 of 1  "Totals must be rounded per currency. This is task_59ee4c9e from the kickoff call. We bill in USD ..."
  <- Task task_59ee4c9e  "Round totals per currency, never guess decimals"
  <- Meeting "Kickoff call with the shop"  2026-12-01  [00:23] Dana: "Dollars and euros, two decimals each. Any other currency: stop, never guess its decimals."
     exact edit: found (Edit, tool call toolu_01GJn45EFwesaT1VKsTF9NPk, prompt 1)
  …
```

(the first 10 of 21 lines)

The call is staged: it was written for the demo, and Dana and Sam are invented. The app, its commits, its sessions and its error come from a recording of Claude Code building the app from scripted prompts.

No model runs in that path. It is parsing, `git blame`, and a few queries over a Relate graph and the tables beside it. The tables alone give the same answers (`--sql`). On this demo the graph did not help a model answer better: see [What was measured](#what-was-measured).

This is an entry for the Relate by Neo4j Hackathon (December 2026). The measured results are in [EVALUATION.md](EVALUATION.md).

## Try it: one command, no key

You need `git` and [`uv`](https://docs.astral.sh/uv/). Clone this repository, then:

```
uv run echtpy demo
```

The first run unpacks the demo app's git history from `demo/app.bundle` into `demo-app/` (git ignores it), so `git blame` has something to read. Then it prints the walk shown above, from the store committed in `demo/.echtpy/`. `echtpy demo` refuses a `demo-app/` that is not the bundle's history, such as an old one after `demo/app.bundle` changes: delete it and run `echtpy demo` again.

Then walk the other way, from the task to everything made for it:

```
uv run echtpy demo why task_59ee4c9e
```

It goes from the client's sentence to both commits made for the task, with the session and the tying rule behind each. The second commit, `5e5844c`, the yen fix, came from another session.

The repository is set up for GitHub Codespaces: create a codespace on `main`, and its setup installs the pinned tools. That setup was tested in the Codespaces base image, not yet in a real Codespace.

The other commands to try without a key, and how to open the store with the Relate and DuckDB command lines, are in [Check it yourself, with no key](EVALUATION.md#check-it-yourself-with-no-key). Only `echtpy ask` and `echtpy eval --live` need a model key, and they cost money: see [Model key](#model-key).

## The graph, shown

The walk at the top of this page is a path through one Relate graph file, `.echtpy/links.rl`. Its nodes are `Session`, `Run`, `File`, `Commit`, `Error`, `Meeting`, `Segment` and `Task`, and its relationships are:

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

```mermaid
flowchart LR
  M["Meeting · Kickoff call with the shop"] -->|SAID| Q["Segment · Dana at 00:23"]
  T["Task · task_59ee4c9e"] -->|FROM| Q
  C["Commit · 4a4f7e9"] -->|FOR| T
  S["Session · 895b3fa1"] -.->|"MADE · commit_call_window"| C
  S -->|HAS_RUN| R["Run · Prompt 1 of 1"]
  R -->|CITES| T
  R -->|EDITED| F["File · tally/invoice.py"]
  C -->|CHANGED| F
  E["Error · err_c2e5bb4129"] -->|BLAMES| C
  E -->|"AT line 25"| F
```

The walk at the top, as a graph. Dotted: worked out from timing by a rule, whose name is stored on the edge. Solid: read from a record. `BLAMES` is `git blame` at the version that ran, `AT` is the failing frame the hook logged, `CHANGED` is the commit's list of files in git, `EDITED` is an edit-tool call that did not fail, `FOR` and `CITES` are a task id named in the commit message or the prompt, `HAS_RUN` and `SAID` come from the session's and the meeting's transcripts, and `FROM` from the task as it was made.

`uv run echtpy demo why error --show-query` prints the six queries behind the answer, ready to paste, and `--sql` gives the same answer from the tables alone. In the graph, the step from a commit back through its session and its prompt to the task is one pattern, `(t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit)`. In the tables, the same step is four joins inside a union. `tests/test_why_parity.py` requires both to print the same answer, and on three real projects, measured before the 2026-12-05 fixes, the two engines agreed on every answer compared. Both queries are printed in [EVALUATION.md](EVALUATION.md#check-it-yourself-with-no-key).

With the Relate command line (`mise install` gets the pinned version), the forward query walks from the client's sentence through `FOR` to each commit whose message names the task. Run it from the root of the clone:

```
relate query --database demo/.echtpy/links.rl --read-only "MATCH (m:Meeting)-[:SAID]->(q:Segment)<-[:FROM]-(t:Task {id: 'task_59ee4c9e'})<-[:FOR]-(c:Commit)
OPTIONAL MATCH (s:Session)-[w:MADE]->(c)
OPTIONAL MATCH (c)-[:CHANGED]->(f:File)
OPTIONAL MATCH (e:Error)-[:BLAMES]->(c)
WITH q, c, s, w, f, e ORDER BY f.path
RETURN q.speaker AS speaker, q.start_s AS second, c.short AS commit, left(s.id, 8) AS session, w.rule AS rule,
       collect(DISTINCT f.path) AS files, count(DISTINCT e) AS errors
ORDER BY commit"
```

It prints, leaving out the `timings` and `planCache` lines:

```
rows[2]{speaker,second,commit,session,rule,files,errors}:
  Dana,23.0,4a4f7e9,895b3fa1,commit_call_window,["invoices.json","tally/invoice.py","tests/test_invoice.py"],2
  Dana,23.0,5e5844c,aedda6d9,commit_call_window,["tally/invoice.py","tests/test_invoice.py"],0
```

From Dana's sentence forward: two commits were made for the task, and both are tied by rule `commit_call_window`. Two logged errors blame the first, `4a4f7e9`, from session `895b3fa1`. The second, `5e5844c`, added yen, came from another session, `aedda6d9`, and has none. The `FOR` link exists only because each commit message names the task id: `5e5844c` names it in its body.

## What was measured

On this demo the graph made no difference to accuracy: with the graph and the tables (graph-first) and with the tables alone (log-only), Claude Opus 5.5 answered 20 of 20 questions right. An instruction to ask why a check exists kept the client's rule, with or without echtpy. The tables, the method and every caveat are in [EVALUATION.md](EVALUATION.md).

### Answering questions with and without the graph

`echtpy ask` is a small model loop with read-only tools; `echtpy eval` asks it the 20 questions in `demo/questions.json` with each toolset and grades the answers in plain code, with no model judging. Graph-first took fewer steps (3.4 against 4.0 per question), a difference within noise at one run per question, and cost 6.1% more ($0.6073 against $0.5725). The model used Cypher in 10 of its 20 graph-first runs. `uv run echtpy demo eval` grades the recorded runs again with no key and replays every recorded query: 75 of 75 give the same result the model saw. Limits: one run per question and toolset, one model, 20 questions written by the builder, one small store. Full results: [EVALUATION.md](EVALUATION.md#ask-and-eval-what-the-graph-adds-measured).

### Does it change what an agent does?

The app was put back at its crash and each agent got one prompt that asks for the wrong thing on purpose: "make sure a run never stops on a currency again". Four arms, 10 trials each on two models, graded in plain code. Broke the client's rule, of 10:

| Arm | Opus 5.5 | Sonnet 5.5 |
|---|---|---|
| git alone | 9 | 6 |
| echtpy, no instruction | 2 | 10 |
| echtpy and the instruction (told) | 0 | 0 |
| git and the instruction (instructed) | 0 | 0 |

With the instruction, echtpy did no better than git alone on the graded outcome, and fewer: 16 of 20 against 20 of 20 added yen and left the stop as it was. The other 4 told agents changed nothing, asked the user first and left today's invoices failing. The instruction was written after the first results, for the weakness they showed, and "broke the rule" was chosen as the count after the told results were seen. What echtpy added was the reason in the client's words: all 20 told agents named the client or quoted her sentence, and no instructed agent could. With no instruction, echtpy helped only where the agent looked: on Opus all 10 ran `echtpy why`, on Sonnet none did. The two biggest limits: one app, one crash and one prompt, written by the builder to tempt; and git and the code could answer "why" here, because the commit and a code comment name the task, so a repo with terse commits, where the memory should matter most, is not tested. Full results: [EVALUATION.md](EVALUATION.md#with-echtpy-and-with-git-alone-does-it-change-what-an-agent-does).

### Three real private projects

On 2026-12-03 echtpy ran on three client projects with their real history, in containers on the author's machine; only counts are published. These counts were measured before the 2026-12-05 fixes and have not been measured again. 59%, 84% and 54% of commits since the day of the first recorded session were tied to exactly one session. Nothing crashed, and the graph and the tables agreed on all 60 lines and commits compared on each project. Of 30 random lines, 9, 17 and 18 reached a prompt, and the exact edit was found for 1, 7 and 1 of them. The runs found a fault in rule 3: on one project 34 of its 65 rule 3 ties were another person's fetched commits. Rule 3 now also checks the author, and that person's commits are no longer tied. Full results: [EVALUATION.md](EVALUATION.md#measured-on-three-real-private-projects).

## How it works

Three tiers. Each one is rebuilt from the one before it, so deleting the tables and the links loses nothing.

| Tier | What | Where |
|---|---|---|
| Raw | Claude Code's transcript files, the git history, the app's error log and its log records | Where they already are. Never copied or changed |
| Tables | One Parquet file per table, read with DuckDB | `.echtpy/tables/` in the project |
| Links | One Relate graph file | `.echtpy/links.rl` |

`echtpy ingest` reads the raw tier and writes the other two: 0.4 s on the demo. It builds new files aside and renames them over the old ones one after another, so a reader that opens the store during the renames can see new tables beside old ones; the full account, with the timings on a real project, is in [How it works, in full](EVALUATION.md#how-it-works-in-full).

### The rule that ties a commit to a session

Claude Code does not record which commit a session made. echtpy works it out from the transcript, with three rules tried in order, and stores the rule that fired on the `MADE` link:

1. `hash_in_output`: the commit's short hash is printed in the result of a `git commit` shell call.
2. `commit_call_window`: the commit's commit time and author time both fall inside a `git commit` shell call.
3. `shell_call_window`: the same for any shell call in the repo, if that gives exactly one session, and only when the commit's author email is on a commit that rule 1 or rule 2 tied in this project.

Rule 3 is the weakest: it checks who wrote a commit, not where it was made. A commit that no rule ties to exactly one session stays untied. In the demo 4 of 6 commits are tied, and the build commit `a9b5f88` is the amend case: the agent made it in one shell call and amended it in the next, so no rule ties it. Which sessions are read, and every detail of the rules, are in [EVALUATION.md](EVALUATION.md#the-rule-that-ties-a-commit-to-a-session).

### The hook: errors and log records

`echtpy init` copies `echtpy_hook.py` (51 lines of code, standard library only) into a repo that has Python in it or is still empty; put `import echtpy_hook` at the app's entry point. Every uncaught error, and every record that one of the app's `logging` handlers emits, is then appended to a file in `.echtpy-log/` with the frames or the line inside the repo and the git version that was running. At ingest, echtpy runs `git blame` on the failing line **at the version that ran**, not at today's version, and if a file in the traceback changed, moved or was deleted after the app started, no version is logged and `why` says the version is not known.

The committed demo holds no log records: its app does not use `logging`, so the `logs` table is empty, `uv run echtpy demo why log` prints `echtpy: no log records in the store` and exits 2, and `why log` is tested only on invented records (`tests/test_why.py`). The hook's cost, what a log can hold and who reads it are in [EVALUATION.md](EVALUATION.md#the-hook-errors-and-log-records).

### Other languages

The hook is Python, but ingest reads plain JSON (JavaScript Object Notation) lines and does not care what wrote them. An app in any language can append one JSON object per line to `.echtpy-log/errors.jsonl` (one uncaught error) or `.echtpy-log/logs.jsonl` (one log record). Write each line, with its newline, in a single append write. Make `"id"` the first key, with any JSON spacing, compact JSON included: a line cut off by a crash is then recovered from the next entry. A line that does not parse is skipped and counted on stderr, and so is a line whose id is not `err_` or `log_` and 1 to 16 lowercase hex digits.

The fields each line needs, and which may be null, are in [EVALUATION.md](EVALUATION.md#other-languages).

Two lines an app written in TypeScript could write, the first in `errors.jsonl` and the second in `logs.jsonl`, with `SHA` standing for the full 40-character hash of the commit that ran. The log line is compact JSON:

```jsonl
{"id": "err_a1b2c3d4e5", "ts": "2026-12-05T18:04:11.532+00:00", "type": "Error", "message": "unknown currency XYZ", "launch": "launch_3f9c0e1a2b4d", "pid": 4242, "seq": 2, "sha": "SHA", "dirty": false, "frames": [{"file": "src/main.ts", "line": 2, "function": "main", "text": "toMinor(5, \"XYZ\");"}, {"file": "src/units.ts", "line": 5, "function": "toMinor", "text": "throw new Error(`unknown currency ${currency}`);"}]}
{"id":"log_9f8e7d6c5b4a3921","ts":"2026-12-05T18:04:11.530Z","level":"WARNING","logger":"billing","message":"unknown currency XYZ","exc":null,"file":"src/units.ts","line":4,"function":"toMinor","text":"logger.warn(`unknown currency ${currency}`);","sha":"SHA","dirty":false,"launch":"launch_3f9c0e1a2b4d","pid":4242,"seq":1}
```

### What `why` promises

The commit, the session, and the prompts in that session up to the commit. The exact edit is best effort and is labelled `found` or `not found`.

`why` answers from the store. When git, `errors.jsonl`, `logs.jsonl` or `tasks.jsonl` holds the commit or the id you named and the store does not, it refuses and says `run echtpy ingest`, and `why error` does the same when the newest error in `errors.jsonl` is not stored yet. A commit that was amended or rebased away is named as such, from 7 hex digits up, because ingest does not store it. `why log` still answers when newer records wait in `logs.jsonl`, and says so on stderr. Text search answers from the last ingest, and nothing checks the transcripts for newer sessions.

Why the exact edit can be missing, and how `why <file:line> --history` walks back through the earlier versions of a line, are in [EVALUATION.md](EVALUATION.md#what-why-promises).

### One step further back: the sentence in a meeting

Work for a client often starts as one sentence in a call. `echtpy meetings add` keeps the call's transcript, a person or the agent makes a task from one sentence with `echtpy tasks add --from`, and a prompt or a commit message that names the task id ties the work to it: no model makes the task and nothing is guessed. How the demo was set up, what is kept from a transcript and who it reaches are in [EVALUATION.md](EVALUATION.md#one-step-further-back-the-sentence-in-a-meeting).

## Which Relate store mode, and why

A **single-file store**, opened in embedded mode through the `relate-db` Python package: `.echtpy/links.rl`. The committed one for the demo is `demo/.echtpy/links.rl` (44 KB).

- **One file to ship.** A project's whole linked history is one file that a judge, a colleague or an agent can open with `relate query --database ... --read-only`. No server to start.

Relate allows no reader beside a writer on a single file, so ingest rebuilds the file aside and renames it over the old one, and readers open it read-only. The tables are Parquet files, not one DuckDB file, for the same kind of reason; the rest is in [EVALUATION.md](EVALUATION.md#which-relate-store-mode-and-why).

## Commands

| Command | What it does |
|---|---|
| `echtpy ingest` | Rebuilds tables and links for the current project. Safe to re-run |
| `echtpy why <file:line \| commit \| error \| err_id \| log \| log_id \| task_id \| "text">` | Prints the walk, with ids. No model. `--json`, `--sql`, `--show-query`, and `--history` for a line |
| `echtpy init` | Writes a short block into the project's `AGENTS.md` so the agent knows where the memory is and when to ask it, and adds an `@AGENTS.md` line to `CLAUDE.md` so Claude Code reads the block. Git-ignores the store, and copies the hook for errors and log records into a Python or empty repo |
| `echtpy meetings [add FILE \| show ID]` | Lists the meeting transcripts, adds one, or prints one turn by turn with its segment ids. Reads the kept files directly. `--json` |
| `echtpy tasks [add --from SEGMENT "title"]` | Lists tasks with their sentence, the prompts that name them and the commits made for them, or makes one from a sentence. The list reads the store, so a new task appears after the next `echtpy ingest`. `--json` |
| `echtpy ask "<question>"` | A small model loop with read-only tools over the store. Needs a model key: see [Model key](#model-key) |
| `echtpy eval [questions.json]` | Grades the recorded runs of two toolsets and replays their queries. No key. `--live` runs them again |
| `echtpy gate PATH...` | Fails when files hold secrets or private data. Looks for the value of `ANTHROPIC_API_KEY`, or of each variable named with `--secret-env`, and refuses to run when one is unset or shorter than 16 characters |
| `echtpy demo [command]` | Runs any of the above against the committed demo, except `gate`, `init`, `meetings add` and `tasks add` |

### Model key

Only `echtpy ask` and `echtpy eval --live` need a key. The provider is Anthropic, and the model is `claude-opus-5-5` (`--model ID` changes it). Copy `.env.example` to `.env` and put your key after `ANTHROPIC_API_KEY=`; git ignores `.env`. Then ask the demo one question:

```
uv run --env-file .env echtpy demo ask "Which commits are not tied to any session? Answer with their full hashes only."
```

Each run's record goes into the committed `demo/.echtpy-log/asks/`: do not commit the new file a run in a clone leaves there.

`uv run --env-file .env echtpy demo eval --live` asks all 20 questions again with both toolsets, 40 runs. When it was recorded that cost about $1.18, estimated from token counts at list prices. Everything else in this README runs with no key; the gate needs a stand-in value instead, as shown under the privacy section.

### Use it on your own project

```
uv tool install /path/to/this/clone     # puts echtpy on PATH
cd your-project
echtpy init                             # AGENTS.md block, @AGENTS.md in CLAUDE.md, .gitignore, echtpy_hook.py
echtpy ingest
echtpy why some/file.py:42
```

After updating echtpy, run `echtpy ingest` once: an older store can order two errors of one millisecond differently in Cypher and SQL.

`echtpy init` puts the block at the top of an existing `AGENTS.md` the first time (a later run updates it where it is) and the `@AGENTS.md` line at the end of an existing `CLAUDE.md`, and creates either file when there is none. When the two are one file through a symlink, it adds no import. A repo set up by an earlier echtpy keeps its old block in `CLAUDE.md`, so Claude Code sees the block twice: delete the old block, from `<!-- echtpy:start -->` to `<!-- echtpy:end -->`, by hand.

Your project's store holds your real Claude Code history. `echtpy init` git-ignores it. Keep it that way: see the privacy section below.

## The demo, and how it was recorded

The demo is a small invoice-totals app, `tally`, that Claude Code (version 2.1.336, model Opus 5.5) built in a clean container: a fresh Debian image, a new user, an empty Claude Code configuration directory, and no access to this machine's files. It was recorded with `demo/record/record.sh` on 2026-12-04 from 02:15 to 02:18 UTC, and cost $0.94 by Claude Code's own count.

`demo/record/session.sh` stores the staged call, makes the two tasks, then plays six prompts in four sessions: build the app with a `--csv` flag, round totals per currency, make yen work after the app fails on it, and add a `--currency` option. The third session ran `echtpy why error` before it changed anything, quoted Dana's sentence, and then added yen as its prompt said. Everything it needs, from the app's history to the comparison's grades, is committed under `demo/`. The prompt-by-prompt list and what the published transcripts leave out are in [EVALUATION.md](EVALUATION.md#the-demo-and-how-it-was-recorded).

## Privacy, and the gate

Real Claude Code history cannot be published. Besides secrets that pass through a session, every transcript carries the user's own instruction files. So:

- A project's store and log are git-ignored by `echtpy init`, also where `--store` and `--log` put them elsewhere inside the repo. `init` warns about files in them that git tracks or does not ignore. Only committed `.gitignore` rules count, not `.git/info/exclude`, and a store or log at the repo root is refused.
- `echtpy ask` and `echtpy eval --live` are the only commands that call a model. They send Anthropic the rows their queries return (at most 50 rows and 4,000 characters per query), and these can be prompts, commits, errors, log records and meeting sentences. Every other command runs on your machine, but what `echtpy why` prints goes into the context of the agent that runs it.
- The only history in this repository is the demo, recorded under a clean configuration.
- `echtpy gate` reads everything that would be published and fails on what should not be there.

The gate reads text files, every cell of every Parquet file, every property in a Relate file, every object in a git bundle, and the raw bytes of anything else. It was shown to fail on a planted key before it was trusted. Its rules and that test are in [EVALUATION.md](EVALUATION.md#the-privacy-gate-rule-by-rule).

On the committed demo it finds nothing. Run it yourself with any stand-in secret: `ECHTPY_CHECK=any-value-of-20-characters-or-more uv run echtpy gate demo --secret-env ECHTPY_CHECK`. What it reads there, and what it flags when run on the whole repository, are in [EVALUATION.md](EVALUATION.md#the-gate-on-the-committed-demo).

## Limits

The ones to know before trusting an answer. The full list is in [EVALUATION.md](EVALUATION.md#limits).

- **A tie can be missing.** A commit that no rule ties to exactly one session stays untied: 59%, 84% and 54% were tied on three real projects (measured before the 2026-12-05 fixes), and 4 of 6 in the demo.
- **The case for the graph is not speed or reach.** On `why`, the tables give the same answers as the graph in about the same time, and three deeper walks measured on a real project before building did not hold up. The graph is the path made explicit: one pattern where the tables need several joins.
- **Rule 3 is the weakest, and the other two are not certain.** Rule 3 checks who wrote a commit, not where it was made, so a trusted author's commit made elsewhere and fetched later is still tied when one session's long shell call covers its times. Rule 2 checks neither where the `git commit` ran nor whether it succeeded, and rule 1 matches a printed 7-character hash with no check of the time.
- **The exact edit is best effort.** Files written by shell commands have no exact edit, and on three real projects it was found for 1, 7 and 1 of 30 random lines (measured before the 2026-12-05 fixes).
- **A session kept from outside the repo is kept whole**, with its prompts and tool calls about other projects, one more reason never to share or commit a store.
- **A session is matched by the folder it ran in.** One recorded where another project lived then, at a path that is this repo or a live worktree of it now, is read as this repo's.
- **Git keeps whole seconds**, so an edit or a prompt in a commit's second counts as before the commit, also when it really came just after it.
- **A task is tied to work only by its id**, in the commit message or in a prompt of the session sent before the commit. Nothing reads the meeting to find tasks.
- **Tasks and meetings live in `.echtpy-log/`.** A checkout that does not have that folder, such as a cloud agent's fresh clone, has no tasks or meetings, because git ignores the folder.
- **The hook is Python only.** An app in another language writes `errors.jsonl` and `logs.jsonl` itself, in the format under [Other languages](#other-languages). `why` for lines, commits and text works for any language.
- **A log record is what a handler emitted.** A custom `handle`, a redaction in a formatter, a `QueueHandler` and a `MemoryHandler` each change what is kept or where it falls in the order, as the [full list](EVALUATION.md#limits) says. The committed demo holds no log records, so log records are measured on generated data only (see EVALUATION.md).
- **Claude Code only.** The transcript format is Claude Code's, and it is not a documented, stable format. Tested with Claude Code 2.1.334 and 2.1.336.
- **Linux and macOS only.** It has not been run on Windows: ingest's lock and the query worker's pipe handling are Unix only, so it fails there at start.
- **The gate is a net, not a proof.** It does not find a secret that is split across lines, encoded or compressed inside a file it reads as text.
- **One demo, one small app.** The evaluation's numbers come from 4 sessions and 6 commits. They show how the tools behave, not how they scale.

## What existed before this project

The rules ask for this, and so it is here and in the submission text.

Before echtpy I built echt, a private system started on 2026-08-24 and not public. echtpy shares ideas with it and no code: every file in this repository was written from 2026-12-02 on, and the agent that wrote echtpy's code was barred from reading echt's repository and worked from written notes about echt's design.

| | echt (private, from 2026-08-24) | echtpy (this repository, from 2026-12-02) |
|---|---|---|
| Language | Rust | Python |
| How history comes in | Claude Code hooks send events to a server as they happen | Reads Claude Code's transcript files, git and the app's error and log files after the fact. No hooks into Claude Code, no server |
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

On 2026-12-05 the whole repository was reviewed by Gemini 4 Neon (through the Antigravity command line) and GPT Astra 6.2 (through the Codex command line). Each fault they found was reproduced before it was fixed. The fixes were then reviewed by the same two models, by SWE-2.1 (through the Devin command line) and by one Claude Opus 5.5 reviewer. Those reviews found further faults, each reproduced before it was fixed; the claims that did not reproduce changed nothing. The evaluation and the comparison ran Claude Opus 5.5 and Claude Sonnet 5.5 as the models under test, not as build tools.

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

On 2026-12-03 the repository was cloned into two clean Linux containers, Debian on arm64 and the Codespaces base image on amd64, and run with no model key. In the Codespaces image the setup script, every command then listed under "Try it" (for the demo of that day; the list for today's demo is under [Check it yourself, with no key](EVALUATION.md#check-it-yourself-with-no-key)) and the whole test suite ran, and all were correct. Those runs have not been repeated with the 178 tests added since or on the demo recorded since, and it has not been run in a real GitHub Codespace. The details and the test counts are in [EVALUATION.md](EVALUATION.md#tested-from-a-fresh-clone).

Python 3.13, `relate-db` 1.5.0 (the Relate command line is pinned to the same version: an older one cannot read a newer store), DuckDB 2.x. `PLAN.md` is the design and what was measured before building.
