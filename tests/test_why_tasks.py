"""echtpy why walks on from the prompt to the task and the meeting sentence that asked for the work,
and echtpy why task_<id> answers for one task. Every meeting and task here is invented.

After the fixture's C5:

  S5  prompt cites task_1a2b3c4d, writes money.py; C6 "round totals"        task 1 via prompt
  C7  no session; its body names task_2b3c4d5e                              task 2 via commit
  S6  prompt cites task_3c4d5e6f, edits money.py line 5; C8 names it too     task 3 via both
  C9  no session; names tasks 1 to 4                                         3 shown, 1 more
  C10 no session; names task_5e6f7081, whose meeting file is gone
  err_00000000f1 ran at C6 and failed in money.py line 5, which C6 wrote.
"""
import json
import re
import shlex
import shutil
import subprocess
from datetime import datetime

import pytest

import fixture
from cc_records import Transcript, edit_result, write_result
from echtpy import ask, cli, links, project, schema, why

S5 = "11111111-0000-4000-8000-000000000005"
S6 = "11111111-0000-4000-8000-000000000006"
ERR = "err_00000000f1"
MEETING_ID = "mtg-2026-12-01-weekly"
MEETING = {
    "id": MEETING_ID, "datetime": "2026-12-01T15:00:00Z", "title": "Weekly call with the shop",
    "speakers": [{"number": 0, "name": "Dana"}, {"number": 1, "name": "Eli"}],
    "segments": [
        {"text": "We bill in dollars and euros, two decimals each.", "start": 3.0, "end": 6.0, "speaker": 0},
        {"text": "The export breaks on Safari.", "start": 65.0, "end": 67.0, "speaker": 1},
        {"text": "And the receipts need the date.", "start": 70.0, "end": 72.0, "speaker": 0},
        {"text": "Totals should show the currency sign.", "start": 80.0, "end": 82.0, "speaker": 1},
    ],
}
GONE = {"id": "standup-2026-12-02", "datetime": "2026-12-02T09:00:00Z", "title": "Standup",
        "speakers": [{"number": 0, "name": "Fay"}],
        "segments": [{"text": "Can we keep the old export?", "start": 1.0, "end": 2.0, "speaker": 0}]}
SEG = "seg_mtg-2026"
T1, T2, T3, T4, T5 = "task_1a2b3c4d", "task_2b3c4d5e", "task_3c4d5e6f", "task_4d5e6f70", "task_5e6f7081"
TASKS = [(T1, "Round totals per currency", f"{SEG}_1"), (T2, "Fix the Safari export", f"{SEG}_2"),
         (T3, "Date on receipts", f"{SEG}_3"), (T4, "Currency sign on totals", f"{SEG}_4"),
         (T5, "Keep the old export", "seg_standup-_1")]
MONEY = '''DECIMALS = {"USD": 2, "EUR": 2}


def round_total(total, currency):
    return round(total, DECIMALS[currency])
'''
PROMPT5 = f"round totals per currency, see {T1}"
PROMPT6 = f"{T3}: put the date on receipts"
MEET = '  <- Meeting "Weekly call with the shop"  2026-12-01  '
SENTENCES = {T1: '[00:03] Dana: "We bill in dollars and euros, two decimals each."',
             T2: '[01:05] Eli: "The export breaks on Safari."',
             T3: '[01:10] Dana: "And the receipts need the date."'}


def pair(task: str, cited: str = "") -> list[str]:
    title = next(t for i, t, _ in TASKS if i == task)
    return [f'  <- Task {task}  "{title}"{cited}', MEET + SENTENCES[task]]


CITED = "  (cited in a prompt)"


def commit(fx, rel: str, text: str, message: str, when: datetime) -> str:
    return fixture._commit(fx.repo, {rel: text}, message, when)


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    for meeting, name in ((MEETING, "weekly.json"), (GONE, "standup.json")):
        (fx.root / name).write_text(json.dumps(meeting))
        cli.main([*fx.args(), "meetings", "add", str(fx.root / name)])
    (fx.log / "meetings" / f"{GONE['id']}.json").unlink()
    (fx.log / "tasks.jsonl").write_text("".join(
        json.dumps({"id": i, "ts": f"2026-12-09T08:0{n}:00Z", "title": t, "segment_id": s}) + "\n"
        for n, (i, t, s) in enumerate(TASKS)))
    r = fixture.RECORDED_ROOT

    s5 = Transcript(S5, cwd=r, start=datetime(2026, 12, 9, 9, 0, 0))
    fx.runs["s5"] = s5.prompt(PROMPT5)                                                   # 09:00:01
    fx.tool_calls["s5_write"] = s5.tool("Write", {"file_path": f"{r}/money.py", "content": MONEY}, "File created.",
                                        tool_use_result=write_result(f"{r}/money.py", MONEY))  # :02-:03
    fx.commits["C6"] = commit(fx, "money.py", MONEY, "round totals", datetime(2026, 12, 9, 9, 0, 4))
    s5.bash_commit("git commit -qm 'round totals'", fx.commits["C6"][:7], "round totals")  # :04-:05
    s5.write(fx.transcripts)

    fx.commits["C7"] = commit(fx, "notes/c7.txt", "7\n", f"export fix\n\nFor {T2}.", datetime(2026, 12, 9, 10, 0, 0))

    s6 = Transcript(S6, cwd=r, start=datetime(2026, 12, 9, 11, 0, 0))
    fx.runs["s6"] = s6.prompt(PROMPT6)                                                   # 11:00:01
    s6.tool("Edit", {"file_path": f"{r}/money.py", "old_string": "[currency]", "new_string": ".get(currency, 2)"},
            "The file has been updated.", tool_use_result=edit_result(f"{r}/money.py"))  # :02-:03
    fx.commits["C8"] = commit(fx, "money.py", MONEY.replace("[currency]", ".get(currency, 2)"),
                              f"date on receipts for {T3}", datetime(2026, 12, 9, 11, 0, 4))
    s6.bash_commit("git commit -qam receipts", fx.commits["C8"][:7], "receipts")       # :04-:05
    s6.write(fx.transcripts)

    fx.commits["C9"] = commit(fx, "notes/c9.txt", "9\n", f"tidy\n\nTasks: {T1} {T2} {T3} {T4}",
                              datetime(2026, 12, 9, 12, 0, 0))
    fx.commits["C10"] = commit(fx, "notes/c10.txt", "10\n", f"keep the old export for {T5}",
                               datetime(2026, 12, 9, 13, 0, 0))
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps({"id": ERR, "ts": "2026-12-09T10:30:00Z", "type": "KeyError", "message": "'JPY'",
                            "sha": fx.commits["C6"], "dirty": False,
                            "frames": [{"file": "money.py", "line": 5, "function": "round_total"}]}) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return fx


def run(fx, capsys, *args) -> tuple[int, str, str]:
    status = 0
    try:
        cli.main([*fx.args(), "why", *args])
    except SystemExit as e:
        status = e.code
    out = capsys.readouterr()
    return status, out.out, out.err


def text(fx, capsys, *args) -> list[str]:
    status, out, err = run(fx, capsys, *args)
    assert status == 0, err
    return out.splitlines()


def answer(fx, capsys, target: str, *flags: str) -> dict:
    """The JSON answer, checked to be the same from both engines apart from engine and ms."""
    got = {}
    for engine in ([], ["--sql"]):
        status, out, err = run(fx, capsys, target, "--json", *flags, *engine)
        assert status == 0, err
        got[bool(engine)] = {k: v for k, v in json.loads(out).items() if k not in ("engine", "ms")}
    assert got[False] == got[True], target
    return got[False]


def both(fx, capsys, *args) -> list[str]:
    """The text answer, the same from both engines."""
    lines = text(fx, capsys, *args)
    assert text(fx, capsys, *args, "--sql") == lines
    return lines


def sentence(n: int) -> dict:
    turn = MEETING["segments"][n - 1]
    return {"id": f"{SEG}_{n}", "speaker": MEETING["speakers"][(n - 1) % 2]["name"], "start_s": turn["start"],
            "text": turn["text"]}


WEEKLY = {"id": MEETING_ID, "title": "Weekly call with the shop", "date": "2026-12-01"}


def test_a_commit_whose_message_names_a_task(fx, capsys):
    a = answer(fx, capsys, fx.commits["C7"])
    assert a["session"] is None
    assert a["tasks"] == [{"id": T2, "title": "Fix the Safari export", "segment": sentence(2), "meeting": WEEKLY,
                           "via": "commit"}]
    assert a["commit"]["body"] == f"For {T2}."
    c7 = fx.commits["C7"]
    assert both(fx, capsys, c7) == [
        f'Commit {c7[:7]}  "export fix"  2026-12-09 10:00 UTC',
        "     no session in the store is tied to this commit",
        *pair(T2),
        "Commit message below the subject:",
        f"  For {T2}.",
        "Files the commit changed: 1",
        "  notes/c7.txt",
        f"ids: commit={c7} task={T2}",
    ]


def test_a_prompt_that_names_a_task_whose_run_made_the_commit(fx, capsys):
    a = answer(fx, capsys, fx.commits["C6"])
    assert a["made"]["run_id"] == fx.runs["s5"] and a["made_by"]["run_id"] == fx.runs["s5"]
    assert a["tasks"] == [{"id": T1, "title": "Round totals per currency", "segment": sentence(1), "meeting": WEEKLY,
                           "via": "prompt"}]
    lines = both(fx, capsys, fx.commits["C6"])
    assert lines[2:5] == [f'  <- Prompt 1 of 1  "{PROMPT5}"', *pair(T1, CITED)]
    assert lines[-1] == f"ids: commit={fx.commits['C6']} session={S5} run={fx.runs['s5']} task={T1}"


def test_both_at_once_is_shown_once(fx, capsys):
    a = answer(fx, capsys, fx.commits["C8"])
    assert [(t["id"], t["via"]) for t in a["tasks"]] == [(T3, "both")]
    lines = both(fx, capsys, fx.commits["C8"])
    assert lines[2:5] == [f'  <- Prompt 1 of 1  "{PROMPT6}"', *pair(T3)]
    assert sum(line.startswith("  <- Task ") for line in lines) == 1


def test_four_tasks_show_three_and_a_count(fx, capsys):
    a = answer(fx, capsys, fx.commits["C9"])
    assert [(t["id"], t["via"]) for t in a["tasks"]] == [(T1, "commit"), (T2, "commit"), (T3, "commit"),
                                                         (T4, "commit")]
    c9 = fx.commits["C9"]
    assert both(fx, capsys, c9) == [
        f'Commit {c9[:7]}  "tidy"  2026-12-09 12:00 UTC',
        "     no session in the store is tied to this commit",
        *pair(T1), *pair(T2), *pair(T3),
        "  (and 1 more task)",
        "Commit message below the subject:",
        f"  Tasks: {T1} {T2} {T3} {T4}",
        "Files the commit changed: 1",
        "  notes/c9.txt",
        f"ids: commit={c9} task={T1} task={T2} task={T3}",
    ]
    five = a["tasks"] + [a["tasks"][0]]
    assert why._task_lines(five)[-1] == "  (and 2 more tasks)"


def test_the_whole_walk_from_an_error_to_the_meeting_sentence(fx, capsys):
    c6 = fx.commits["C6"]
    assert both(fx, capsys, ERR) == [
        "Error err_00000000f1  KeyError: 'JPY'  2026-12-09 10:30 UTC",
        f"  at money.py:5 in round_total  (version {c6[:7]}, clean tree)",
        f'  <- Commit {c6[:7]}  "round totals"  2026-12-09 09:00 UTC',
        f"  <- Session {S5[:8]}  2026-12-09, 1 prompt  (rule: hash_in_output)",
        f'  <- Prompt 1 of 1  "{PROMPT5}"',
        f'  <- Task {T1}  "Round totals per currency"{CITED}',
        '  <- Meeting "Weekly call with the shop"  2026-12-01  [00:03] Dana: '
        '"We bill in dollars and euros, two decimals each."',
        f"     exact edit: found (Write, tool call {fx.tool_calls['s5_write']}, prompt 1)",
        "Frames inside the repo, outermost first:",
        "  money.py:5 in round_total",
        "Prompts in this session up to the commit:",
        f"  *  1. {PROMPT5}",
        "Files the commit changed: 1",
        "  money.py",
        f"ids: error={ERR} commit={c6} session={S5} run={fx.runs['s5']} task={T1}",
    ]
    a = answer(fx, capsys, ERR)
    assert a["line"]["commit"] == c6 and [t["id"] for t in a["tasks"]] == [T1]


def test_a_line_and_its_history_with_tasks(fx, capsys):
    a = answer(fx, capsys, "money.py:5")
    assert a["commit"]["hash"] == fx.commits["C8"] and [(t["id"], t["via"]) for t in a["tasks"]] == [(T3, "both")]
    h = answer(fx, capsys, "money.py:5", "--history")
    assert [(v["commit"]["hash"], [(t["id"], t["via"]) for t in v["tasks"]]) for v in h["history"]] == [
        (fx.commits["C8"], [(T3, "both")]), (fx.commits["C6"], [(T1, "prompt")])]
    c8, c6 = fx.commits["C8"], fx.commits["C6"]
    assert both(fx, capsys, "money.py:5", "--history") == [
        "Line 5 of money.py: 1 earlier version",
        "  now  return round(total, DECIMALS.get(currency, 2))",
        f'  <- Commit {c8[:7]}  "date on receipts for {T3}"  2026-12-09 11:00 UTC',
        f"  <- Session {S6[:8]}  2026-12-09, 1 prompt  (rule: hash_in_output)",
        f'  <- Prompt 1 of 1  "{PROMPT6}"',
        *pair(T3),
        "  was  return round(total, DECIMALS[currency])",
        f'  <- Commit {c6[:7]}  "round totals"  2026-12-09 09:00 UTC',
        f"  <- Session {S5[:8]}  2026-12-09, 1 prompt  (rule: hash_in_output)",
        f'  <- Prompt 1 of 1  "{PROMPT5}"',
        *pair(T1, CITED),
        f"  new in {c6[:7]}: it replaced nothing",
        f"ids: commit={c8} session={S6} run={fx.runs['s6']} task={T3}; "
        f"commit={c6} session={S5} run={fx.runs['s5']} task={T1}",
    ]


def test_a_task_whose_meeting_file_is_gone(fx, capsys):
    a = answer(fx, capsys, fx.commits["C10"])
    assert a["tasks"] == [{"id": T5, "title": "Keep the old export", "segment": None, "meeting": None,
                           "via": "commit"}]
    lines = both(fx, capsys, fx.commits["C10"])
    assert lines[2:4] == [f'  <- Task {T5}  "Keep the old export"',
                          "  <- Meeting: the sentence is in no meeting in the store"]
    assert both(fx, capsys, T5)[:2] == [f'Task {T5}  "Keep the old export"  2026-12-09 08:04 UTC',
                                        "  <- Meeting: the sentence is in no meeting in the store"]


@pytest.mark.parametrize("target", [T1, "task_1a", "task_1a2b3c4"])
def test_why_task_by_id_or_prefix(fx, capsys, target):
    a = answer(fx, capsys, target)
    assert a["kind"] == "task" and a["target"] == target
    assert a["task"] == {"id": T1, "title": "Round totals per currency", "segment": sentence(1), "meeting": WEEKLY,
                         "time": "2026-12-09T08:00:00Z"}
    assert a["cited_by"]["count"] == 1 and [p["run_id"] for p in a["cited_by"]["prompts"]] == [fx.runs["s5"]]
    assert a["made_for"]["count"] == 2
    assert [(c["id"], c["via"]) for c in a["made_for"]["commits"]] == [(fx.commits["C9"], "commit"),
                                                                       (fx.commits["C6"], "prompt")]
    c6, c9 = fx.commits["C6"][:7], fx.commits["C9"][:7]
    assert both(fx, capsys, target) == [
        f'Task {T1}  "Round totals per currency"  2026-12-09 08:00 UTC',
        '  <- Meeting "Weekly call with the shop"  2026-12-01  [00:03] Dana: '
        '"We bill in dollars and euros, two decimals each."',
        "Prompts that cite it: 1, newest first",
        f'  Prompt 1 of 1  "{PROMPT5}"  2026-12-09 09:00 UTC',
        f"    in Session {S5[:8]}  2026-12-09, 1 prompt",
        f'    -> Commit {c6}  "round totals"  2026-12-09 09:00 UTC',
        "Commits made for it: 2, newest first",
        f'  Commit {c9}  "tidy"  2026-12-09 12:00 UTC',
        "    no session in the store is tied to this commit",
        f'  Commit {c6}  "round totals"  2026-12-09 09:00 UTC',
        f"    <- Session {S5[:8]}  2026-12-09, 1 prompt  (rule: hash_in_output)",
        f'    <- Prompt 1 of 1  "{PROMPT5}"',
        f"ids: task={T1} segment={SEG}_1 meeting={MEETING_ID}",
    ]


def test_why_task_with_no_prompt(fx, capsys):
    assert both(fx, capsys, T4)[2:4] == ["Prompts that cite it: none", "Commits made for it: 1, newest first"]
    answer(fx, capsys, T4)


@pytest.mark.parametrize("engine", [[], ["--sql"]])
def test_unknown_and_ambiguous_task(fx, capsys, engine):
    for target, says in (("task_ffff", "no task task_ffff in the store"),
                         ("task_", "task prefix task_ is ambiguous: it matches 5 tasks")):
        status, out, err = run(fx, capsys, target, *engine)
        assert (status, out) == (2, "")
        assert err == f"echtpy: {says}\n"
    status, _, err = run(fx, capsys, T1, "--history", *engine)
    assert status == 2 and err.startswith("echtpy: --history needs a file:line target")


def test_other_text_starting_with_task_is_still_text(fx, capsys):
    a = answer(fx, capsys, "task_list slow")
    assert a["kind"] == "text" and a["hits"] == []
    a = answer(fx, capsys, "Round totals")
    assert a["kind"] == "text"


def test_show_query_prints_the_task_queries(fx, capsys):
    for engine, needle in (([], "(:Commit {hash: $hash})-[:FOR]->(t)"), (["--sql"], "FROM task_refs")):
        lines = text(fx, capsys, fx.commits["C6"], "--show-query", *engine)
        assert any(needle in line for line in lines)
        lines = text(fx, capsys, T1, "--show-query", *engine)
        assert any(line.startswith("paste: ") and "task_1a2b3c4d" in line for line in lines)


def test_task_query_pastes_run(fx, capsys):
    """Every paste behind a task answer and a commit's tasks runs in its command line and finds the task."""
    tools = {"relate": links.relate_cli(), "duckdb": shutil.which("duckdb")}
    for target, engine in ((T1, []), (T1, ["--sql"]), (fx.commits["C6"], []), (fx.commits["C6"], ["--sql"])):
        pastes = [line.removeprefix("paste: ") for line in text(fx, capsys, target, "--show-query", *engine)
                  if line.startswith("paste: ") and (":Task" in line or "FROM tasks" in line or "task_refs" in line)]
        assert pastes, target
        for paste in pastes:
            cwd, rest = (paste.split(" && ", 1) if paste.startswith("cd ") else (None, paste))
            argv = shlex.split(rest)
            if tools[argv[0]] is None:
                pytest.skip(f"the {argv[0]} command line is not on PATH")
            extra = ["--json"] if argv[0] == "relate" else ["-json"]
            argv = [tools[argv[0]], *(argv[1:] + extra if argv[0] == "relate" else extra + argv[1:])]
            res = subprocess.run(argv, cwd=cwd and shlex.split(cwd)[1], capture_output=True, text=True)
            assert res.returncode == 0 and "exception" not in res.stdout + res.stderr.lower(), (paste, res.stderr)
            assert T1 in res.stdout, paste


S7 = "11111111-0000-4000-8000-000000000007"
S8 = "11111111-0000-4000-8000-000000000008"
ERR7 = "err_00000000f7"
SIGN = "SIGN = '$'\n"


def cited_earlier(fx, capsys) -> str:
    """S7 cites task 4 in prompt 1, commits C11 in prompt 2 and cites task 2 in prompt 3, after C11.
    S8, earlier, cites task 5 and commits nothing. ERR7 ran at C11 and failed in its line."""
    r = fixture.RECORDED_ROOT
    s8 = Transcript(S8, cwd=r, start=datetime(2026, 12, 9, 13, 30, 0))
    fx.runs["s8"] = s8.prompt(f"look at {T5}")
    s8.write(fx.transcripts)
    s7 = Transcript(S7, cwd=r, start=datetime(2026, 12, 9, 14, 0, 0))
    fx.runs["s7_1"] = s7.prompt(f"show the currency sign on totals, see {T4}")
    s7.tool("Write", {"file_path": f"{r}/sign.py", "content": SIGN}, "File created.",
            tool_use_result=write_result(f"{r}/sign.py", SIGN))
    fx.runs["s7_2"] = s7.prompt("commit it")
    c11 = fx.commits["C11"] = commit(fx, "sign.py", SIGN, "currency sign", datetime(2026, 12, 9, 14, 0, 5))
    s7.bash_commit("git commit -qm 'currency sign'", c11[:7], "currency sign")
    fx.runs["s7_3"] = s7.prompt(f"next, {T2}")
    s7.write(fx.transcripts)
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps({"id": ERR7, "ts": "2026-12-09T15:00:00Z", "type": "NameError", "message": "SIGN",
                            "sha": c11, "dirty": False,
                            "frames": [{"file": "sign.py", "line": 1, "function": "<module>"}]}) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return c11


T4_PAIR = [f'  <- Task {T4}  "Currency sign on totals"{CITED}', MEET + '[01:20] Eli: "Totals should show the currency sign."']


def test_a_task_cited_in_an_earlier_prompt_of_the_session_that_made_the_commit(fx, capsys):
    c11 = cited_earlier(fx, capsys)
    a = answer(fx, capsys, c11)
    assert a["made"]["run_id"] == fx.runs["s7_2"] and a["made_by"]["run_id"] == fx.runs["s7_2"]
    assert a["tasks"] == [{"id": T4, "title": "Currency sign on totals", "segment": sentence(4), "meeting": WEEKLY,
                           "via": "prompt"}]
    lines = both(fx, capsys, c11)
    assert lines[2:5] == ['  <- Prompt 2 of 3  "commit it"', *T4_PAIR]
    t = answer(fx, capsys, T4)
    assert [(c["id"], c["via"]) for c in t["made_for"]["commits"]] == [(c11, "prompt"), (fx.commits["C9"], "commit")]


def test_a_task_cited_after_the_commit_or_in_another_session_is_not_tied(fx, capsys):
    c11 = cited_earlier(fx, capsys)
    assert [t["id"] for t in answer(fx, capsys, c11)["tasks"]] == [T4]
    for task, run in ((T2, "s7_3"), (T5, "s8")):
        t = answer(fx, capsys, task)
        assert [p["run_id"] for p in t["cited_by"]["prompts"]] == [fx.runs[run]]
        assert c11 not in [c["id"] for c in t["made_for"]["commits"]]


def test_the_walk_from_an_error_to_a_task_cited_earlier(fx, capsys):
    c11 = cited_earlier(fx, capsys)
    lines = both(fx, capsys, ERR7)
    assert lines[2] == f'  <- Commit {c11[:7]}  "currency sign"  2026-12-09 14:00 UTC'
    assert lines[4:7] == ['  <- Prompt 2 of 3  "commit it"', *T4_PAIR]
    assert lines[-1] == f"ids: error={ERR7} commit={c11} session={S7} run={fx.runs['s7_2']} task={T4}"
    a = answer(fx, capsys, ERR7)
    assert a["line"]["commit"] == c11 and [(t["id"], t["via"]) for t in a["tasks"]] == [(T4, "prompt")]


S9 = "11111111-0000-4000-8000-000000000009"


def cited_in_the_commits_second(fx, capsys) -> str:
    """S9 writes a file and commits C12, which git stamps 14:30:05 (stored as 05.000). Its next
    prompt cites task 4 at 14:30:05.200, after the stored time but in the commit's second; the one
    after cites task 2 at 14:30:06.000, in the following second."""
    r = fixture.RECORDED_ROOT
    s9 = Transcript(S9, cwd=r, start=datetime(2026, 12, 9, 14, 30, 0))
    fx.runs["s9_1"] = s9.prompt("write the sign module")                                  # 14:30:01
    s9.tool("Write", {"file_path": f"{r}/sign.py", "content": SIGN}, "File created.",
            tool_use_result=write_result(f"{r}/sign.py", SIGN))                           # :02-:03
    c12 = fx.commits["C12"] = commit(fx, "sign.py", SIGN, "sign module", datetime(2026, 12, 9, 14, 30, 5))
    s9.bash_commit("git commit -qm 'sign module'", c12[:7], "sign module")               # :04-:05
    fx.runs["s9_2"] = s9.prompt(f"that was for {T4}")
    s9.records[-1]["timestamp"] = "2026-12-09T14:30:05.200Z"
    fx.runs["s9_3"] = s9.prompt(f"and for {T2}")
    s9.records[-1]["timestamp"] = "2026-12-09T14:30:06.000Z"
    s9.write(fx.transcripts)
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return c12


def test_a_prompt_in_the_commits_second_counts_for_it(fx, capsys):
    c12 = cited_in_the_commits_second(fx, capsys)
    a = answer(fx, capsys, c12)
    assert [(t["id"], t["via"]) for t in a["tasks"]] == [(T4, "prompt")]
    assert [p["run_id"] for p in a["prompts"]] == [fx.runs["s9_1"], fx.runs["s9_2"]]
    t4, t2 = answer(fx, capsys, T4), answer(fx, capsys, T2)
    assert c12 in [c["id"] for c in t4["made_for"]["commits"]]
    assert c12 not in [c["id"] for c in t2["made_for"]["commits"]]
    # The prompt in the commit's second lists the commit as made from it on; the next one does not.
    hits = {h["id"]: h for h in answer(fx, capsys, "that was for")["hits"] + answer(fx, capsys, "and for")["hits"]}
    assert [c["hash"] for c in hits[fx.runs["s9_2"]]["commits"]] == [c12]
    assert hits[fx.runs["s9_3"]]["commits"] == []
    # echtpy tasks follows the same rule as echtpy why task_<id>.
    cli.main([*fx.args(), "tasks", "--json"])
    listed = {t["id"]: t for t in json.loads(capsys.readouterr().out)["tasks"]}
    for task, why_answer in ((T4, t4), (T2, t2)):
        assert ({(c["hash"], c["via"]) for c in listed[task]["commits"]}
                == {(c["id"], c["via"]) for c in why_answer["made_for"]["commits"]})


S10 = "11111111-0000-4000-8000-000000000010"
T6 = "task_6f708192"
LONG = ("Totals round to two decimals in every currency we bill in, and the receipt shows the currency code "
        "beside the amount, unless the currency has no minor unit.")


def test_the_commits_own_task_and_whole_sentence_come_first(fx, capsys):
    """S10's prompts cite tasks 1 to 3; its last prompt makes C13, whose message names task 6, said
    in a sentence longer than one shown line. Task 6 comes first and the sentence is shown whole."""
    pricing = {"id": "pricing-2026-12-03", "datetime": "2026-12-03T16:00:00Z", "title": "Pricing call",
               "speakers": [{"number": 0, "name": "Gus"}],
               "segments": [{"text": LONG, "start": 5.0, "end": 15.0, "speaker": 0}]}
    (fx.root / "pricing.json").write_text(json.dumps(pricing))
    cli.main([*fx.args(), "meetings", "add", str(fx.root / "pricing.json")])
    with (fx.log / "tasks.jsonl").open("a") as f:
        f.write(json.dumps({"id": T6, "ts": "2026-12-09T08:05:00Z", "title": "Currency code on receipts",
                            "segment_id": "seg_pricing-_1"}) + "\n")
    r = fixture.RECORDED_ROOT
    s10 = Transcript(S10, cwd=r, start=datetime(2026, 12, 9, 15, 0, 0))
    for task in (T1, T2, T3):
        s10.prompt(f"look at {task}")
    s10.prompt("commit the receipt code")
    s10.tool("Write", {"file_path": f"{r}/code.py", "content": SIGN}, "File created.",
             tool_use_result=write_result(f"{r}/code.py", SIGN))
    c13 = commit(fx, "code.py", SIGN, f"receipt code for {T6}", datetime(2026, 12, 9, 15, 0, 9))
    s10.bash_commit(f"git commit -qm 'receipt code for {T6}'", c13[:7], "receipt code")
    s10.write(fx.transcripts)
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()

    a = answer(fx, capsys, c13)
    assert [(t["id"], t["via"]) for t in a["tasks"]] == [(T6, "commit"), (T1, "prompt"), (T2, "prompt"),
                                                         (T3, "prompt")]
    lines = both(fx, capsys, c13)
    meeting = f'  <- Meeting "Pricing call"  2026-12-03  [00:05] Gus: "{LONG}"'
    assert lines[3:10] == [f'  <- Task {T6}  "Currency code on receipts"', meeting,
                           *pair(T1, CITED), *pair(T2, CITED), "  (and 1 more task)"]
    assert f"task={T6}" in lines[-1]
    hit = both(fx, capsys, "no minor unit")
    assert f'  Segment seg_pricing-_1  [00:05] Gus: "{LONG}"  2026-12-03 16:00 UTC' in hit
    assert both(fx, capsys, T6)[1] == meeting


SEG1_HIT = [f'  Segment {SEG}_1  [00:03] Dana: "We bill in dollars and euros, two decimals each."  2026-12-01 15:00 UTC',
            '    in Meeting "Weekly call with the shop"  2026-12-01',
            f'    -> Task {T1}  "Round totals per currency"']


def test_text_finds_a_meeting_sentence_and_its_task(fx, capsys):
    a = answer(fx, capsys, "dollars euros")
    assert a["hits"] == [{"kind": "segment", "id": f"{SEG}_1", "time": "2026-12-01T15:00:03Z",
                          "segment": sentence(1), "meeting": WEEKLY,
                          "tasks": [{"id": T1, "title": "Round totals per currency"}]}]
    assert both(fx, capsys, "dollars euros") == ['Text "dollars euros": 1 hit, newest first', *SEG1_HIT]


def test_text_finds_a_task_title(fx, capsys):
    a = answer(fx, capsys, "per currency")
    (hit,) = [h for h in a["hits"] if h["kind"] == "task"]
    assert hit == {"kind": "task", "id": T1, "time": "2026-12-09T08:00:00Z",
                   "task": {"id": T1, "title": "Round totals per currency", "segment": sentence(1),
                            "meeting": WEEKLY},
                   "cited_by": 1, "made_for": 2}
    lines = both(fx, capsys, "per currency")
    assert lines[-3:] == [f'  Task {T1}  "Round totals per currency"  2026-12-09 08:00 UTC',
                          "  " + MEET + SENTENCES[T1],
                          f"    -> cited by 1 prompt, 2 commits made for it; see echtpy why {T1}"]


def test_text_in_a_task_title_and_its_sentence_finds_both_newest_first(fx, capsys):
    a = answer(fx, capsys, "Safari")
    assert [(h["kind"], h["id"]) for h in a["hits"]] == [("task", T2), ("segment", f"{SEG}_2")]
    assert both(fx, capsys, "Safari") == [
        'Text "Safari": 2 hits, newest first',
        f'  Task {T2}  "Fix the Safari export"  2026-12-09 08:01 UTC',
        "  " + MEET + SENTENCES[T2],
        f"    -> cited by 0 prompts, 2 commits made for it; see echtpy why {T2}",
        f'  Segment {SEG}_2  [01:05] Eli: "The export breaks on Safari."  2026-12-01 15:01 UTC',
        '    in Meeting "Weekly call with the shop"  2026-12-01',
        f'    -> Task {T2}  "Fix the Safari export"',
    ]


def test_text_finds_a_task_whose_meeting_file_is_gone(fx, capsys):
    (hit,) = [h for h in answer(fx, capsys, "old export")["hits"] if h["kind"] == "task"]
    assert hit["task"]["segment"] is None and hit["task"]["meeting"] is None
    assert both(fx, capsys, "old export")[-3:] == [
        f'  Task {T5}  "Keep the old export"  2026-12-09 08:04 UTC',
        "    <- Meeting: the sentence is in no meeting in the store",
        f"    -> cited by 0 prompts, 1 commit made for it; see echtpy why {T5}"]


def test_text_finds_a_sentence_no_task_was_made_from(fx, capsys):
    untitled = {"id": "call-2026-12-03", "datetime": "2026-12-03T16:00:00Z",
                "speakers": [{"number": 0, "name": "Gus"}],
                "segments": [{"text": "The invoices print twice.", "start": 61.6, "end": 63.0, "speaker": 0}]}
    (fx.root / "call.json").write_text(json.dumps(untitled))
    cli.main([*fx.args(), "meetings", "add", str(fx.root / "call.json")])
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    (hit,) = answer(fx, capsys, "print twice")["hits"]
    assert (hit["kind"], hit["time"], hit["tasks"]) == ("segment", "2026-12-03T16:01:01Z", [])
    assert both(fx, capsys, "print twice")[1:] == [
        f'  Segment {hit["id"]}  [01:01] Gus: "The invoices print twice."  2026-12-03 16:01 UTC',
        f"    in Meeting {hit['meeting']['id']}  2026-12-03",
        "    -> no task was made from this sentence"]


def test_show_query_prints_the_segment_query_and_its_paste_runs(fx, capsys):
    tools = {"relate": links.relate_cli(), "duckdb": shutil.which("duckdb")}
    for engine, needle in (([], "(m:Meeting)-[:SAID]->(s:Segment {id: $segment})"),
                           (["--sql"], "WHERE s.segment_id = $segment")):
        lines = text(fx, capsys, "dollars euros", "--show-query", *engine)
        assert any(needle in line for line in lines), engine
        pastes = [line.removeprefix("paste: ") for line in lines
                  if line.startswith("paste: ") and " ".join(needle.split()) in line]
        assert len(pastes) == 1, engine
        cwd, rest = (pastes[0].split(" && ", 1) if pastes[0].startswith("cd ") else (None, pastes[0]))
        argv = shlex.split(rest)
        if tools[argv[0]] is None:
            pytest.skip(f"the {argv[0]} command line is not on PATH")
        extra = ["--json"] if argv[0] == "relate" else ["-json"]
        argv = [tools[argv[0]], *(argv[1:] + extra if argv[0] == "relate" else extra + argv[1:])]
        res = subprocess.run(argv, cwd=cwd and shlex.split(cwd)[1], capture_output=True, text=True)
        assert res.returncode == 0 and "exception" not in res.stdout + res.stderr.lower(), (pastes[0], res.stderr)
        assert f"{SEG}_1" in res.stdout and T1 in res.stdout, pastes[0]


def test_describe_is_whole_on_a_store_with_meetings_tasks_and_continues(fx):
    proj = project.resolve(repo=fx.repo, store=fx.store, log=fx.log, transcripts=fx.transcripts,
                           recorded_root=fx.recorded_root)
    with ask.Tools(proj, "graph-first") as t:
        text, _, truncated = t.describe()
    assert not truncated and "[truncated" not in text
    assert "(:Session)-[:CONTINUES {via}]->(:Session)" in text and "(:Task)-[:FROM]->(:Segment)" in text
    # Every table the tools may see, each with its last column; echtpy's own ask_ tables stay hidden.
    for table in ask.VISIBLE_TABLES:
        last = schema.columns(table)[-1]
        assert re.search(rf"^{table}\(.*\b{last}( [^,]+)?\)$", text, re.M), table
    assert not re.search(r"^ask_", text, re.M)
