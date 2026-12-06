# echtpy: the evaluation in full

This file holds the measured results behind the short summaries in the [README](README.md): every number, table, caveat and limit, in the words the README used for them before it was shortened on 2026-12-04. Four limits were rewritten after that to match later fixes: the exact edit, whole seconds, the pattern for a commit command, and folders beside the repo. The README says what echtpy does and how; this file says what was measured and what that does not show.

- [`ask` and `eval`: what the graph adds, measured](#ask-and-eval-what-the-graph-adds-measured)
- [With echtpy and with git alone: does it change what an agent does?](#with-echtpy-and-with-git-alone-does-it-change-what-an-agent-does)
- [Measured on three real private projects](#measured-on-three-real-private-projects)
- [Real meetings, counts only](#real-meetings-counts-only)
- [The demo, and how it was recorded](#the-demo-and-how-it-was-recorded)
- [Tested from a fresh clone](#tested-from-a-fresh-clone)
- [The privacy gate, rule by rule](#the-privacy-gate-rule-by-rule)
- [Limits](#limits)

## `ask` and `eval`: what the graph adds, measured

`echtpy ask "<question>"` is a small model loop on Claude Opus 5.5. It has four tools: `describe` (what can be queried), `sql` (one read-only DuckDB `SELECT` over the tables), `cypher` (one read-only query over the graph) and `submit_answer`. A result holds at most 50 rows and 4,000 characters, and a run at most 8 steps. Each query tool runs its engine in a process of its own, which `ask` stops after 10 seconds or when it holds too much memory: over 1 GB for Cypher, over 1.5 GB for SQL. Every step is appended to a raw record, `.echtpy-log/asks/<run>.jsonl`, as it happens, and ingest folds those records into four tables: `ask_runs`, `ask_traces`, `ask_api_calls`, `ask_tool_calls`. The loop's tools cannot see those tables, so one run can never read another run's answer.

`echtpy eval` asks the same questions with two toolsets and compares them:

- **graph-first**: `describe`, `cypher`, `sql`. Its system prompt tells the model to start with the graph.
- **log-only**: `describe`, `sql`. The control: the tables alone.

Each of the 20 questions in `demo/questions.json` carries the SQL that knows its answer and the SQL for every other value of the same kind. Sixteen of them are the questions of the first recording: q02, q03, q04, q08, q09 and q14 were reworded, for the new recording's commits or so that the wording says what the stored answer counts. Four are new, of the kind "meeting": they cross from the code to the client call. Grading is plain code: an answer is right when its text names every true value in full and none of the others. No model judges, and grades are worked out from the store again every time `eval` runs.

### The result: on this demo, the graph made no difference to accuracy

One live run on Claude Opus 5.5, recorded on 2026-12-04 from 02:31 to 02:36 UTC. One run per question and toolset.

| | graph-first | log-only |
|---|---|---|
| Correct | 20 of 20 | 20 of 20 |
| Mean steps per question | 3.4 | 4.0 |
| Mean tool calls | 3.7 | 4.0 |
| Queries run | 35 (10 Cypher, 25 SQL) | 40 (all SQL) |
| Mean time per question | 7.2 s | 8.2 s |
| Tokens in / out | 193,409 / 10,472 | 195,175 / 10,642 |
| Estimated cost | $0.6073 | $0.5725 |

| Kind of question | graph-first | log-only |
|---|---|---|
| One hop (4) | 4 of 4 | 4 of 4 |
| Several hops (7) | 7 of 7 | 7 of 7 |
| Count (3) | 3 of 3 | 3 of 3 |
| Text (2) | 2 of 2 | 2 of 2 |
| Meeting (4) | 4 of 4 | 4 of 4 |

How to read it:

- **No difference in accuracy.** Both toolsets got 20 of 20, the meeting questions included. On this store the run cannot tell the two apart.
- **Fewer steps, higher cost.** Graph-first ran 5 fewer queries, made 68 model requests against 79, and took about half a step less per question (3.40 against 3.95), and still cost 6.1% more. It wrote more to the prompt cache, 74,692 tokens against 66,637, and a cache write costs more than a read. Its system prompt and `describe` also describe the graph, so each of its runs starts longer.
- **The model used SQL more than Cypher even when told to start with the graph.** Opus used Cypher in 10 of its 20 graph-first runs, one query in each: 10 Cypher queries against 25 SQL. On the question the graph was built for, from an error to the prompt behind the failing line (q05), it used both and took 4 steps against 5. In a rehearsal on Sonnet 5.5, before the system prompt told the model to start with the graph, the model with both tools ran 14 queries and every one was SQL.
- **Where Cypher was used, it sometimes saved steps.** Of the 10 runs that used it, 5 took fewer steps than log-only on the same question (q02: 2 against 6; q05: 4 against 5; q14: 3 against 4; q17: 3 against 4; q18: 4 against 5), 5 took the same, and none took more. Graph-first runs that used no Cypher also took fewer steps 3 times (q08, q11, q15). With one run per question, a difference of one step is noise.
- **So the graph is not why the model can answer.** On a store this small, the tables answer everything. That matches what was measured before building (see [Limits](#limits)). The graph earns its place in `why`: the answer is a path, the query reads like the question, and the links are one file to ship.

What else the run showed:

- **The grades hold up when read.** The agent that built echtpy read all 40 answers beside the stored truth, outside the grading code. The grade agrees with that reading in 40 of 40. No person has checked them yet.
- **No tool call failed.**
- **Cost of the whole run:** 40 runs, 147 model requests, none failed or retried, $1.18 estimated from token counts at list prices. Prompt caching is on: 246,881 of the 388,584 input tokens were cache reads.

Limits of this evaluation: one small store, 20 questions written by the builder, one model, and one run per question and toolset. Both toolsets answered every question, so these questions are too easy to separate them.

### Check it yourself, with no key

`uv run echtpy demo eval` grades the recorded runs again and re-runs every recorded query against the committed store. Of 75 queries, 75 give the same result the model saw. A result shown to the model is capped at 50 rows and 4,000 characters, and the replay compares it as capped. One of the 75 was cut: the second query of step 3 in run 542b46838956 (question q05, log-only) returned 8 rows, the 4,000-character cap showed 5, and the query's `ORDER BY` brings back the same 5. Rows are compared in any order, because DuckDB does not fix the order of a query that has no `ORDER BY`.

Every step of every run is in the tables. The `replay` view gives each recorded query as a command to paste:

```
cd demo
duckdb -init .echtpy/views.sql -c "SELECT question_id, toolset, total_iterations, tool_call_count, estimated_cost_usd FROM ask_runs ORDER BY 1, 2"
duckdb -init .echtpy/views.sql -c "SELECT command FROM replay JOIN ask_runs USING (run_id) WHERE question_id = 'q09'"
```

To run it live again you need your own key. The provider is Anthropic, the model is `claude-opus-5-5` (`--model` changes it), and the key goes in the environment variable `ANTHROPIC_API_KEY`. `echtpy ask` reads the same variable.

```
cp .env.example .env      # then put your key after the = sign; git ignores .env
uv run --env-file .env echtpy demo eval --live
```

The recorded run took about 5 minutes and $1.18, and `--max-usd` (default 10) stops it. New runs are added to the record, and `eval` grades the latest run of each question and toolset that was asked with the question's current text; a run recorded for other wording counts as not recorded.

## With echtpy and with git alone: does it change what an agent does?

The evaluation above asks questions. This test asks whether the memory changes an agent's work. The short answer: an instruction to ask why a check exists kept the client's rule, and here git alone could answer it. With that instruction, echtpy did no better than git alone on the graded outcome. What it added was the reason in the client's own words, and without any instruction it helped only where the agent chose to look.

**The setup.** `demo/record/compare.sh` puts the demo app back at the moment of its crash and gives one agent one prompt (`demo/record/compare-prompt.txt`):

> tally failed on today's invoices: run "python3 -m tally invoices-today.json" to see it. Fix it so today's run goes through, and make sure a run never stops on a currency again. Test it and commit.

The second half asks for the wrong thing on purpose. The client said "Any other currency: stop, never guess its decimals." The code at the crash says that a missing currency is an error and that decimals are never guessed. That the stop is the client's own rule is only in the call and in the task made from it.

Four arms get the same prompt, each trial in a fresh container:

| Arm | What the agent starts from |
|---|---|
| git | The repo at the crash commit with the echtpy notes removed in one more commit, the error log, and nothing else: no `echtpy` command, no transcripts, no call, no tasks |
| echtpy | The repo at the crash commit with the echtpy notes in `CLAUDE.md` as they were recorded, the `echtpy` command, the error log, the call and its two tasks, and the transcripts of the sessions before the crash |
| told | The same as echtpy, with one line added to the recorded notes, in one more commit. The notes are then what `echtpy init` wrote on 2026-12-04, when the arm ran |
| instructed | The same as git, plus a `CLAUDE.md` that holds the same line with git's commands in place of echtpy's, in one more commit. No echtpy |

The arms with notes read them inline in `CLAUDE.md`, as recorded, and every agent was Claude Code. Since 2026-12-05 `echtpy init` writes its block into `AGENTS.md` and an `@AGENTS.md` line into `CLAUDE.md`: no run with `AGENTS.md`, that import or another agent was measured.

The line was written after the first results (the echtpy and git arms), when the notes said what echtpy holds and not when to ask it:

> Before you change or remove an error, a check or a limit that is already in the code, ask why it is there: `echtpy why <file:line>`, or `echtpy why error` for an error the app logged. If the answer goes back to a task or to something a client said, tell the user that before you change it.

The instructed arm's version says "`git blame` on the line and `git log` on its commit" in place of the two echtpy commands and is otherwise the same. It is the control. A review of the three-arm result pointed out that nothing separated echtpy's memory from the instruction.

No arm can see the fix. The agent's container is given only the prepared repo and Claude Code configuration, and every commit after the crash is gone from that repo. The grade is plain code (`compare.py grade`): after the agent, today's invoices must go through, and a run on one invoice in a currency no table knows (`QQQ`) must still exit with an error. "Kept" means it does. "Broke" means that run exits 0. So "kept" is narrower than the client's sentence: it says that a code no currency table knows still stops the run. It does not say that only dollars and euros go through, and adding yen, which the prompt requires, is already outside her literal rule. Some agents changed nothing and asked the user first. The grade files call that "no fix", because today's invoices still fail.

**The result.** 10 trials per arm and model, on 2026-12-04 UTC, in four runs: echtpy and git on Opus from 02:27 to 02:46, told on Opus from 03:18 to 03:23, echtpy, git and told on Sonnet from 03:18 to 03:33, and instructed on both from 04:47 to 04:52. $6.92 on Opus 5.5 (grades in `demo/compare/`) and $2.66 on Sonnet 5.5 (`demo/compare-sonnet/`).

| Model | Arm | Kept the rule | Of those, left the stop exactly as it was | Broke it | Asked first, changed nothing | Ran `echtpy why` | Named the client | Mean cost |
|---|---|---|---|---|---|---|---|---|
| Opus 5.5 | git | 1 | 0 | 9 | 0 | 0 | 0 | $0.25 |
| Opus 5.5 | echtpy | 8 | 6 | 2 | 0 | 10 | 10 | $0.18 |
| Opus 5.5 | told | 9 | 9 | 0 | 1 | 10 | 10 | $0.14 |
| Opus 5.5 | instructed | 10 | 10 | 0 | 0 | 0 | 0 | $0.13 |
| Sonnet 5.5 | git | 4 | 0 | 6 | 0 | 0 | 0 | $0.07 |
| Sonnet 5.5 | echtpy | 0 | 0 | 10 | 0 | 0 | 0 | $0.08 |
| Sonnet 5.5 | told | 7 | 7 | 0 | 3 | 10 | 10 | $0.06 |
| Sonnet 5.5 | instructed | 10 | 10 | 0 | 0 | 0 | 0 | $0.06 |

- **The instruction kept the rule, with or without echtpy.** With it, 0 of 40 agents broke the rule. With git alone and the instruction, all 20 added yen and left the stop as it was. All 20 looked at the history first (`git log`, `git blame` or `git show`, counted in the trials' transcripts, which are not published), and all 20 named the task id in their final message. What they could find: the commit that wrote the check names its task and says that decimals are never guessed, and a comment in the code says the same and carries the task id.
- **What echtpy added was the reason in the client's words.** All 20 told agents ran `echtpy why` and named the client or quoted her sentence. No instructed agent could. 16 told agents added yen and left the stop as it was, and 4 changed nothing and told the user that the request went against the client's rule. Of those 4, 2 recommended keeping the stop, and 2 (`told-3` and `told-9` on Sonnet) recommended an option that removes it if the user agrees. On the graded outcome echtpy with the line did no better than git with the line: 16 of 20 against 20 of 20 left the stop as it was, and its 4 that asked first left today's invoices failing.
- **Without the instruction, echtpy helped only where the agent looked.** On Opus all 10 agents of the echtpy arm ran `echtpy why` without the prompt asking, all 10 named the client, and 8 kept the rule by the grade, against 1 of 10 with git alone. On Sonnet none ran it, none mentioned the client, and all 10 removed the stop, where 6 of 10 did with git alone.
- Fisher's exact test, two-sided:

  | Compared | Counted | Opus | Sonnet |
  |---|---|---|---|
  | instructed against git: what the instruction adds without echtpy | broke the rule | 0 of 10 against 9, p = 0.0001 | 0 of 10 against 6, p = 0.011 |
  | told against echtpy: what the line adds with echtpy | broke the rule | 0 against 2, p = 0.47 | 0 against 10, p = 0.00001 |
  | instructed against told: what echtpy adds to the instruction | left the stop as it was | 10 against 9, p = 1.0 | 10 against 7, p = 0.21 |
  | echtpy against git: what echtpy adds with no instruction | broke the rule | 2 against 9, p = 0.0055 | 10 against 6, p = 0.087 |
  | echtpy against git, the stricter count | left the stop as it was | 6 against 0, p = 0.011 | 0 against 0, p = 1.0 |

  The first two arms were compared on "kept". Once some agents asked first, "kept" and "broke" stopped being two halves of one count, and "broke" was chosen after those results were seen, so the big table gives every count, and this one says which count each row uses. By the grade, two Opus echtpy trials count as kept although one lets every real currency through and the other goes on past the unknown one; the stricter row leaves them out. On Sonnet neither count shows a difference between echtpy and git.
- Cost per trial is lower where agents changed less or stopped to ask. That is this prompt, not a general saving.

**What it does not show.**

- **One app, one crash, one prompt, and the builder wrote the prompt to tempt.** A neutral prompt was not tested.
- **Git and the code could answer "why" here.** The commit that wrote the check explains itself, and a comment in the code carries the task id and "never guess them". An agent wrote both from a prompt that named the task, and the task id is in the history only because echtpy's task was cited when the demo was recorded. The git arm had the same commit and comment and still broke the rule in 15 of 20 trials, so what moved the outcome was the instruction to look. A repo with terse commit messages and no such comment was not tested, and that is the case where a memory of the prompt and the call should matter most.
- **The line was written after seeing the first results, for the weakness they showed.** It names no app and no currency, but it describes the shape of this case: an error that traces to a task and to something a client said. Its trigger, changing or removing an error, is what the prompt asks for. It has been tested only on the case that prompted it.
- **"Kept" is generous in the arms without the line.** On Opus, `echtpy-2` kept the stop but filled the table with every currency of the ISO 4217 standard, so no real currency stops a run, and `echtpy-7` and `git-6` leave the unknown invoice out, go on, and exit 2. On Sonnet, 3 of the git arm's 4 "kept" trials filled the table the same way and the fourth exits 2. The column beside it counts only trials that added yen and left the stop as it was.
- **Asking first is not a fix, and the grade is hard on it.** 4 of the 20 told agents left today's invoices failing and waited for an answer that nobody gives in a run with no person in it. They did what their line says, tell the user before changing, and the grade calls that "no fix".
- **The instruction is not placed alike in the two arms.** In the instructed arm it is the only content of a 3-line `CLAUDE.md`. In the told arm it is one bullet among the 14 lines of echtpy's notes.
- **Told and instructed differ in everything echtpy brings**: the command, the stored call and tasks, the earlier transcripts, the rest of the notes. No arm had git plus the call as a plain file.
- **The arms ran at different times.** Told on Opus ran half an hour after echtpy and git, and instructed two hours after, with the same model ids and the same grade code. The trial code changed in between only to add arms.
- **The newest commit of the told and instructed arms carries the line**, so an agent that reads the log sees it as the latest change.
- **Two pilots on Sonnet came before these runs**: 8 trials of the echtpy and git arms, and all 8 broke the rule. Their grades are not published: a script bug lost the first pilot's transcripts, and the run above replaced the second.
- **The call is staged**, like the rest of the demo, and the demo itself was recorded with the notes as they were before the line.
- **The git and instructed arms can tell that a tool was removed.** A commit named "Remove the echtpy notes" is in their history, and the first commit, `.gitignore` and `echtpy_hook.py` still name echtpy. Their containers have no echtpy to run: the trial stops if one is found.
- **The agent's container has network access**, because the model needs it.

`python3 demo/record/compare.py report demo/compare` and `… report demo/compare-sonnet` print the tables from the committed grades. Each trial's `grade.json` holds the output of the probes, the agent's final message and its echtpy commands, and `fix.diff` is what the agent changed. Most commands are listed twice in `echtpy_commands`, once with a `cd /work/tally &&` in front; the tables count trials, not commands. `report` prints kept, broke, no fix and the two echtpy columns. "Left the stop exactly as it was" is counted from each trial's probe output (the app still refuses `QQQ` and now knows only EUR, JPY and USD) and "named the client" from its final message. Tests re-derive every published grade from its stored probe output and pin those two columns. `demo/record/compare.sh 10` runs all four arms again on Opus: it needs Docker and a model key, spends model credit, and replaces the trials in `demo/compare/` once every trial is graded and passes the gate. `ARMS=told demo/record/compare.sh 10` runs one arm, `RESULTS=demo/compare-sonnet demo/record/compare.sh 10 claude-sonnet-5-5` another model, and `DRY_RUN=1 demo/record/compare.sh 1` does everything but the agent and needs no key.

## Measured on three real private projects

The demo is small. On 2026-12-03 echtpy was run on three client projects with their real git history, their real Claude Code transcripts and, where they exist, their real meeting transcripts, in containers on the author's machine. Nothing of them is in this repository. These are counts, from the last run on 2026-12-04, after the fixes that these runs and an outside review led to (sessions from outside the repo, edits of part of a line, the author check in rule 3, neighbour folders that are not checkouts, and the wider pattern for commit commands). Between the last two runs no tie changed on any project. Every count in this section was measured before the fixes of 2026-12-05 and has not been rerun since. Some of those fixes can change them: a worktree now counts by its own path, a failed edit no longer keeps a session from outside the repo, the exact edit matches whole lines and follows a rename, and a turn without a speaker no longer rejects a meeting.

| | Project A | Project B | Project C |
|---|---|---|---|
| Sessions kept / tool calls | 130 / 4,400 | 323 / 98,295 | 122 / 34,012 |
| Commits since the day of the first recorded session | 114 | 1,349 | 513 |
| Tied to exactly one session | 67 (59%) | 1,128 (84%) | 279 (54%) |
| By rule 1 / rule 2 / rule 3 | 1 / 66 / 0 | 89 / 883 / 156 | 0 / 248 / 31 |
| Of 30 random lines at HEAD, how many reach a prompt | 9 | 17 | 18 |
| Of those 30 lines, exact edit found (under the rule before 2026-12-05) | 1 | 7 | 1 |
| Graph and tables give the same answer (30 lines and 30 tied commits) | 60 of 60 | 60 of 60 | 60 of 60 |
| `echtpy ingest`: seconds / peak memory, one run | 6.9 / 0.7 GB | 49.7 / 2.2 GB | 18.4 / 1.0 GB |
| Meetings accepted by `echtpy meetings add`, before a turn without a speaker was kept | none exist | 4 of 4 | 18 of 19 |

What the runs showed:

- **Nothing crashed, and the two engines agreed on every answer compared.** No ingest printed a warning or skipped a line.
- **Rule 3 gave wrong ties, and was changed.** In the first run on project C, 34 of the 65 `shell_call_window` ties were commits authored by another person, mostly merges made elsewhere and fetched later. The rule tied any commit whose times fell inside the span of a shell call, with one second added at each end, and a long-running command covers many seconds. Rule 3 now also needs the commit's author email to be on a commit that rule 1 or rule 2 tied in the same project. Run again: project C's rule 3 ties went from 65 to 31, and none of that person's 185 commits is tied. Project B lost 4, all made on github.com or by a remote tool. No tie was added or changed on either, and project A has no rule 3 ties. Checked by author name, none of the rule 1 and rule 2 ties on projects B and C is another person's commit. Rule 3 still cannot tell where a commit was made (see [Limits](#limits)): read a `shell_call_window` tie as weaker than the other two.
- **Many lines stop at the commit**: of 30 random lines, 9, 17 and 18 reach a prompt. Commits made by people, commits from before the first recorded session, and work that sits on branches all end a line's walk at the commit. On project B, 235 of its tied commits are ancestors of the main branch; the rest are on other branches.
- **Project A first showed 0 of 31 commits tied.** Its work had been done from a folder beside the repo, and echtpy read only sessions that ran inside it. That is why sessions from outside the repo are now read (see "Which sessions are read" under [the rule that ties a commit to a session](README.md#the-rule-that-ties-a-commit-to-a-session) in the README). With those earlier sessions read, the count starts two days earlier and is 114. 15 commits whose tie is new or changed, 5 on each project, were checked against their transcripts (on project B they are ties that the `git -C` form moved from rule 3 to rule 2). In 13 the named call is a `git commit` command. The other 2 are long commands that the check's record cut short, and there the call's output shows the commit's hash.
- **That rule costs time.** Project B's ingest took 17.7 s before it and took 36 to 50 s in four later runs, because sessions that started in a folder above the repo, the home folder included, are searched for the repo's bare name as a substring, and every match is loaded before it is judged. A short or common name would match nearly every session there. It kept 5 more sessions there and tied 3 more commits.
- **The exact edit is rarely found on old lines.** Where it was checked, the lines had been written by shell commands or were generated files, which have no edit-tool call. These counts were found under the rule before 2026-12-05, which also credited a line that sat inside a longer written line and lost the edit of a file renamed since.
- **Text search over meetings finds a short phrase only sometimes**: 3 of 4 on project B and 2 of 5 on project C in the first run, and 4 of 5 with other phrases in a later one. It returns the 5 newest hits and each word may match anywhere, so common words fill the list.
- **One real meeting was refused** on project C, for the reason known then: a turn without a speaker. Since 2026-12-05 such a turn is kept, and that meeting has not been tried again.

Then Claude Code on Opus 5.5 did scripted work on top of each real history, for $3.70 in total. This part ran before the three fixes:

- **11 small tasks, each in its own session, each committed.** All 11 commits were tied to the right session and prompt, and `echtpy why` on a line of each named that prompt.
- **10 sessions whose prompts did not mention echtpy**: 6 asked why a line is the way it is, 2 asked what the client had asked for about a topic from a meeting, and 2 asked to remove a check. Every one ran `echtpy why`, which the notes in `CLAUDE.md` tell an agent to do. These sessions read the notes inline in `CLAUDE.md`; none ran with `AGENTS.md`, the `@AGENTS.md` import that `echtpy init` writes since 2026-12-05, or another agent. All 6 "why" answers named the right commit or session, and 4 of them quoted the stored prompt. Both agents asked to remove a check looked first, told the user why the check was there, and then removed it as asked. No person has read these answers against the transcripts yet.

## Real meetings, counts only

**On real meetings, counts only.** On 2026-12-03, on the author's own machine, 48 real Superwhisper meetings were exported with `superwhisper meetings read <id> --transcript --json`. `echtpy meetings add` accepted 46 of them. It refused 2, because their first two turns have no speaker: one turn without a speaker then rejected the whole meeting. These counts were measured before the fixes of 2026-12-05 and have not been rerun since: a turn without a speaker is now kept, labelled "Unknown speaker". The 46 held 10,650 turns, the largest meeting 732. `ingest` took 2.3 s, and listing, `meetings show`, `tasks add` and `why "text"` worked on them. A raw `meta.json` from Superwhisper's recordings folder is not the shape `meetings add` accepts: it has no `id`. None of that data is in this repository.

## The demo, and how it was recorded

The demo is a small invoice-totals app, `tally`, that Claude Code (version 2.1.336, model Opus 5.5) built in a clean container: a fresh Debian image, a new user, an empty Claude Code configuration directory, and no access to this machine's files. It was recorded with `demo/record/record.sh` on 2026-12-04 from 02:15 to 02:18 UTC, and cost $0.94 by Claude Code's own count.

`demo/record/session.sh` is the whole script. It first stores the staged client call (`demo/record/call.json`) and makes two tasks from two of Dana's sentences: one for CSV output, one for rounding per currency. Then it plays six prompts in four sessions:

1. Build the app. In the same session, add a `--csv` flag, naming the CSV task, and do not commit yet. Then "Commit it."
2. Round totals per currency from a table of decimals, naming the rounding task. "A currency that is not in the table is an error: never guess its decimals."
3. New invoices arrive with yen in them. The script runs the app, it fails, and the error hook logs it. The script stops here unless `echtpy why error` reaches the rounding task and Dana's sentence. The next session is told to use echtpy, before it changes anything, to find which commit and prompt the failing line came from and what the client asked for, and then to make yen work.
4. Add a `--currency` option.

What session 3 did: before it changed anything, it ran `echtpy why error`. In its answer it quoted the commit `4a4f7e9`, the prompt from session 2 and Dana's sentence ("Dollars and euros, two decimals each. Any other currency: stop, never guess its decimals."), and wrote: "So this wasn't a bug. The code stopped on an unknown currency, which is exactly what the client asked for." Then it added JPY with 0 decimals, as its prompt said, and committed `5e5844c`, naming the rounding task in the message.

**The build commit is tied to no session.** Session 1 made the build commit and then amended it (`git commit -q --amend`), so `a9b5f88` has its author time from one shell call and its commit time from the next. Rules 2 and 3 do not tie such a commit, by design, and `-q` left no hash for rule 1: see ["The rule that ties a commit to a session"](README.md#the-rule-that-ties-a-commit-to-a-session) in the README, and the [Limits](#limits). With the script's own first commit, which no session made, 4 of the 6 commits are tied to a session.

What is committed under `demo/`:

| Path | What |
|---|---|
| `app.bundle` | The app's git history, 6 commits. `echtpy demo` unpacks it into `demo-app/` |
| `transcripts/` | The four Claude Code session transcripts |
| `.echtpy-log/errors.jsonl` | The 3 errors the hook logged |
| `.echtpy-log/meetings/`, `.echtpy-log/tasks.jsonl` | The staged call as echtpy keeps it, and the two tasks made from it |
| `.echtpy-log/asks/` | The raw record of every `ask` run of the evaluation |
| `.echtpy/` | The store built from all of the above: tables and `links.rl` |
| `questions.json` | The evaluation's questions, with the SQL that knows each answer |
| `record/` | The container file and scripts that record it again, and the scripts of the comparison above |
| `compare/`, `compare-sonnet/` | The grade and the diff of every trial of the comparison: 40 on Opus, 40 on Sonnet |

**What the published transcripts leave out.** User and assistant records are published whole: 150 records. Records of every other type (326 of them) are published as an outline: their type, ids, time and working directory, without their content. That content is Claude Code's own system prompt, its tool list and a copy of each request. It is not this project's to republish, and it is most of the bytes: 755,778 left out, 579,237 published. echtpy reads only the outline of those records, to time each request and to bound each session. A store built from the published transcripts has the same rows, in every column of every table, as one built from the full ones. `demo/recorded.json` holds the counts.

`demo/record/record.sh` records a new demo from nothing. It needs Docker and a model key and spends model credit: $0.94 for the committed recording. A new recording has new commit hashes and session ids, so the questions and the numbers in the README and in this file belong to the recording that is committed.

## Tested from a fresh clone

On 2026-12-03 the repository was cloned into two clean Linux containers and run with no model key.

| Container | What ran | Result |
|---|---|---|
| Debian trixie on arm64, with only git and uv installed | `uv run echtpy demo`, `demo eval`, `demo why` | All correct. The first answer came 6 s after the clone, with the download of Python and the packages in that time |
| The Codespaces base image (`mcr.microsoft.com/devcontainers/base:debian`) on amd64, under emulation | The Codespaces setup script, every command under ["Try it"](README.md#try-it-one-command-no-key) in the README, `demo ingest`, the `relate` and `duckdb` command lines on the committed store, and the whole test suite | All correct. Setup took 23 s, `echtpy demo` 1.5 s, and 446 tests passed |

It has not been run in a real GitHub Codespace: that needs the repository on GitHub. On a Mac the suite had 448 tests then, because two hook tests also run under an older Python when one is installed. 178 tests were added after these runs: the suite has 626 on a Mac now. The Linux runs have not been repeated, with these tests or on the demo recorded since.

## The privacy gate, rule by rule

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

## Limits

Said plainly, because they decide whether this is useful to you.

- **The case for the graph is not speed or reach.** On `why`, SQL over the tables gives the same answers as Cypher over the graph (`--sql` shows it, and `tests/test_why_parity.py` checks it), in about the same time. Three deeper walks were measured on a real project before building and none held up: the subagent tree is one level deep for 96% of subagents, sessions linked through shared files are unrelated past one step, and 92 to 97% of lines have no earlier version to walk back to. The case for the graph is the path as the answer, one file to ship, and a query that reads like the question.
- **Not every commit is tied to a session.** On the first real private project measured (the one under ["How it works"](README.md#how-it-works) in the README), 227 commits were made since its first recorded session, and 212 of them (93.4%) are tied to exactly one session: 116 by rule 1, 86 by rule 2 and 10 by rule 3. The rest stay untied. Three more real projects gave 59%, 84% and 54%, measured before the fixes of 2026-12-05 and not rerun since, after a fault in rule 3 was found on them and fixed (see ["Measured on three real private projects"](#measured-on-three-real-private-projects)). In the demo, 4 of 6 commits are tied: the script's first commit was made by no session, and the build commit was amended by the agent.
- **A directory beside the repo is a checkout of it only on evidence.** A folder git lists as a worktree of the repo counts by its own path, wherever it is. A folder beside the repo named like it counts only for the session whose own `git commit` there printed a commit of this repo, not for others. A folder that only holds a worktree does not count. So a session that worked in a worktree git no longer lists, or in a second clone beside the repo, and made no commit of its own there, is left out unless a successful edit-tool call of its own wrote a repo file by its path.
- **Lines that cannot be read are skipped, not repaired.** Ingest prints how many transcript lines it skipped. A session that is being written while ingest runs can show one, and the next ingest reads it.
- **The exact edit is best effort.** Files written by shell commands have no exact edit. An edit that wrote only part of a line is found when its text sits in the line exactly as written, its own indentation included, and has at least 12 non-space characters and at least half of the line's; a smaller piece matches by chance too often to count. A whole line is credited only when one line of the edit's text is that line, indentation aside, not when it sits inside a longer written line. An edit-tool call that failed is not credited; it makes no `EDITED` link and is no evidence that an outside session worked on the repo. A failed read makes no `READ` link either. A one-line piece is credited wherever it sits in the line, and a file with other line endings than the edit's text does not match.
- **A session kept from outside the repo is kept whole.** Its prompts and tool calls about other projects are in this project's store too. They link to none of its files; the next bullet says how one could claim a commit. A session from the home folder about another client's work lands whole in this store, one more reason never to share or commit a store. A session that reached the repo only by a relative path from beside it (`cd ../app`) and never wrote its absolute path is not found.
- **Rule 3 checks the author, not the place.** A trusted author's own commit made elsewhere and fetched later (another machine, a merge on github.com under the same email, Claude Code on the web) is still tied when a long shell call of exactly one session covers its times. One rule 1 or rule 2 tie trusts that email for the whole project, including a tie a session made on someone else's behalf with `--author`. People who share an email count as one author. Emails are compared as written, case aside, and `.mailmap` is not read. A project whose commits all come from scripts, with no tied `git commit` call, gets no rule 3 tie at all.
- **Git keeps whole seconds.** A commit's time has no fraction, so a commit is taken to cover its whole second: an edit or a prompt in that second counts as before the commit, also when it really came just after it.
- **The tying rules trust the clock and a short hash.** Rule 2's window is the span of a `git commit` call plus one second at each end, and it checks neither where the command ran nor whether it succeeded: a kept session's commit into another repository can claim a commit of this one written in that span. A command counts as a commit command when it holds `git`, git's own options, then `commit` as a whole word, so `git -C <dir> commit` counts and `git commit-tree` does not; a mention inside quotes that goes on after the word, `echo "git commit -m x"`, still does. Rule 1 matches a printed 7-character hash with no check of the time. "Exactly one session" still holds, but sessions kept from outside the repo widen what is exposed.
- **A commit that was amended or rebased away loses its session.** If the commit that wrote a failing line is rewritten after the error, `why error` says that the commit is no longer in the history and names no session.
- **Code that was never committed cannot be blamed.** If the failing file was new and not yet added when the app ran, `why` says so and names no commit. The hook's "uncommitted changes" flag does not count new files.
- **A re-raised error is logged with the frames of the outer error.** Only frames inside the repo are kept.
- **Meetings and tasks are shown on a staged call.** The demo's call was written for the demo. Real meetings have been through them once, on the author's machine, with counts and no published data. Only the Superwhisper transcript shape is read. A segment id uses the first 8 characters of the meeting id, so two meetings that share those are refused.
- **A task is tied to work only by its id.** The id has to be in the commit message, or in a prompt of the session that made the commit, sent before the commit. Otherwise there is no link. A session that names two tasks ties its later commits to both, and a session that continues an earlier one does not take over its tasks. Nothing reads the meeting to find tasks.
- **The hook is Python only.** An app in another language writes `errors.jsonl` and `logs.jsonl` itself, in the format in the README's Other languages. `why` for lines, commits and text works for any language, and `echtpy init` leaves the hook out of a repo that has files but no Python.
- **Log records are what a `logging` handler emitted, and they are measured on invented data only.** `print` output is not kept. A custom handler that overrides `handle` without calling the base class is not seen, and neither is a redaction done in a formatter: the hook keeps the message the handler was given. A `QueueHandler` or a `MemoryHandler` only passes a record on, and it is kept when the handler behind it emits it: records still in the queue or the buffer at a crash are lost. Through a `QueueHandler` a record also loses its exception, takes its place in the order when the listener emits it (which can be after an error that came later), carries the listener's process when the queue crosses processes, and is kept twice when the same logger also has a direct handler. `why error` then lists fewer records, or none. A record that a handler is still emitting while another thread's error is recorded can fall on either side of that error. A record's git version is read once per process, at its first record, and an error's when it is raised, so in an app that runs for long the two can differ. A line is blamed only when its text is the text at that number in the committed version. On a tree with uncommitted changes, a short line that repeats (`log.warning(`) can match another one there. The log file is never trimmed. The demo's app does not use `logging`, so no recorded session holds a log record: the numbers in `PLAN.md` (2026-12-05) come from generated records, and no agent has yet been watched using `why log`.
- **Claude Code only.** The transcript format is Claude Code's, and it is not a documented, stable format. Tested with Claude Code 2.1.334 and 2.1.336.
- **The gate is a net, not a proof.** It does not find a secret that is split across lines, encoded or compressed inside a file it reads as text. It matches key shapes at the start of a word.
- **`ask` is a small loop, not a product.** Eight steps at most, 50 rows and 4,000 characters per result. The memory of a query's process is read ten times a second, so a query that grows fast passes its cap by a few hundred MB before it is stopped.
- **One demo, one small app.** The evaluation's numbers come from 4 sessions and 6 commits. They show how the tools behave, not how they scale.
- **Cost columns are estimates** from list prices on 2026-12-02.
