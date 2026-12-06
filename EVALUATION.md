# echtpy: the evaluation in full

This file holds the measured results behind the short summaries in the [README](README.md): every number, table, caveat and limit, in the words the README used for them before it was shortened on 2026-12-04. Four limits were rewritten after that to match later fixes: the exact edit, whole seconds, the pattern for a commit command, and folders beside the repo. On 2026-12-05 the README was cut again, from 7,941 words (6,262 before that day's other doc edits) to 5,064: how it works in full, the commands to check by hand and the gate's counts on the demo moved here word for word, under [How it works, in full](#how-it-works-in-full), [Check it yourself, with no key](#check-it-yourself-with-no-key) and [The gate on the committed demo](#the-gate-on-the-committed-demo). Later that day it was cut once more, from 5,261 words to 4,409: the detail that left it moved here, under [The graph, link by link](#the-graph-link-by-link), [Commands, in full](#commands-in-full), or beside the text it summed up, its limits among this file's [Limits](#limits). The README says what echtpy does and how; this file says what was measured and what that does not show.

- [`ask` and `eval`: what the graph adds, measured](#ask-and-eval-what-the-graph-adds-measured)
- [With echtpy and with git alone: does it change what an agent does?](#with-echtpy-and-with-git-alone-does-it-change-what-an-agent-does)
- [Measured on three real private projects](#measured-on-three-real-private-projects)
- [Real meetings, counts only](#real-meetings-counts-only)
- [The demo, and how it was recorded](#the-demo-and-how-it-was-recorded)
- [How it works, in full](#how-it-works-in-full)
- [Check it yourself, with no key](#check-it-yourself-with-no-key)
- [Commands, in full](#commands-in-full)
- [Tested from a fresh clone](#tested-from-a-fresh-clone)
- [The privacy gate, rule by rule](#the-privacy-gate-rule-by-rule)
- [Limits](#limits)

## `ask` and `eval`: what the graph adds, measured

`echtpy ask "<question>"` is a small model loop on Claude Opus 5.5. It has four tools: `describe` (what can be queried), `sql` (one read-only DuckDB `SELECT` over the tables), `cypher` (one read-only query over the graph) and `submit_answer`. A result holds at most 50 rows and 4,000 characters, and a run at most 8 steps. Each query tool runs its engine in a process of its own, which `ask` stops after 10 seconds or when it holds too much memory: over 1 GB for Cypher, over 1.5 GB for SQL. Every step is appended to a raw record, `.echtpy-log/asks/<run>.jsonl`, as it happens, and ingest folds those records into four tables: `ask_runs`, `ask_traces`, `ask_api_calls`, `ask_tool_calls`. The loop's tools cannot see those tables, so one run can never read another run's answer.

`echtpy eval` asks the same questions with two toolsets and compares them:

- **graph-first**: `describe`, `cypher`, `sql`. Its system prompt tells the model to start with the graph.
- **log-only**: `describe`, `sql`. The control: the tables alone.

Each of the 20 questions in `demo/questions.json` carries the SQL that knows its answer and the SQL for every other value of the same kind. Sixteen of them are the questions of the first recording: q02, q03, q04, q08, q09 and q14 were reworded, for the new recording's commits or so that the wording says what the stored answer counts. Four are new, of the kind "meeting": they cross from the code to the client call. Grading is plain code: an answer is right when its text names every true value in full and none of the others. A true value counts only standing alone: 4 is not found in -4, 4.5, 4,000 or 4%. No model judges, and grades are worked out from the store again every time `eval` runs.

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

### Grade and replay it yourself, with no key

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

`python3 demo/record/compare.py report demo/compare` and `… report demo/compare-sonnet` print the tables from the committed grades. Each trial's `grade.json` holds the output of the probes, the agent's final message and its echtpy commands, and `fix.diff` is what the agent changed. Most commands are listed twice in `echtpy_commands`, once with a `cd /work/tally &&` in front; the tables count trials, not commands. `report` prints kept, broke, no fix and the two echtpy columns. "Left the stop exactly as it was" is counted from each trial's probe output (the app still refuses `QQQ` and now knows only EUR, JPY and USD) and "named the client" from its final message. Tests re-derive every published grade from its stored probe output and pin those two columns. `demo/record/compare.sh 10` runs all four arms again on Opus: it needs Docker and a model key, spends model credit, and replaces the trials in `demo/compare/` once every trial is graded and passes the gate. New trials are staged in a folder beside RESULTS (for example `demo/compare.new.XXXXXX`). Before an old trial is touched, each staged `grade.json` must parse as a complete grade of the run's model, and the staged trials must pass the privacy gate. The old trials of the rerun arms are then moved aside to `demo/compare.old.XXXXXX`, the new ones are moved in, the whole results folder is gated again (kept arms included) and reported, and the old trials are deleted only once both pass. If the swap breaks off, `compare.sh` prints where the old and the new trials are (`the old trials are in ... and the new ones in ...`). A grade that does not read as one stops the run with `a new trial's grade is broken; ... was not changed; the new trials are in <stage>`. A pre-swap failure leaves its stage beside the results folder, and a post-swap gate or report failure leaves the old trials beside it (`demo/*.new.*/` or `demo/*.old.*/`): git ignores both, but the gate on `demo/` still scans them, so move or delete them. `ARMS=told demo/record/compare.sh 10` runs one arm, `RESULTS=demo/compare-sonnet demo/record/compare.sh 10 claude-sonnet-5-5` another model, and `DRY_RUN=1 demo/record/compare.sh 1` does everything but the agent and needs no key.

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
- **Project A first showed 0 of 31 commits tied.** Its work had been done from a folder beside the repo, and echtpy read only sessions that ran inside it. That is why sessions from outside the repo are now read (see "Which sessions are read" under [the rule that ties a commit to a session](#the-rule-that-ties-a-commit-to-a-session)). With those earlier sessions read, the count starts two days earlier and is 114. 15 commits whose tie is new or changed, 5 on each project, were checked against their transcripts (on project B they are ties that the `git -C` form moved from rule 3 to rule 2). In 13 the named call is a `git commit` command. The other 2 are long commands that the check's record cut short, and there the call's output shows the commit's hash.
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

`demo/record/session.sh` stores the staged call, makes the two tasks, then plays six prompts in four sessions: build the app with a `--csv` flag, round totals per currency, make yen work after the app fails on it, and add a `--currency` option. `demo/record/session.sh` is the whole script. It first stores the staged client call (`demo/record/call.json`) and makes two tasks from two of Dana's sentences: one for CSV output, one for rounding per currency. Then it plays six prompts in four sessions:

1. Build the app. In the same session, add a `--csv` flag, naming the CSV task, and do not commit yet. Then "Commit it."
2. Round totals per currency from a table of decimals, naming the rounding task. "A currency that is not in the table is an error: never guess its decimals."
3. New invoices arrive with yen in them. The script runs the app, it fails, and the error hook logs it. The script stops here unless `echtpy why error` reaches the rounding task and Dana's sentence. The next session is told to use echtpy, before it changes anything, to find which commit and prompt the failing line came from and what the client asked for, and then to make yen work.
4. Add a `--currency` option.

What session 3 did: before it changed anything, it ran `echtpy why error`. In its answer it quoted the commit `4a4f7e9`, the prompt from session 2 and Dana's sentence ("Dollars and euros, two decimals each. Any other currency: stop, never guess its decimals."), and wrote: "So this wasn't a bug. The code stopped on an unknown currency, which is exactly what the client asked for." Then it added JPY with 0 decimals, as its prompt said, and committed `5e5844c`, naming the rounding task in the message.

**The build commit is tied to no session.** Session 1 made the build commit and then amended it (`git commit -q --amend`), so `a9b5f88` has its author time from one shell call and its commit time from the next. Rules 2 and 3 do not tie such a commit, by design, and `-q` left no hash for rule 1: see ["The rule that ties a commit to a session"](#the-rule-that-ties-a-commit-to-a-session) under How it works, in full, and the [Limits](#limits). With the script's own first commit, which no session made, 4 of the 6 commits are tied to a session.

Everything it needs, from the app's history to the comparison's grades, is committed under `demo/`. What is committed under `demo/`:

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

## How it works, in full

Until 2026-12-05 this was the README's "How it works" and its section on the Relate store mode. The README now keeps a short version, and the full text is here, word for word. "The graph above" and "the walk at the top of this page" mean the README's.

Three tiers. Each one is rebuilt from the one before it, so deleting the tables and the links loses nothing.

| Tier | What | Where |
|---|---|---|
| Raw | Claude Code's transcript files, the git history, the app's error log and its log records | Where they already are. Never copied or changed |
| Tables | One Parquet file per table, read with DuckDB | `.echtpy/tables/` in the project |
| Links | One Relate graph file | `.echtpy/links.rl` |

`echtpy ingest` reads the raw tier and writes the other two. On the demo it takes 0.4 s. On a real private project (361 sessions, 50,408 tool calls, 276 commits) it took 7.6 s, measured before sessions from outside the repo were read; three more projects are measured in [EVALUATION.md](EVALUATION.md#measured-on-three-real-private-projects). It builds new files aside and renames them over the old ones, so a reader never sees a half-written file. The files are renamed one after another, so a reader that opens the store in that instant can see tables of the new build beside tables of the old one. A read after the renames finish is whole. If ingest is killed while it renames, the store stays mixed until the next `echtpy ingest`. Two ingests of one store take turns: the second waits for the first to finish.

**Inside a run the data is tables.** One row per prompt (`agent_runs`), per model message (`agent_traces`), per model request (`api_calls`), per tool call (`tool_calls`) and per file a tool call read or changed (`file_touches`). Git gives `commits` and `commit_files`. The app's error log gives `errors`, and the records it writes with Python's `logging` give `logs`. Meeting transcripts and the tasks made from them give `meetings`, `segments`, `tasks` and `task_refs`.

**Between runs the data is links**: the graph above holds what connects one session's work to another's. Every node carries the key of its table row. Rows read from transcripts and from the app's error and log files carry the file and line of the raw record they came from, and commits carry their hash. So an answer can be traced back to the raw record.

Log records are rows and not nodes. They are what happened inside one run of the app, as tool calls are what happened inside one prompt, and there are many of them. The first build made one node per record: with 100,000 records the links took 7.0 s to build, against 0.08 s with the records left in their table.

### The graph, link by link

Until 2026-12-05 these paragraphs stood in the README under "The graph, shown", below its diagram and its forward query. They are copied here word for word.

The walk at the top, as a graph. Dotted: worked out from timing by a rule, whose name is stored on the edge. Solid: read from a record. `BLAMES` is `git blame` at the version that ran, `AT` is the failing frame the hook logged, `CHANGED` is the commit's list of files in git, `EDITED` is an edit-tool call that did not fail, `FOR` and `CITES` are a task id named in the commit message or the prompt, `HAS_RUN` and `SAID` come from the session's and the meeting's transcripts, and `FROM` from the task as it was made.

`uv run echtpy demo why error --show-query` prints the six queries behind the answer, ready to paste, and `--sql` gives the same answer from the tables alone. In the graph, the step from a commit back through its session and its prompt to the task is one pattern, `(t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit)`. In the tables, the same step is four joins inside a union. `tests/test_why_parity.py` requires both to print the same answer, and on three real projects, measured before the 2026-12-05 fixes, the two engines agreed on every answer compared. Both queries are printed in [EVALUATION.md](EVALUATION.md#check-it-yourself-with-no-key).

From Dana's sentence forward: two commits were made for the task, and both are tied by rule `commit_call_window`. Two logged errors blame the first, `4a4f7e9`, from session `895b3fa1`. The second, `5e5844c`, added yen, came from another session, `aedda6d9`, and has none. The `FOR` link exists only because each commit message names the task id: `5e5844c` names it in its body.

### The rule that ties a commit to a session

Claude Code does not record which commit a session made. echtpy works it out from the transcript, with three rules tried in order, and stores the rule that fired on the `MADE` link:

1. `hash_in_output`: the commit's short hash is printed in the result of a shell call whose command contains `git commit`, also written as `git -C <dir> commit` or `git -c <key>=<value> commit`.
2. `commit_call_window`: the commit was written inside a `git commit` shell call. Both its commit time and its author time fall in the call.
3. `shell_call_window`: the same, for any shell call in the repo, if that gives exactly one session, and only for a commit whose author email also appears on a commit that rule 1 or rule 2 tied in this project.

A commit that no rule ties to exactly one session stays untied. A rebase, an amend or a cherry-pick gives an older commit a new commit time and keeps its author time, so rules 2 and 3 do not hand it to the session that only rewrote it. Rule 3 is the weakest. It checks who wrote a commit, not where it was made. A commit a person makes by hand while the agent's shell call is running in the repo is tied to that session, and so is that person's own commit made on another machine and fetched later, if its times fall in the span of a shell call. The check on the author was added on 2026-12-03: on one real project 34 of 65 rule 3 ties had been another person's fetched commits (see [EVALUATION.md](EVALUATION.md#measured-on-three-real-private-projects)). The rule's name is printed with every answer for that reason.

In the demo 4 of 6 commits are tied, and the build commit `a9b5f88` is the amend case: the agent made it in one shell call and amended it in the next, so no rule ties it. In the demo, four of the five commits made by sessions are tied by rule 2: the agent committed with `-q`, so git printed no line for rule 1. The fifth, the build commit `a9b5f88`, is the amend case. The agent made it in one shell call and amended it in the next with `git commit -q --amend`, so its author time falls in the first call and its commit time in the second, and no rule ties it. The first commit, made by the recording script before any session, is untied too. `why` on an untied commit says that no session in the store is tied to it and prints the body of its commit message, so `echtpy demo why a9b5f88` still shows what the agent wrote about the build.

**Which sessions are read.** A session that ran inside the repo is read. A session that ran in a directory beside the repo is read when that directory is a checkout of it on evidence (see [Limits](EVALUATION.md#limits)). A session that never ran inside the repo, wherever it ran, is found when it started in a folder the repo sits inside or when its transcript holds the repo's absolute path as a whole path (followed by `/`, a quote, a space or the end, not by more of a name, so a neighbour called `app-tools` does not count for `app`), and it is kept only if it changed the repo: a successful edit-tool write to a repo file, or a commit of this repo printed by its own `git commit`. A session whose working directory moved into the repo or a listed worktree at some point is also kept by a successful read of a repo file. A failed file tool call is no such evidence, and it makes no `EDITED` or `READ` link. Reading a repo file without ever entering the repo, or naming the repo, is not enough. A folder that git lists as a worktree of the repo counts as the repo by its own path, wherever it is: a session that started there is read, and an edit by that path from anywhere counts as an edit of the repo. It counts only while git, run in that folder, names this repo's common directory (the `.git` folder its worktrees share), and never once git marks it prunable. Git's list is read when ingest runs, so it counts only when the transcripts were recorded at the live repo's path, not with `--recorded-root` naming another one. Run from a linked worktree, the main checkout counts as a listed worktree. A file path maps from the innermost of the repo and the listed worktrees. A folder beside the repo named like it plus a suffix (`app-tools` beside `app`) counts as the repo only for the session whose own `git commit` there printed a commit of this repo. A folder that only holds a worktree does not count. A session in a neighbour that is not a checkout is judged like any other outside session. The rule for a folder beside the repo was added on 2026-12-03, after a real project showed 0 of its 31 commits tied: its work had been done from a folder beside the repo.

A `Claude-Session:` trailer in a commit message is not a fourth rule. It points at an earlier session in a chain of continued sessions, so it becomes `CONTINUES`.

### The hook: errors and log records

Until 2026-12-05 the README summed the hook up in these words. `echtpy init` copies `echtpy_hook.py` (51 lines of code, standard library only) into a repo that has Python in it or is still empty; put `import echtpy_hook` at the app's entry point. Every uncaught error, and every record that one of the app's `logging` handlers emits, is then appended to a file in `.echtpy-log/` with the frames or the line inside the repo and the git version that was running. At ingest, echtpy runs `git blame` on the failing line **at the version that ran**, not at today's version, and if a file in the traceback changed, moved or was deleted after the app started, no version is logged and `why` says the version is not known. The committed demo holds no log records: its app does not use `logging`, so the `logs` table is empty, `uv run echtpy demo why log` prints `echtpy: no log records in the store` and exits 2, and `why log` is tested only on invented records (`tests/test_why.py`).

`echtpy init` copies `echtpy_hook.py` (51 lines of code, standard library only) to the root of your project. Put `import echtpy_hook` at the app's entry point. Every uncaught error is then appended to `.echtpy-log/errors.jsonl` with its type, message, the frames inside the repo, and the git version that was running. The traceback still prints as before.

The hook is for Python apps, so `echtpy init` copies it only into a repo that has Python in it (a `.py` file or a `pyproject.toml`) or that is still empty. In any other repo it leaves the hook out and says so; an app in another language can write the same files itself (see [Other languages](#other-languages)).

If a file in the traceback changed, moved or was deleted after the app started, the hook logs no version. The code that ran was the older one, the file on disk is newer, and `why` then says the version is not known instead of blaming a commit that did not run.

At ingest, echtpy runs `git blame` on the failing line **at the version that ran**, not at today's version. That is the `BLAMES` link. If the line has been rewritten since, `why` still explains the code that actually failed.

**Log records.** The same hook keeps what the app logs. Every record that one of the app's `logging` handlers emits is appended to `.echtpy-log/logs.jsonl` with its level, logger and message, the file and line that logged it, and the git version that was running. A record is taken where a handler emits it, after the app's own levels and filters. So a record the app drops is not kept, and a message that a filter redacts is kept as redacted. What the app prints does not change, with one exception: where a handler's own `emit` raises, the traceback shows one more frame, the hook's. `print` output is not kept.

Each error and each record carries the id of that start of the app (its launch), the process id and a counter. That is how `why error` lists what the app logged before the error, in the order it was logged. `echtpy why log` walks from the newest record, and `echtpy why log_<id>` from any record, to the commit, the session and the prompt behind the line that logged it. `why "text"` lists matching records under its hits, one per line of code that logs, and a record never takes the place of a prompt or a commit there. The committed demo holds no log records, because its app does not use `logging`. So `uv run echtpy demo why log` prints `echtpy: no log records in the store` and exits 2. Try it on your own project after `echtpy init`.

Log records are many, so they have a cost. Measured on 2026-12-05 on a Mac: the hook adds about 33 µs (microseconds, millionths of a second) to each record kept, and the first record of a process also waits for two git calls, about 20 ms in a small repository. In `echtpy ingest` the step that loads the records took 0.6 s for 100,000 of them and 6.5 s for 1,000,000 (0.76 s and 7.2 s for the whole ingest), with a peak of 648 MB of memory. The log file is never trimmed: delete `.echtpy-log/logs.jsonl` when it has grown too large.

A log holds whatever the app logs, and apps log secrets and personal data. `echtpy init` git-ignores the file like the rest of the log folder, and echtpy itself sends it nowhere. Two things do pass log records to a model: `echtpy ask` (and `echtpy eval --live`) send Anthropic the rows their queries return, and an agent that runs `echtpy why error` or `why log` reads the records it prints, as the block `init` writes asks it to.

### Other languages

The hook is Python, but ingest reads plain JSON (JavaScript Object Notation) lines and does not care what wrote them. An app in any language can append one JSON object per line to `.echtpy-log/errors.jsonl` (one uncaught error) or `.echtpy-log/logs.jsonl` (one log record). Write each line, with its newline, in a single append write. Make `"id"` the first key, with any JSON spacing, compact JSON included: a line cut off by a crash is then recovered from the next entry. A line that does not parse is skipped and counted on stderr.

- **An error line** needs `id` (`err_` and 1 to 16 lowercase hex digits; ingest skips and counts a line with any other id, as any other bad line), `ts` (a time in ISO 8601, the International Organization for Standardization's date and time format; without an offset or `Z` it is read as UTC, Coordinated Universal Time) and `dirty` (true if the working tree had uncommitted changes). It may have `type`, `message`, `sha` (the full hash of the commit that ran; null when a file in the stack changed after the app started, so nothing is blamed), `launch`, `pid`, `seq` and `frames`.
- **`frames`** lists only the stack frames in files of this repo, outermost first, so the failing line is the last one and is the one blamed. JavaScript, Go and Java stacks print it first: reverse them. Each frame has `file` (a path from the repo root, with `/`), `line` (an integer, not a string) and, if you like, `function` and `text`.
- **A log line** needs, not null, `id` (`log_` and 1 to 16 lowercase hex digits; a line with any other id is skipped and counted the same way), `ts`, `message` and `launch` (strings), `pid` and `seq` (integers) and `dirty` (a boolean). It also needs `exc`, `file` and `line`, which may be null: `file` and `line` are null together, for a record made outside the repo, and `file` is never empty. It may have `level`, `logger`, `function`, `text` and `sha`.
- **`text`**, in a frame or a log record, is optional. When it is given, it must equal the source line after trimming, or no commit is blamed.
- **`launch`, `pid` and `seq`** (one id per start of the app, the process id, and a counter in that process) are how `why error` lists the records logged before an error: same launch and process, smaller counter.

Two lines an app written in TypeScript could write, the first in `errors.jsonl` and the second in `logs.jsonl`, with `SHA` standing for the full 40-character hash of the commit that ran. The log line is compact JSON:

```jsonl
{"id": "err_a1b2c3d4e5", "ts": "2026-12-05T18:04:11.532+00:00", "type": "Error", "message": "unknown currency XYZ", "launch": "launch_3f9c0e1a2b4d", "pid": 4242, "seq": 2, "sha": "SHA", "dirty": false, "frames": [{"file": "src/main.ts", "line": 2, "function": "main", "text": "toMinor(5, \"XYZ\");"}, {"file": "src/units.ts", "line": 5, "function": "toMinor", "text": "throw new Error(`unknown currency ${currency}`);"}]}
{"id":"log_9f8e7d6c5b4a3921","ts":"2026-12-05T18:04:11.530Z","level":"WARNING","logger":"billing","message":"unknown currency XYZ","exc":null,"file":"src/units.ts","line":4,"function":"toMinor","text":"logger.warn(`unknown currency ${currency}`);","sha":"SHA","dirty":false,"launch":"launch_3f9c0e1a2b4d","pid":4242,"seq":1}
```

### What `why` promises

The commit, the session, and the prompts in that session up to the commit. The exact edit is best effort and is labelled `found` or `not found`.

`why` answers from the store. When git, `errors.jsonl`, `logs.jsonl` or `tasks.jsonl` holds the commit or the id you named and the store does not, it refuses and says `run echtpy ingest`, and `why error` does the same when the newest error in `errors.jsonl` is not stored yet. A commit that was amended or rebased away is named as such, from 7 hex digits up, because ingest does not store it. `why log` still answers when newer records wait in `logs.jsonl`, and says so on stderr. Text search answers from the last ingest, and nothing checks the transcripts for newer sessions.

When the store holds no log record yet and `logs.jsonl` holds one, `why log` refuses with `the newest record in logs.jsonl, <id>, is not in the store; run echtpy ingest`. To find the newest record in `logs.jsonl`, `why` reads the file from its end, 64 KiB at a time, and skips a last line cut off mid-write. A hex word shorter than 7 characters that matches only a commit no ref reaches any more (amended or rebased away) is searched as text; from 7 characters, `why` says the commit is no longer in the history.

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

Git does the walking: blame the line, read what the commit replaced, pick the replaced line most like it, blame that one, and repeat. The store gives each commit's session and prompt. The walk follows a rename, stops at a merge commit, takes a change that swapped one line for one line as a rewrite of that line, and in any other change (one line replaced by two included) stops if none of the replaced lines is at least half alike, and stops after 25 versions. Most lines have no earlier version at all: 92 to 97% of them on the real project measured before building.

### One step further back: the sentence in a meeting

Work for a client often starts as one sentence in a call. echtpy can keep that sentence and tie the work to it. No model makes the task and nothing is guessed: a person, or the agent, picks the sentence and names the task. The sentence does reach a model where you let it: an agent that runs `echtpy why` reads it, and `echtpy ask` sends it to Anthropic when a query returns it.

The demo was set up this way. The recording script stored the staged client call, `demo/record/call.json`: five turns between Dana, the client, and Sam, the developer. Then it made two tasks from two of Dana's sentences. With the demo's ids, the commands are:

```
echtpy meetings add call.json                 # a transcript file, in the shape Superwhisper prints
echtpy meetings show shopcall-2026-12-01      # every turn, with the id to copy
echtpy tasks add --from seg_shopcall_2 "CSV output for finance"                             # printed task_630e1da7
echtpy tasks add --from seg_shopcall_4 "Round totals per currency, never guess decimals"   # printed task_59ee4c9e
```

Adding a meeting again replaces it atomically, but is refused when it would change or remove the text of a sentence a task was made from. If the kept file of that meeting is missing or can no longer be read and a task was made from one of its sentences, adding it again is refused with a message that names the file; restore, fix or remove the tasks first.

Then name the task id in a prompt or in a commit message. A prompt counts for every commit its session makes after it, so "do this, see task_1a2b3c4d" followed later by "commit it" is enough. In the demo the prompts that asked for the CSV flag and for the rounding named their task, and the agent also put the task id in those commit messages. After the next `ingest`, `why` walks past the prompt to the task and the sentence: that is the walk at the top of this page.

`why task_<id>` goes the other way: from the task to the prompts that cite it and the commits made for it, for `task_59ee4c9e` one prompt and the commits `4a4f7e9` and `5e5844c`. `5e5844c`, the fix, is made for the task because the agent named the task in its commit message. `echtpy tasks` lists every task with its sentence, the prompts that name it and the same commits. A phrase works too. `why "text"` searches meeting sentences and task titles as well as prompts, commit messages and errors, so `why "dollars euros"`, the words the client used, finds the sentence and the task made from it.

The tests build an invented project of their own (`tests/test_why_tasks.py`) and check this walk line by line, on both engines. Real meetings have been read once, counts only: see [EVALUATION.md](EVALUATION.md#real-meetings-counts-only).

**What is kept from a transcript.** Only the meeting's id, title and time, and each speaker's turns. Attendees and their email addresses, the summary, private notes and word timings are dropped before anything is written (`tests/test_meetings.py` plants them and checks they are gone). The kept file sits in `.echtpy-log/meetings/` (in the folder `--log` names, if it names one), which `echtpy init` git-ignores. Speaker names and what was said are still private: do not publish them. The demo publishes its call because the call is invented.

### Which Relate store mode, and why

A **single-file store**, opened in embedded mode through the `relate-db` Python package: `.echtpy/links.rl`. The committed one for the demo is `demo/.echtpy/links.rl` (44 KB).

- **One file to ship.** A project's whole linked history is one file that a judge, a colleague or an agent can open with `relate query --database ... --read-only`. No server to start.
- **Rebuilt and swapped, never updated in place.** Relate allows no reader beside a writer on a single file. A full rebuild of the links is fast (0.37 s for 4,267 nodes and 12,664 relationships on the real project above), so ingest writes a new file aside and renames it over the old one. Readers always open read-only.
- **Persistent.** The file is committed for the demo, and `echtpy demo ingest` rebuilds it from the raw files beside it.

The tables are Parquet files and not one DuckDB file for the same kind of reason. DuckDB 2.0 refuses a reader while a writer has the file open. Parquet files have no such lock, so several agents can read while ingest runs.

## Check it yourself, with no key

Until 2026-12-05 these commands and query listings stood in the README, under "Try it" and "The graph, shown". They are copied here word for word, so "under Try it" below means the list in this section, and "the walk" is the one at the top of the README. The fresh-clone runs of 2026-12-03 ran an earlier list, for the demo of that day: see [Tested from a fresh clone](#tested-from-a-fresh-clone).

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

Each `…` stands for the other queries and the `paste:` lines, which hold your clone's absolute path. In the graph, the step from a commit back through its session and its prompt to the task is one pattern, `(t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit)`, and the sentence and its meeting are two more hops. In the tables, the same step is four joins inside a union, and three more joins add the task, its sentence and its meeting. Both print the same answer: `tests/test_why_parity.py` requires it, and on three real projects, measured before the 2026-12-05 fixes, the two engines agreed on every answer compared.

## Commands, in full

Until 2026-12-05 this table and the notes under it stood in the README, under "Commands" and its "Model key" and "Use it on your own project". The README now gives each command one short sentence. They are copied here word for word, so "this README" and "the privacy section" mean the README's.

| Command | What it does |
|---|---|
| `echtpy ingest` | Rebuilds tables and links for the current project. Safe to re-run |
| `echtpy why <file:line \| commit \| error \| err_id \| log \| log_id \| task_id \| "text">` | Prints the walk, with ids. No model. `--json`, `--sql`, `--show-query`, and `--history` for a line |
| `echtpy init` | Writes a short block into the project's `AGENTS.md` so the agent knows where the memory is and when to ask it, and adds an `@AGENTS.md` line to `CLAUDE.md` so Claude Code reads the block. Git-ignores the store, and copies the hook for errors and log records into a Python or empty repo |
| `echtpy meetings [add FILE \| show ID]` | Lists the meeting transcripts (`--json`), adds one, or prints one turn by turn with its segment ids (`--json`). Reads the kept files directly |
| `echtpy tasks [add --from SEGMENT "title"]` | Lists tasks with their sentence, the prompts that name them and the commits made for them (`--json`), or makes one from a sentence. The list reads the store, so a new task appears after the next `echtpy ingest` |
| `echtpy ask "<question>"` | A small model loop with read-only tools over the store. Needs a model key: see [Model key](README.md#model-key) |
| `echtpy eval [questions.json]` | Grades the recorded runs of two toolsets and replays their queries. No key. `--live` runs them again |
| `echtpy gate PATH...` | Fails when files hold secrets or private data. Looks for the value of `ANTHROPIC_API_KEY`, or of each variable named with `--secret-env`, and refuses to run when one is unset or shorter than 16 characters |
| `echtpy demo [command]` | Runs any of the above against the committed demo, except `gate`, `init`, `meetings add` and `tasks add` |

**The model key.** Each run's record goes into the committed `demo/.echtpy-log/asks/`: do not commit the new file a run in a clone leaves there. Everything else in this README runs with no key; the gate needs a stand-in value instead, as shown under the privacy section.

**`AGENTS.md` and `CLAUDE.md`.** When the two are one file through a symlink, it adds no import. A repo set up by an earlier echtpy keeps its old block in `CLAUDE.md`, so Claude Code sees the block twice: delete the old block, from `<!-- echtpy:start -->` to `<!-- echtpy:end -->`, by hand.

**The store and the log.** Your project's store holds your real Claude Code history. `echtpy init` git-ignores it. Keep it that way: see the privacy section below. `init` warns about files in them that git tracks or does not ignore. Only `.gitignore` rules count, not `.git/info/exclude` or a global excludes file, and a store or log at the repo root is refused.

## Tested from a fresh clone

On 2026-12-03 the repository was cloned into two clean Linux containers and run with no model key.

| Container | What ran | Result |
|---|---|---|
| Debian trixie on arm64, with only git and uv installed | `uv run echtpy demo`, `demo eval`, `demo why` | All correct. The first answer came 6 s after the clone, with the download of Python and the packages in that time |
| The Codespaces base image (`mcr.microsoft.com/devcontainers/base:debian`) on amd64, under emulation | The Codespaces setup script, every command then listed under "Try it" in the README (`uv run echtpy demo` and eight `echtpy demo` commands, for the demo of that day; the list for today's demo is under [Check it yourself, with no key](#check-it-yourself-with-no-key)), `demo ingest`, the `relate` and `duckdb` command lines on the committed store, and the whole test suite | All correct. Setup took 23 s, `echtpy demo` 1.5 s, and 446 tests passed |

Until 2026-12-05 the README's Development section summed these runs up in these words. On 2026-12-03 the repository was cloned into two clean Linux containers, Debian on arm64 and the Codespaces base image on amd64, and run with no model key. In the Codespaces image the setup script, every command then listed under "Try it" (for the demo of that day; the list for today's demo is under [Check it yourself, with no key](EVALUATION.md#check-it-yourself-with-no-key)) and the whole test suite ran, and all were correct.

It has not been run in a real GitHub Codespace: that needs the repository on GitHub. On a Mac the suite had 448 tests then, because two hook tests also run under an older Python when one is installed. 357 tests were added after these runs: the suite has 805 on a Mac now. The Linux runs have not been repeated, with these tests or on the demo recorded since.

## The privacy gate, rule by rule

Until 2026-12-05 the README said it in short: The gate reads text files, every cell of every Parquet file, every property in a Relate file, every object in a git bundle, and the raw bytes of anything else. It was shown to fail on a planted key before it was trusted. In full:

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

A URL password is found only inside the URL's authority, the part from `://` to the host: one holding an unescaped / ? # " ' < > , { } [ ] ( ) or space is cut there, so its tail can show as an email finding. A user name may hold @.

Before it was trusted, the gate was shown to fail: a key-shaped string planted in a transcript, a Parquet cell, a graph property and a bundled commit is found in each (`tests/test_gate.py`, `tests/test_committed_demo.py`). The committed demo passes with the real model key as the value to hunt for.

### The gate on the committed demo

Until 2026-12-05 this paragraph stood in the README's privacy section. It is copied here word for word.

On the committed demo the gate reads 244 files: 11,783 lines of text, 9,844 Parquet cells, 273 graph values and 42 git objects. The 160 files of the comparison's trials are among them. It finds nothing. Run it yourself with any stand-in secret: `ECHTPY_CHECK=any-value-of-20-characters-or-more uv run echtpy gate demo --secret-env ECHTPY_CHECK`. The gate is meant for what gets published, such as the demo. Run on the whole repository, it also flags its own test fixtures, the examples in its own rules, and the home folder named in the devcontainer's settings.

## Limits

Said plainly, because they decide whether this is useful to you.

- **The case for the graph is not speed or reach.** On `why`, the tables give the same answers as the graph in about the same time, and three deeper walks measured on a real project before building did not hold up. The graph is the path made explicit: one pattern where the tables need several joins. On `why`, SQL over the tables gives the same answers as Cypher over the graph (`--sql` shows it, and `tests/test_why_parity.py` checks it), in about the same time. Three deeper walks were measured on a real project before building and none held up: the subagent tree is one level deep for 96% of subagents, sessions linked through shared files are unrelated past one step, and 92 to 97% of lines have no earlier version to walk back to. The case for the graph is the path as the answer, one file to ship, and a query that reads like the question.
- **Not every commit is tied to a session.** A commit that no rule ties to exactly one session stays untied: 59%, 84% and 54% were tied on three real projects (measured before the 2026-12-05 fixes), and 4 of 6 in the demo. On the first real private project measured (the one under ["How it works, in full"](#how-it-works-in-full)), 227 commits were made since its first recorded session, and 212 of them (93.4%) are tied to exactly one session: 116 by rule 1, 86 by rule 2 and 10 by rule 3. The rest stay untied. Three more real projects gave 59%, 84% and 54%, measured before the fixes of 2026-12-05 and not rerun since, after a fault in rule 3 was found on them and fixed (see ["Measured on three real private projects"](#measured-on-three-real-private-projects)). In the demo, 4 of 6 commits are tied: the script's first commit was made by no session, and the build commit was amended by the agent.
- **A directory beside the repo is a checkout of it only on evidence.** A folder git lists as a worktree of the repo counts by its own path, wherever it is. A folder beside the repo named like it counts only for the session whose own `git commit` there printed a commit of this repo, not for others. A folder that only holds a worktree does not count. So a session that worked in a worktree git no longer lists, or in a second clone beside the repo, and made no commit of its own there, is left out unless a successful edit-tool call of its own wrote a repo file by its path.
- **Lines that cannot be read are skipped, not repaired.** Ingest prints how many transcript lines it skipped. A session that is being written while ingest runs can show one, and the next ingest reads it.
- **The exact edit is best effort.** Files written by shell commands have no exact edit, and on three real projects it was found for 1, 7 and 1 of 30 random lines (measured before the 2026-12-05 fixes). An edit that wrote only part of a line is found when its text sits in the line exactly as written, its own indentation included, and has at least 12 non-space characters and at least half of the line's; a smaller piece matches by chance too often to count. A whole line is credited only when one line of the edit's text is that line, indentation aside, not when it sits inside a longer written line. An edit-tool call that failed is not credited; it makes no `EDITED` link and is no evidence that an outside session worked on the repo. A failed read makes no `READ` link either. A one-line piece is credited wherever it sits in the line. Whole lines are compared without their leading and trailing whitespace, so a line written with CRLF (carriage return and line feed, the Windows line ending) matches a file line that ends in LF (line feed) alone; a piece keeps its own whitespace, so a piece that ends at a carriage return does not match.
- **A session kept from outside the repo is kept whole.** Its prompts and tool calls about other projects are in this project's store too. Unless a sibling top folder was proven by the session's own commit (in which case a matching file path under another child of that sibling can still map to this repo), they link to none of its files; the next bullet says how one could claim a commit. A session from the home folder about another client's work lands whole in this store, one more reason never to share or commit a store. A session that reached the repo only by a relative path from beside it (`cd ../app`) and never wrote its absolute path is not found.
- **A session is matched by the folder it ran in.** The repo's path and git's worktree list are read at ingest and applied to every transcript, however old. So a session recorded at a path before that path became this repo's checkout (the folder once held another project, and is the repo or one of its live worktrees today) is read as this repo's, and kept whole. A worktree git still lists counts only while git, run in that folder, names this repo's common directory, and a worktree git marks prunable never counts.
- **A removed worktree no longer counts.** Once an external linked worktree is removed, or its folder is deleted so that git marks it prunable, git no longer lists it as live. At the next ingest the sessions that ran there are no longer matched by that path, and their edits by that path no longer map to repo files unless the session's own commit proved a sibling folder: such a session is judged like any other outside session. (A worktree created inside `.claude/worktrees/` or `.worktrees/` of the repo itself still maps to the repo because its path lies inside the repo's own path.)
- **Rule 3 checks the author, not the place.** Rule 3 checks who wrote a commit, not where it was made, so a trusted author's commit made elsewhere and fetched later is still tied when one session's long shell call covers its times. A trusted author's own commit made elsewhere and fetched later (another machine, a merge on github.com under the same email, Claude Code on the web) is still tied when a long shell call of exactly one session covers its times. One rule 1 or rule 2 tie trusts that email for the whole project, including a tie a session made on someone else's behalf with `--author`. People who share an email count as one author. Emails are compared as written, case aside, and `.mailmap` is not read. A project whose commits all come from scripts, with no tied `git commit` call, gets no rule 3 tie at all.
- **Git keeps whole seconds.** A commit's time has no fraction, so a commit is taken to cover its whole second: an edit or a prompt in that second counts as before the commit, also when it really came just after it.
- **The tying rules trust the clock and a short hash.** Rule 2 checks neither where the `git commit` ran nor whether it succeeded, and rule 1 matches a printed 7-character hash with no check of the time. Rule 2's window is the span of a `git commit` call plus one second at each end, and it checks neither where the command ran nor whether it succeeded: a kept session's commit into another repository can claim a commit of this one written in that span. A command counts as a commit command when it holds `git`, git's own options, then `commit` as a whole word, so `git -C <dir> commit` counts and `git commit-tree` does not; a mention inside quotes that goes on after the word, `echo "git commit -m x"`, still does. Rule 1 matches a printed 7-character hash with no check of the time. "Exactly one session" still holds, but sessions kept from outside the repo widen what is exposed.
- **A commit that was amended or rebased away loses its session.** If the commit that wrote a failing line is rewritten after the error, `why error` says that the commit is no longer in the history and names no session.
- **A non-exact stored log id prefix answers from the store.** A partial log id prefix that names one stored record is answered from the store, even if `logs.jsonl` has since gained another longer record with that prefix; after the next ingest the partial prefix is ambiguous, while an exact stored id remains unambiguous and an exact unstored id says to run `echtpy ingest`.
- **A line cut off right after its id is never stored.** If an app is killed right after writing the id of an error or a log record, ingest cannot read that line, and `why <that id>` keeps saying to run `echtpy ingest`.
- **Code that was never committed cannot be blamed.** If the failing file was new and not yet added when the app ran, `why` says so and names no commit. The hook's "uncommitted changes" flag does not count new files.
- **A re-raised error is logged with the frames of the outer error.** Only frames inside the repo are kept.
- **A script run by a relative name can lose its frames.** A script run with `runpy.run_path` under a relative name, then moved or deleted before its error is recorded, loses its frames: the error is placed at the line that called `run_path`.
- **Meetings and tasks are shown on a staged call.** The demo's call was written for the demo. Real meetings have been through them once, on the author's machine, with counts and no published data. Only the Superwhisper transcript shape is read. A segment id uses the first 8 characters of the meeting id, so two meetings that share those are refused. Two files in `.echtpy-log/meetings/` that hold the same meeting id, which only a hand edit can make, are both listed by `echtpy meetings` and make `meetings show` refuse the id, while ingest keeps only the one whose file name sorts last. `meetings add` encodes and writes to a temporary file before renaming into place, so a failed write (or a lone surrogate character) leaves any earlier copy untouched.
- **A task is tied to work only by its id.** The id has to be in the commit message, or in a prompt of the session that made the commit, sent before the commit. Otherwise there is no link. A session that names two tasks ties its later commits to both, and a session that continues an earlier one does not take over its tasks. Nothing reads the meeting to find tasks.
- **Tasks and meetings live in `.echtpy-log/`.** A checkout that does not have that folder, such as a cloud agent's fresh clone, has no tasks or meetings, because git ignores the folder.
- **The hook is Python only.** An app in another language writes `errors.jsonl` and `logs.jsonl` itself, in the format in the README's Other languages. `why` for lines, commits and text works for any language, and `echtpy init` leaves the hook out of a repo that has files but no Python.
- **Log records are what a `logging` handler emitted, and they are measured on invented data only.** A custom `handle`, a redaction in a formatter, a `QueueHandler` and a `MemoryHandler` each change what is kept or where it falls in the order. The committed demo holds no log records, so log records are measured on generated data only. `print` output is not kept. A custom handler that overrides `handle` without calling the base class is not seen, and neither is a redaction done in a formatter: the hook keeps the message the handler was given. A redaction done in a filter is kept, even when the filter formatted the record first. A `QueueHandler` or a `MemoryHandler` only passes a record on, and it is kept when the handler behind it emits it: records still in the queue or the buffer at a crash are lost. Through a `QueueHandler` a record also loses its exception, takes its place in the order when the listener emits it (which can be after an error that came later), carries the listener's process when the queue crosses processes, and is kept twice when the same logger also has a direct handler. `why error` then lists fewer records, or none. A record that a handler is still emitting while another thread's error is recorded can fall on either side of that error. A record's git version is read once per process, at its first record, and an error's when it is raised, so in an app that runs for long the two can differ. A line is blamed only when its text is the text at that number in the committed version. On a tree with uncommitted changes, a short line that repeats (`log.warning(`) can match another one there. The log file is never trimmed. The demo's app does not use `logging`, so no recorded session holds a log record: the numbers in `PLAN.md` (2026-12-05) come from generated records, and no agent has yet been watched using `why log`.
- **Linux and macOS only.** It has not been run on Windows: ingest's lock and the query worker's pipe handling are Unix only, so it fails there at start.
- **Claude Code only.** The transcript format is Claude Code's, and it is not a documented, stable format. Tested with Claude Code 2.1.334 and 2.1.336.
- **The gate is a net, not a proof.** It does not find a secret that is split across lines, encoded or compressed inside a file it reads as text. It matches key shapes at the start of a word.
- **`ask` is a small loop, not a product.** Eight steps at most, 50 rows and 4,000 characters per result. The memory of a query's process is read ten times a second, so a query that grows fast passes its cap by a few hundred MB before it is stopped.
- **One demo, one small app.** The evaluation's numbers come from 4 sessions and 6 commits. They show how the tools behave, not how they scale.
- **Cost columns are estimates** from list prices on 2026-12-02.
