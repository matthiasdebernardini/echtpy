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
import shlex
import shutil
import subprocess
from datetime import datetime

import pytest

import fixture
from cc_records import Transcript, edit_result, write_result
from echtpy import cli, links, why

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


def pair(task: str) -> list[str]:
    title = next(t for i, t, _ in TASKS if i == task)
    return [f'  <- Task {task}  "{title}"', MEET + SENTENCES[task]]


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
    c7 = fx.commits["C7"]
    assert both(fx, capsys, c7) == [
        f'Commit {c7[:7]}  "export fix"  2026-12-09 10:00 UTC',
        "     no session in the history made this commit",
        *pair(T2),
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
    assert lines[2:5] == [f'  <- Prompt 1 of 1  "{PROMPT5}"', *pair(T1)]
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
        "     no session in the history made this commit",
        *pair(T1), *pair(T2), *pair(T3),
        "  (and 1 more task)",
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
        f'  <- Task {T1}  "Round totals per currency"',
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
        *pair(T1),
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
        "    no session in the history made this commit",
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
