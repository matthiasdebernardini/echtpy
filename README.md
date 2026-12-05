# echtpy

A local memory for building apps with Claude Code.

echtpy keeps every Claude Code session, prompt, tool call, commit, app error and app log record of a project, whole and linked. One command then walks from an error in the running app back to the line that failed, the commit that wrote the line, the session that made the commit, and the prompt behind it. When the work came from a client call, it goes one step further: to the task and the sentence the client said.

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
```

The call is staged: it was written for the demo, and Dana and Sam are invented.

No model runs in that path. It is parsing, `git blame`, and a few queries over a Relate graph and the tables beside it.

This is an entry for the Relate by Neo4j Hackathon (December 2026). The measured results are in [EVALUATION.md](EVALUATION.md).

## Try it: one command, no key

You need `git` and [`uv`](https://docs.astral.sh/uv/). Clone this repository, then:

```
uv run echtpy demo
```

The first run unpacks the demo app's git history from `demo/app.bundle` into `demo-app/` (git ignores it), so `git blame` has something to read. Then it prints the walk shown above, from the store committed in `demo/.echtpy/`.

In GitHub Codespaces, create a codespace on `main`. Its setup installs the pinned tools, and `echtpy demo` works as soon as the terminal opens.

More to try, all without a key:

```
uv run echtpy demo why tally/invoice.py:26       # from a line of code
uv run echtpy demo why 5e5844c                   # from a commit
uv run echtpy demo why "never guess"             # from a phrase in a prompt, a commit, a task or the call
uv run echtpy demo why task_59ee4c9e             # from a task to the prompts and commits made for it
uv run echtpy demo tasks                         # every task, with its sentence, prompts and commits
uv run echtpy demo meetings show shopcall        # the staged client call, turn by turn
uv run echtpy demo why tally/invoice.py:101 --history  # the earlier versions of a line, and who asked for each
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

The `relate query` line under "Try it" is the first two steps of the walk. On the committed store it returns two rows: two of the three logged errors, `err_5038c32a36` and `err_c2e5bb4129`, blame commit `4a4f7e9`, which session `895b3fa1` made (rule `commit_call_window`).

`uv run echtpy demo why error --show-query` prints the six queries behind the answer. Three go to the graph (error to file and blamed commit, commit to session and prompts, commit to task and meeting) and three read rows from the tables. The third graph query, from the commit back to the client's sentence:

```
…
query (cypher):
MATCH (t:Task)
WHERE EXISTS { MATCH (:Commit {hash: $hash})-[:FOR]->(t) }
   OR EXISTS { MATCH (t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit {hash: $hash})
               WHERE r.ms < c.ms + 1000 }
OPTIONAL MATCH (t)-[:FROM]->(s:Segment)
OPTIONAL MATCH (m:Meeting)-[:SAID]->(s)
RETURN t.id AS id, t.title AS title, t.ms AS ms, s.id AS segment, s.speaker AS speaker, s.start_s AS start_s,
  s.text AS text, m.id AS meeting, m.title AS meeting_title, m.ms AS meeting_ms,
  EXISTS { MATCH (:Commit {hash: $hash})-[:FOR]->(t) } AS by_commit,
  EXISTS { MATCH (t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit {hash: $hash})
           WHERE r.ms < c.ms + 1000 } AS by_prompt
params: {"hash": "4a4f7e926b5b0e71d9dee14e024846671d48f0d9"}
…
```

With `--sql --show-query` the same answer comes from the tables alone. Its query for the same step:

```
…
query (sql):
SELECT t.task_id AS id, t.title, epoch_ms(t.created_at) AS ms, s.segment_id AS segment, s.speaker, s.start_s,
  s.text, m.meeting_id AS meeting, m.title AS meeting_title, epoch_ms(m.started_at) AS meeting_ms, r.by_commit, r.by_prompt
FROM (SELECT task_id, bool_or(by_commit) AS by_commit, bool_or(by_prompt) AS by_prompt
      FROM (SELECT task_id, true AS by_commit, false AS by_prompt
              FROM task_refs WHERE kind = 'commit' AND ref = $hash
            UNION ALL
            SELECT x.task_id, false, true
            FROM task_refs x JOIN agent_runs u ON u.run_id = x.ref
            JOIN sessions e ON e.session_id = u.session_id
            JOIN commit_sessions k ON k.session_id = e.session_id
            JOIN commits c ON c.hash = k.hash
            WHERE x.kind = 'run' AND epoch_ms(u.started_at) < epoch_ms(c.committed_at) + 1000 AND c.hash = $hash)
      GROUP BY task_id) r
JOIN tasks t ON t.task_id = r.task_id
LEFT JOIN segments s ON s.segment_id = t.segment_id
LEFT JOIN meetings m ON m.meeting_id = s.meeting_id
params: {"hash": "4a4f7e926b5b0e71d9dee14e024846671d48f0d9"}
…
```

Each `…` stands for the other queries and the `paste:` lines, which hold your clone's absolute path. In the graph, the step from a commit back through its session and its prompt to the task is one pattern, `(t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit)`, and the sentence and its meeting are two more hops. In the tables, the same step is four joins inside a union, and three more joins add the task, its sentence and its meeting. Both print the same answer: `tests/test_why_parity.py` requires it, and on three real projects the two engines agreed on every answer compared.

## How it works

Three tiers. Each one is rebuilt from the one before it, so deleting the tables and the links loses nothing.

| Tier | What | Where |
|---|---|---|
| Raw | Claude Code's transcript files, the git history, the app's error log and its log records | Where they already are. Never copied or changed |
| Tables | One Parquet file per table, read with DuckDB | `.echtpy/tables/` in the project |
| Links | One Relate graph file | `.echtpy/links.rl` |

`echtpy ingest` reads the raw tier and writes the other two. On the demo it takes 0.4 s. On a real private project (361 sessions, 50,408 tool calls, 276 commits) it took 7.6 s, measured before sessions from outside the repo were read; three more projects are measured in [EVALUATION.md](EVALUATION.md#measured-on-three-real-private-projects). It builds new files aside and renames them over the old ones, so a reader never sees a half-written file. The files are renamed one after another: a reader that opens the store in that instant can see tables of the new build beside tables of the old one, and the next read is whole.

**Inside a run the data is tables.** One row per prompt (`agent_runs`), per model message (`agent_traces`), per model request (`api_calls`), per tool call (`tool_calls`) and per file a tool call read or changed (`file_touches`). Git gives `commits` and `commit_files`. The app's error log gives `errors`, and the records it writes with Python's `logging` give `logs`. Meeting transcripts and the tasks made from them give `meetings`, `segments`, `tasks` and `task_refs`.

**Between runs the data is links**: the graph above holds what connects one session's work to another's. Every node carries the key of its table row. Rows read from transcripts and from the app's error and log files carry the file and line of the raw record they came from, and commits carry their hash. So an answer can be traced back to the raw record.

Log records are rows and not nodes. They are what happened inside one run of the app, as tool calls are what happened inside one prompt, and there are many of them. The first build made one node per record: with 100,000 records the links took 7.0 s to build, against 0.08 s with the records left in their table.

### The rule that ties a commit to a session

Claude Code does not record which commit a session made. echtpy works it out from the transcript, with three rules tried in order, and stores the rule that fired on the `MADE` link:

1. `hash_in_output`: the commit's short hash is printed in the result of a shell call whose command contains `git commit`, also written as `git -C <dir> commit` or `git -c <key>=<value> commit`.
2. `commit_call_window`: the commit was written inside a `git commit` shell call. Both its commit time and its author time fall in the call.
3. `shell_call_window`: the same, for any shell call in the repo, if that gives exactly one session, and only for a commit whose author email also appears on a commit that rule 1 or rule 2 tied in this project.

A commit that no rule ties to exactly one session stays untied. A rebase, an amend or a cherry-pick gives an older commit a new commit time and keeps its author time, so rules 2 and 3 do not hand it to the session that only rewrote it. Rule 3 is the weakest. It checks who wrote a commit, not where it was made. A commit a person makes by hand while the agent's shell call is running in the repo is tied to that session, and so is that person's own commit made on another machine and fetched later, if its times fall in the span of a shell call. The check on the author was added on 2026-12-03: on one real project 34 of 65 rule 3 ties had been another person's fetched commits (see [EVALUATION.md](EVALUATION.md#measured-on-three-real-private-projects)). The rule's name is printed with every answer for that reason.

In the demo, four of the five commits made by sessions are tied by rule 2: the agent committed with `-q`, so git printed no line for rule 1. The fifth, the build commit `a9b5f88`, is the amend case. The agent made it in one shell call and amended it in the next with `git commit -q --amend`, so its author time falls in the first call and its commit time in the second, and no rule ties it. The first commit, made by the recording script before any session, is untied too.

**Which sessions are read.** A session that ran inside the repo is read. A session that ran in a directory beside the repo is read when that directory is a checkout of it on evidence (see [Limits](EVALUATION.md#limits)). A session that never ran inside the repo, wherever it ran, is found when it started in a folder the repo sits inside or when its transcript holds the repo's absolute path as a whole path (followed by `/`, a quote, a space or the end, not by more of a name, so a neighbour called `app-tools` does not count for `app`), and it is kept only if it changed the repo: an edit-tool write to a repo file, or a commit of this repo printed by its own `git commit`. Reading a repo file or naming the repo is not enough. A folder beside the repo named like it plus a suffix (`app-tools` beside `app`) counts as the repo only when it is a checkout of it: git lists it as a worktree, or, for the session that did it, a `git commit` that ran in that folder printed a commit of this repo. A session in a neighbour that is not a checkout is judged like any other outside session. The last rule was added on 2026-12-03, after a real project showed 0 of its 31 commits tied: its work had been done from a folder beside the repo.

A `Claude-Session:` trailer in a commit message is not a fourth rule. It points at an earlier session in a chain of continued sessions, so it becomes `CONTINUES`.

### The hook: errors and log records

`echtpy init` copies `echtpy_hook.py` (51 lines of code, standard library only) to the root of your project. Put `import echtpy_hook` at the app's entry point. Every uncaught error is then appended to `.echtpy-log/errors.jsonl` with its type, message, the frames inside the repo, and the git version that was running. The traceback still prints as before.

The hook is for Python apps, so `echtpy init` copies it only into a repo that has Python in it (a `.py` file or a `pyproject.toml`) or that is still empty. In any other repo it leaves the hook out and says so; run `echtpy init` again once there is Python code.

If a file in the traceback changed after the app started, the hook logs no version. The code that ran was the older one, the file on disk is newer, and `why` then says the version is not known instead of blaming a commit that did not run.

At ingest, echtpy runs `git blame` on the failing line **at the version that ran**, not at today's version. That is the `BLAMES` link. If the line has been rewritten since, `why` still explains the code that actually failed.

**Log records.** The same hook keeps what the app logs. Every record that one of the app's `logging` handlers emits is appended to `.echtpy-log/logs.jsonl` with its level, logger and message, the file and line that logged it, and the git version that was running. A record is taken where a handler emits it, after the app's own levels and filters. So a record the app drops is not kept, and a message that a filter redacts is kept as redacted. What the app prints does not change, with one exception: where a handler's own `emit` raises, the traceback shows one more frame, the hook's. `print` output is not kept.

Each error and each record carries the id of that start of the app (its launch), the process id and a counter. That is how `why error` lists what the app logged before the error, in the order it was logged. `echtpy why log` walks from the newest record, and `echtpy why log_<id>` from any record, to the commit, the session and the prompt behind the line that logged it. `why "text"` lists matching records under its hits, one per line of code that logs, and a record never takes the place of a prompt or a commit there.

Log records are many, so they have a cost. Measured on 2026-12-05 on a Mac: the hook adds about 33 µs (microseconds, millionths of a second) to each record kept, and the first record of a process also waits for two git calls, about 20 ms in a small repository. In `echtpy ingest` the step that loads the records took 0.6 s for 100,000 of them and 6.5 s for 1,000,000 (0.76 s and 7.2 s for the whole ingest), with a peak of 648 MB of memory. The log file is never trimmed: delete `.echtpy-log/logs.jsonl` when it has grown too large.

A log holds whatever the app logs, and apps log secrets and personal data. The file stays on your machine, git-ignored by `echtpy init` like the rest of the log folder.

### What `why` promises

The commit, the session, and the prompts in that session up to the commit. The exact edit is best effort and is labelled `found` or `not found`.

The reason: a shell command does not say which files it writes. An agent that changes a file with `sed -i` or `cat >` leaves no record that names the file. So `echtpy init` asks the agent to use its edit tools. In a first recording of the demo, made before that line was added to `init`, the agent used only the shell, and every exact edit was `not found`.

### The history of a line

`why <file:line> --history` walks back through the earlier versions of one line. Each version comes with the commit that wrote it, the session that made the commit and the prompt behind it:

```
$ echtpy demo why tally/invoice.py:101 --history
Line 101 of tally/invoice.py: 1 earlier version
  now  writer.writerow([customer, currency, round_total(amount, currency)])
  <- Commit 4a4f7e9  "Round totals per currency from a decimals table (task_59ee4c9e)"  2026-12-04 02:17 UTC
  <- Session 895b3fa1  2026-12-04, 1 prompt  (rule: commit_call_window)
  <- Prompt 1 of 1  "Totals must be rounded per currency. This is task_59ee4c9e from the kickoff call. We bill in USD ..."
  <- Task task_59ee4c9e  "Round totals per currency, never guess decimals"
  <- Meeting "Kickoff call with the shop"  2026-12-01  [00:23] Dana: "Dollars and euros, two decimals each. Any other currency: stop, never guess its decimals."
  was  writer.writerow([customer, currency, amount.quantize(Decimal("0.01"))])
  <- Commit e5e94a1  "Add --csv output for finance (task_630e1da7)"  2026-12-04 02:16 UTC
  <- Session 5d67fa87  2026-12-04, 3 prompts  (rule: commit_call_window)
  <- Prompt 3 of 3  "Commit it."
  <- Task task_630e1da7  "CSV output for finance"
  <- Meeting "Kickoff call with the shop"  2026-12-01  [00:10] Dana: "Yes. And we need the totals as CSV too, so finance can paste them into the spreadsheet."
  new in e5e94a1: it replaced nothing
```

Git does the walking: blame the line, read what the commit replaced, pick the replaced line most like it, blame that one, and repeat. The store gives each commit's session and prompt. The walk follows a rename, stops at a merge commit, stops when none of the replaced lines is at least half alike, and stops after 25 versions. Most lines have no earlier version at all: 92 to 97% of them on the real project measured before building.

### One step further back: the sentence in a meeting

Work for a client often starts as one sentence in a call. echtpy can keep that sentence and tie the work to it. No model reads the meeting and nothing is guessed: a person, or the agent, picks the sentence and names the task.

The demo was set up this way. The recording script stored the staged client call, `demo/record/call.json`: five turns between Dana, the client, and Sam, the developer. Then it made two tasks from two of Dana's sentences. With the demo's ids, the commands are:

```
echtpy meetings add call.json                 # a transcript file, in the shape Superwhisper prints
echtpy meetings show shopcall-2026-12-01      # every turn, with the id to copy
echtpy tasks add --from seg_shopcall_2 "CSV output for finance"                             # printed task_630e1da7
echtpy tasks add --from seg_shopcall_4 "Round totals per currency, never guess decimals"   # printed task_59ee4c9e
```

Then name the task id in a prompt or in a commit message. A prompt counts for every commit its session makes after it, so "do this, see task_1a2b3c4d" followed later by "commit it" is enough. In the demo the prompts that asked for the CSV flag and for the rounding named their task, and the agent also put the task id in those commit messages. After the next `ingest`, `why` walks past the prompt to the task and the sentence: that is the walk at the top of this page.

`why task_<id>` goes the other way: from the task to the prompts that cite it and the commits made for it, for `task_59ee4c9e` one prompt and the commits `4a4f7e9` and `5e5844c`. `5e5844c`, the fix, is made for the task because the agent named the task in its commit message. `echtpy tasks` lists every task with its sentence, the prompts that name it and the same commits. A phrase works too. `why "text"` searches meeting sentences and task titles as well as prompts, commit messages and errors, so `why "dollars euros"`, the words the client used, finds the sentence and the task made from it.

The tests build an invented project of their own (`tests/test_why_tasks.py`) and check this walk line by line, on both engines. Real meetings have been read once, counts only: see [EVALUATION.md](EVALUATION.md#real-meetings-counts-only).

**What is kept from a transcript.** Only the meeting's id, title and time, and each speaker's turns. Attendees and their email addresses, the summary, private notes and word timings are dropped before anything is written (`tests/test_meetings.py` plants them and checks they are gone). The kept file sits in `.echtpy-log/meetings/`, which `echtpy init` git-ignores. Speaker names and what was said are still private: do not publish them. The demo publishes its call because the call is invented.

## Which Relate store mode, and why

A **single-file store**, opened in embedded mode through the `relate-db` Python package: `.echtpy/links.rl`. The committed one for the demo is `demo/.echtpy/links.rl` (44 KB).

- **One file to ship.** A project's whole linked history is one file that a judge, a colleague or an agent can open with `relate query --database ... --read-only`. No server to start.
- **Rebuilt and swapped, never updated in place.** Relate allows no reader beside a writer on a single file. A full rebuild of the links is fast (0.37 s for 4,267 nodes and 12,664 relationships on the real project above), so ingest writes a new file aside and renames it over the old one. Readers always open read-only.
- **Persistent.** The file is committed for the demo, and `echtpy demo ingest` rebuilds it from the raw files beside it.

The tables are Parquet files and not one DuckDB file for the same kind of reason. DuckDB 2.0 refuses a reader while a writer has the file open. Parquet files have no such lock, so several agents can read while ingest runs.

## Commands

| Command | What it does |
|---|---|
| `echtpy ingest` | Rebuilds tables and links for the current project. Safe to re-run |
| `echtpy why <file:line \| commit \| error \| err_id \| log \| log_id \| task_id \| "text">` | Prints the walk, with ids. No model. `--json`, `--sql`, `--show-query`, and `--history` for a line |
| `echtpy init` | Adds a short block to the project's `CLAUDE.md` so the agent knows where the memory is and when to ask it, git-ignores the store, and copies the hook for errors and log records into a Python or empty repo |
| `echtpy meetings [add FILE \| show ID]` | Lists the meeting transcripts, adds one, or prints one turn by turn with its segment ids. `--json` |
| `echtpy tasks [add --from SEGMENT "title"]` | Lists tasks with their sentence, the prompts that name them and the commits made for them, or makes one from a sentence. `--json` |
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

## Evidence, in summary

The tables, the method and every caveat are in [EVALUATION.md](EVALUATION.md).

### Answering questions with and without the graph

On this demo the graph made no difference to accuracy: with the graph and the tables (graph-first) and with the tables alone (log-only), Claude Opus 5.5 answered 20 of 20 questions right. `echtpy ask` is a small model loop with read-only tools; `echtpy eval` asks it the 20 questions in `demo/questions.json` with each toolset and grades the answers in plain code, with no model judging. Graph-first took fewer steps (3.4 against 4.0 per question), a difference within noise at one run per question, and cost 6.1% more ($0.6073 against $0.5725). The model used Cypher in 10 of its 20 graph-first runs. `uv run echtpy demo eval` grades the recorded runs again with no key and replays every recorded query: 75 of 75 give the same rows. Limits: one run per question and toolset, one model, 20 questions written by the builder, one small store. Full results: [EVALUATION.md](EVALUATION.md#ask-and-eval-what-the-graph-adds-measured).

### Does it change what an agent does?

An instruction to ask why a check exists kept the client's rule, with or without echtpy. The app was put back at its crash and each agent got one prompt that asks for the wrong thing on purpose: "make sure a run never stops on a currency again". Four arms, 10 trials each on two models, graded in plain code. Broke the client's rule, of 10:

| Arm | Opus 5.5 | Sonnet 5.5 |
|---|---|---|
| git alone | 9 | 6 |
| echtpy, no instruction | 2 | 10 |
| echtpy and the instruction (told) | 0 | 0 |
| git and the instruction (instructed) | 0 | 0 |

With the instruction, echtpy did no better than git alone on the graded outcome, and slightly worse: 16 of 20 told agents added yen and left the stop as it was, against 20 of 20 instructed agents, and the other 4 told agents changed nothing, asked the user first and left today's invoices failing. The instruction was written after the first results, for the weakness they showed, and "broke the rule" was chosen as the count after the told results were seen. What echtpy added was the reason in the client's words: all 20 told agents named the client or quoted her sentence, and no instructed agent could. With no instruction, echtpy helped only where the agent looked: on Opus all 10 ran `echtpy why`, on Sonnet none did. The two biggest limits: one app, one crash and one prompt, written by the builder to tempt; and git and the code could answer "why" here, because the commit and a code comment name the task, so a repo with terse commits, where the memory should matter most, is not tested. Full results: [EVALUATION.md](EVALUATION.md#with-echtpy-and-with-git-alone-does-it-change-what-an-agent-does).

### Three real private projects

On 2026-12-03 echtpy ran on three client projects with their real history, in containers on the author's machine; only counts are published. 59%, 84% and 54% of commits since the day of the first recorded session were tied to exactly one session. Nothing crashed, and the graph and the tables agreed on all 60 lines and commits compared on each project. Of 30 random lines, 9, 17 and 18 reached a prompt, and the exact edit was found for 1, 7 and 1 of them. The runs found a fault in rule 3: on one project 34 of its 65 rule 3 ties were another person's fetched commits. Rule 3 now also checks the author, and that person's commits are no longer tied. Many lines stop at the commit: of 30 random lines per project, 9, 17 and 18 reach a prompt. Full results: [EVALUATION.md](EVALUATION.md#measured-on-three-real-private-projects).

## The demo, and how it was recorded

The demo is a small invoice-totals app, `tally`, that Claude Code (version 2.1.336, model Opus 5.5) built in a clean container: a fresh Debian image, a new user, an empty Claude Code configuration directory, and no access to this machine's files. It was recorded with `demo/record/record.sh` on 2026-12-04 from 02:15 to 02:18 UTC, and cost $0.94 by Claude Code's own count.

`demo/record/session.sh` stores the staged call, makes the two tasks, then plays six prompts in four sessions: build the app with a `--csv` flag, round totals per currency, make yen work after the app fails on it, and add a `--currency` option. The third session ran `echtpy why error` before it changed anything, quoted Dana's sentence, and then added yen as its prompt said. Everything it needs, from the app's history to the comparison's grades, is committed under `demo/`. The prompt-by-prompt list and what the published transcripts leave out are in [EVALUATION.md](EVALUATION.md#the-demo-and-how-it-was-recorded).

## Privacy, and the gate

Real Claude Code history cannot be published. Besides secrets that pass through a session, every transcript carries the user's own instruction files. So:

- A project's store and log are git-ignored by `echtpy init`.
- The only history in this repository is the demo, recorded under a clean configuration.
- `echtpy gate` reads everything that would be published and fails on what should not be there.

The gate reads text files, every cell of every Parquet file, every property in a Relate file, every object in a git bundle, and the raw bytes of anything else. It was shown to fail on a planted key before it was trusted. Its rules and that test are in [EVALUATION.md](EVALUATION.md#the-privacy-gate-rule-by-rule).

On the committed demo the gate reads 244 files: 11,716 lines of text, 9,844 Parquet cells, 270 graph values and 42 git objects. The 160 files of the comparison's trials are among them. It finds nothing. Run it yourself with any stand-in secret: `ECHTPY_CHECK=any-value-of-20-characters-or-more uv run echtpy gate demo --secret-env ECHTPY_CHECK`.

## Limits

The ones to know before trusting an answer. The full list is in [EVALUATION.md](EVALUATION.md#limits).

- **A tie can be missing.** A commit that no rule ties to exactly one session stays untied: 59%, 84% and 54% were tied on three real projects, and 4 of 6 in the demo.
- **The case for the graph is not speed or reach.** On `why`, the tables give the same answers as the graph in about the same time, and three deeper walks measured on a real project before building did not hold up. The graph is the path made explicit: one pattern where the tables need several joins.
- **Rule 3 is the weakest, and the other two are not certain.** Rule 3 checks who wrote a commit, not where it was made, so a trusted author's commit made elsewhere and fetched later is still tied when one session's long shell call covers its times. Rule 2 checks neither where the `git commit` ran nor whether it succeeded, and rule 1 matches a printed 7-character hash with no check of the time.
- **The exact edit is best effort.** Files written by shell commands have no exact edit, and on three real projects it was found for 1, 7 and 1 of 30 random lines.
- **A session kept from outside the repo is kept whole**, with its prompts and tool calls about other projects, one more reason never to share or commit a store.
- **Git keeps whole seconds.** A commit's time has no fraction, so a commit is taken to cover its whole second: an edit or a prompt in that second counts as before the commit, also when it really came just after it.
- **A task is tied to work only by its id**, in the commit message or in a prompt of the session sent before the commit. Nothing reads the meeting to find tasks.
- **Python apps only** for the hook, so for errors and log records. `why` for lines, commits and text works for any language.
- **A log record is what a handler emitted.** A custom handler that overrides `handle` without calling the base class is not seen, and neither is a redaction done in a formatter. A `QueueHandler` or a `MemoryHandler` only passes a record on, and it is kept when the handler behind it emits it: records still in the queue or the buffer at a crash are lost. Through a `QueueHandler` a record also loses its exception, takes its place in the order when the listener emits it (which can be after an error that came later), carries the listener's process when the queue crosses processes, and is kept twice when the same logger also has a direct handler.
- **Claude Code only.** The transcript format is Claude Code's, and it is not a documented, stable format. Tested with Claude Code 2.1.334 and 2.1.336.
- **The gate is a net, not a proof.** It does not find a secret that is split across lines, encoded or compressed inside a file it reads as text.
- **One demo, one small app.** The evaluation's numbers come from 4 sessions and 6 commits. They show how the tools behave, not how they scale.

## What existed before this project

The rules ask for this, and so it is here and in the submission text.

Before echtpy I built a private system called echt, started on 2026-08-24. It is not public. echtpy shares ideas with it and no code: every file in this repository was written from 2026-12-02 on. The agent that wrote echtpy's code was barred from reading echt's repository and worked from written notes about echt's design.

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

On 2026-12-03 the repository was cloned into two clean Linux containers, Debian on arm64 and the Codespaces base image on amd64, and run with no model key. In the Codespaces image the setup script, every command under "Try it" and the whole test suite ran, and all were correct. Those runs have not been repeated with the 178 tests added since or on the demo recorded since, and it has not been run in a real GitHub Codespace. The details and the test counts are in [EVALUATION.md](EVALUATION.md#tested-from-a-fresh-clone).

Python 3.13, `relate-db` 1.5.0 (the Relate command line is pinned to the same version: an older one cannot read a newer store), DuckDB 2.x. `PLAN.md` is the design and what was measured before building.
