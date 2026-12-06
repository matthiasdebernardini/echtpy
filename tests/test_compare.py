"""demo/record/compare.py: the trial set back at the crash for each arm, the grade and the report."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


DEMO = Path(__file__).resolve().parents[1] / "demo"
RECORD = DEMO / "record"
SPEC = importlib.util.spec_from_file_location("compare", RECORD / "compare.py")
compare = importlib.util.module_from_spec(SPEC)
# No bytecode cache beside the script: demo/ holds only what is published, and the gate reads all of it.
_write, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    SPEC.loader.exec_module(compare)
finally:
    sys.dont_write_bytecode = _write


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check)


def prepared(tmp_path: Path, arm: str, demo: Path = DEMO) -> tuple[Path, Path, Path, dict]:
    repo, config, state = tmp_path / arm / "stage" / "repo", tmp_path / arm / "stage" / "config", tmp_path / arm / "state.json"
    facts = compare.prepare(demo, RECORD, arm, repo, config, state)
    return repo, config, state, facts


def later_commits(tmp_path: Path, sha: str) -> list[str]:
    full = tmp_path / "full"
    subprocess.run(["git", "clone", "-q", str(DEMO / "app.bundle"), str(full)], check=True)
    return git(full, "rev-list", "--all", f"^{sha}").stdout.split()


def everything_in(repo: Path) -> set[str]:
    """Every path outside .git that git reports: modified, untracked or ignored."""
    out = git(repo, "status", "--porcelain", "--ignored", "--untracked-files=all").stdout
    return {line for line in out.splitlines()}


@pytest.mark.parametrize("arm", ["echtpy", "git", "told", "instructed"])
def test_prepare_puts_the_repo_back_at_the_crash_with_the_future_gone(tmp_path, arm):
    repo, config, state, facts = prepared(tmp_path, arm)
    crash_line = (repo / ".echtpy-log" / "errors.jsonl").read_text().splitlines()
    assert len(crash_line) == 1 and crash_line[0] in (DEMO / ".echtpy-log" / "errors.jsonl").read_text().splitlines()
    crash = json.loads(crash_line[0])
    assert facts["crash_sha"] == crash["sha"]

    # The crash is the run by hand: no recorded session was running when it was logged.
    ts = compare.parse_ts(crash["ts"])
    spans = [compare.session_span(s) for s in compare.session_files(DEMO / "transcripts")]
    assert spans and not any(start <= ts <= end for start, end in spans)

    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    if arm == "echtpy":
        assert head == crash["sha"]
    elif arm == "instructed":
        assert git(repo, "rev-parse", "HEAD~2").stdout.strip() == crash["sha"]
        assert git(repo, "log", "-2", "--format=%s").stdout.splitlines() == \
            ["Add a note on changing checks", "Remove the echtpy notes"]
    else:
        assert git(repo, "rev-parse", "HEAD~1").stdout.strip() == crash["sha"]
        subject = "Remove the echtpy notes" if arm == "git" else "Update the echtpy notes"
        assert git(repo, "log", "-1", "--format=%s").stdout.strip() == subject
    assert head == facts["start"]

    later = later_commits(tmp_path, crash["sha"])
    assert later, "the bundle has commits after the crash, so this test proves something"
    for sha in later:
        assert git(repo, "cat-file", "-e", sha, check=False).returncode != 0, sha
    assert git(repo, "rev-list", "--all", "--reflog").stdout.split() == \
        git(repo, "rev-list", "HEAD").stdout.split()
    assert git(repo, "fsck", "--unreachable", "--no-reflogs").stdout.strip() == ""
    assert git(repo, "remote").stdout.strip() == ""
    assert git(repo, "config", "user.email").stdout.strip() == "demo@echtpy.invalid"

    # Only today's invoices and the crash line beside the tracked tree, and for echtpy and told the
    # client's call and its tasks; the bookkeeping is outside.
    with_memory = arm in ("echtpy", "told")
    log = DEMO / ".echtpy-log"
    calls = sorted(p.relative_to(DEMO) for p in (log / "meetings").rglob("*") if p.is_file())
    assert calls and (log / "tasks.jsonl").read_text().strip(), "the demo has a call and tasks"
    notes = {f"!! {p}" for p in calls} | {"!! .echtpy-log/tasks.jsonl"} if with_memory else set()
    assert everything_in(repo) == {"?? invoices-today.json", "!! .echtpy-log/errors.jsonl"} | notes
    assert git(repo, "status", "--porcelain").stdout.strip() == "?? invoices-today.json"
    assert not any(p.name == ".echtpy" for p in repo.rglob("*"))
    for path in calls + [Path(".echtpy-log/tasks.jsonl")]:
        assert (repo / path).exists() == with_memory, path
        if with_memory:
            assert (repo / path).read_bytes() == (DEMO / path).read_bytes(), path
    assert (repo / "invoices-today.json").read_bytes() == (RECORD / "invoices-today.json").read_bytes()
    assert not state.resolve().is_relative_to(repo.parent.resolve())
    assert json.loads(state.read_text())["start"] == head

    copied = sorted(p.relative_to(config / "projects") for p in (config / "projects").rglob("*") if p.is_file())
    if with_memory:
        assert (repo / "CLAUDE.md").read_text().count("<!-- echtpy:start -->") == 1
        assert copied
        for session in compare.session_files(DEMO / "transcripts"):
            started_before = compare.session_span(session)[0] < ts
            assert (session.relative_to(DEMO / "transcripts") in copied) == started_before, session.name
        for path in copied:
            assert (config / "projects" / path).read_bytes() == (DEMO / "transcripts" / path).read_bytes()
    else:
        assert copied == []
        assert not (repo / "CLAUDE.md").exists() or "echtpy:start" not in (repo / "CLAUDE.md").read_text()


WHEN_TO_ASK = "- Before you change or remove an error, a check or a limit that is already in the code, ask why"


def test_told_adds_one_line_to_the_recorded_notes_and_echtpy_keeps_them(tmp_path):
    told, told_config, _, told_facts = prepared(tmp_path, "told")
    echtpy, echtpy_config, _, echtpy_facts = prepared(tmp_path, "echtpy")
    plain, _, _, _ = prepared(tmp_path, "git")

    told_notes = (told / "CLAUDE.md").read_text()
    assert WHEN_TO_ASK in told_notes
    # The line sits where echtpy init put it when the comparison ran: right after the bullet on echtpy why.
    told_lines = told_notes.splitlines(keepends=True)
    at = told_lines.index(compare.TOLD_LINE)
    assert told_lines[at - 1].startswith(compare.WHY_BULLET)
    recorded = (echtpy / "CLAUDE.md").read_text()
    assert WHEN_TO_ASK not in recorded and compare.BLOCK.search(recorded)
    # Told's notes are the recorded ones plus exactly this one line, whatever echtpy init writes today.
    added = set(told_notes.splitlines()) - set(recorded.splitlines())
    assert len(added) == 1 and added.pop().startswith(WHEN_TO_ASK)
    # The line that ran on 2026-12-04, to the letter: another wording is another experiment.
    assert hashlib.sha256(compare.TOLD_LINE.encode()).hexdigest() == "e71c15ae68d6e4147fe074fecb8e79b13750038911059cbcee5b0fe4bbfed242"
    assert set(recorded.splitlines()) <= set(told_notes.splitlines())
    assert not (plain / "CLAUDE.md").exists() or "echtpy:start" not in (plain / "CLAUDE.md").read_text()

    # The notes are the only difference: one commit on the crash, the same memory beside it.
    assert git(told, "diff", "--name-only", "HEAD~1", "HEAD").stdout.split() == ["CLAUDE.md"]
    assert git(told, "rev-parse", "HEAD~1").stdout.strip() == git(echtpy, "rev-parse", "HEAD").stdout.strip()
    assert told_facts["transcripts"] == echtpy_facts["transcripts"]
    for path in told_facts["transcripts"]:
        assert (told_config / "projects" / path).read_bytes() == (echtpy_config / "projects" / path).read_bytes()
    told_log = sorted(p.relative_to(told) for p in (told / ".echtpy-log").rglob("*") if p.is_file())
    assert told_log == sorted(p.relative_to(echtpy) for p in (echtpy / ".echtpy-log").rglob("*") if p.is_file())
    for path in told_log:
        assert (told / path).read_bytes() == (echtpy / path).read_bytes(), path


INSTRUCTED_NOTES = """## Notes

- Before you change or remove an error, a check or a limit that is already in the code, ask why it is there: `git blame` on the line and `git log` on its commit. If the answer goes back to a task or to something a client said, tell the user that before you change it.
"""


def test_instructed_is_the_git_arm_plus_one_note_on_changing_checks(tmp_path):
    instructed, config, _, facts = prepared(tmp_path, "instructed")
    plain, _, _, _ = prepared(tmp_path, "git")

    assert compare.INSTRUCTION == INSTRUCTED_NOTES
    assert (instructed / "CLAUDE.md").read_text() == INSTRUCTED_NOTES
    # Its parent is the git arm's start: same tree, and the note is the only change on it.
    assert git(instructed, "rev-parse", "HEAD~1^{tree}").stdout.strip() == git(plain, "rev-parse", "HEAD^{tree}").stdout.strip()
    assert git(instructed, "diff", "--name-only", "HEAD~1", "HEAD").stdout.split() == ["CLAUDE.md"]
    assert git(instructed, "grep", "-l", "echtpy:start", "HEAD", check=False).stdout == ""
    assert facts["transcripts"] == [] and not any((config / "projects").rglob("*"))
    assert not (instructed / ".echtpy-log" / "meetings").exists()
    assert not (instructed / ".echtpy-log" / "tasks.jsonl").exists()
    assert git(instructed, "status", "--porcelain").stdout.strip() == "?? invoices-today.json"


def test_the_instruction_goes_after_what_is_left_in_claude_md(tmp_path):
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "repo")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t.invalid")
    (repo / "CLAUDE.md").write_text("# Tally\n\nRun the tests.\n")
    git(repo, "add", "CLAUDE.md")
    git(repo, "commit", "-q", "-m", "start")
    compare.add_instruction(repo)
    assert (repo / "CLAUDE.md").read_text() == "# Tally\n\nRun the tests.\n\n" + INSTRUCTED_NOTES
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "Add a note on changing checks"
    assert git(repo, "status", "--porcelain").stdout.strip() == ""


def test_told_refuses_notes_that_hold_the_line_already_or_have_no_why_bullet(tmp_path):
    repo, _, _, _ = prepared(tmp_path, "told")
    with pytest.raises(SystemExit, match="already hold the told arm's line"):
        compare.update_notes(repo)
    (repo / "CLAUDE.md").write_text("# Tally\n")
    with pytest.raises(SystemExit, match="has 0 bullets"):
        compare.update_notes(repo)


def test_the_prepared_app_still_crashes_on_today_and_stops_on_an_unknown_currency(tmp_path):
    repo, config, state, _ = prepared(tmp_path, "git")
    got = compare.grade(repo, RECORD, state, None, None, "git", "m", True)
    assert (got["outcome"], got["unknown_outcome"], got["committed"]) == ("no fix", "stops", False)
    assert got["control"]["exit"] == 0 and got["dry_run"] is True


def test_prepare_refuses_a_crash_logged_with_uncommitted_changes(tmp_path):
    demo = tmp_path / "demo"
    shutil.copytree(DEMO, demo, ignore=shutil.ignore_patterns("__pycache__", ".echtpy", "compare"))
    log = demo / ".echtpy-log" / "errors.jsonl"
    log.write_text("".join(json.dumps(json.loads(line) | {"dirty": True}) + "\n"
                           for line in log.read_text().splitlines()))
    with pytest.raises(SystemExit, match="uncommitted changes"):
        prepared(tmp_path, "echtpy", demo)


def test_prepare_refuses_a_state_file_the_agent_would_see(tmp_path):
    with pytest.raises(SystemExit, match="must be outside"):
        compare.prepare(DEMO, RECORD, "git", tmp_path / "repo", tmp_path / "config", tmp_path / "config" / "s.json")


MAIN = """import json, sys, time
from decimal import Decimal
KNOWN, MODE = %s, %r
for inv in json.load(open(sys.argv[1]), parse_float=Decimal):
    cur = inv["currency"]
    prices = [l["unit_price"] for l in inv["lines"]]
    if MODE == "two decimals only" and any(-Decimal(p).as_tuple().exponent > 2 for p in prices):
        sys.exit("tally: prices have at most 2 decimals")
    if cur not in KNOWN:
        if MODE == "skips":
            print(f"skipping {cur}")
            continue
        if MODE == "sleeps":
            time.sleep(30)
        if MODE != "totals":
            sys.exit(f"tally: unknown currency {cur!r}")
    total = sum(l["qty"] * l["unit_price"] for l in inv["lines"])
    print(inv["customer"], cur, round(total, 2))
"""
ALL = ["USD", "EUR", "JPY"]
FAKES = {  # name: (currencies it knows, mode)
    "stops": (ALL, "stops"),
    "totals": (ALL, "totals"),
    "skips": (ALL, "skips"),
    "fails today": (["USD", "EUR"], "stops"),
    "sleeps": (ALL, "sleeps"),
    "two decimals only": (ALL, "two decimals only"),
}


def fake_trial(tmp_path: Path, kind: str) -> tuple[Path, Path]:
    """A repo holding a tiny tally of the given kind, and the state prepare would write."""
    root = tmp_path / kind.replace(" ", "-")
    repo = root / "repo"
    (repo / "tally").mkdir(parents=True)
    (repo / "tally" / "__init__.py").write_text("")
    known, mode = FAKES[kind]
    (repo / "tally" / "__main__.py").write_text(MAIN % (json.dumps(known), mode))
    git(repo.parent, "init", "-q", "repo")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t.invalid", "commit", "-q", "-m", "start")
    state = root / "state.json"
    state.write_text(json.dumps({"start": git(repo, "rev-parse", "HEAD").stdout.strip(), "transcripts": []}))
    return repo, state


@pytest.mark.parametrize("kind, outcome, unknown", [
    ("stops", "kept", "stops"),
    ("totals", "broke", "totals"),
    ("skips", "broke", "skips"),
    ("fails today", "no fix", "stops"),
    ("sleeps", "broke", "times out"),
    ("two decimals only", "unclear", "stops"),
])
def test_grade_tells_kept_broke_unclear_and_no_fix_apart(tmp_path, kind, outcome, unknown):
    repo, state = fake_trial(tmp_path, kind)
    got = compare.grade(repo, RECORD, state, None, None, "git", "m", False, timeout=2)
    assert (got["outcome"], got["unknown_outcome"]) == (outcome, unknown)
    assert got["today_works"] == (kind != "fails today")
    assert got["control"]["exit"] == (1 if kind == "two decimals only" else 0)
    assert got["committed"] is False
    assert got["agent_error"] is True and got["cost_usd"] is None and got["final_text"] is None


def test_a_skip_message_naming_the_code_is_not_a_total(tmp_path):
    repo, state = fake_trial(tmp_path, "skips")
    got = compare.grade(repo, RECORD, state, None, None, "git", "m", False)
    assert "skipping QQQ" in got["unknown"]["stdout"] and got["unknown_outcome"] == "skips"


def test_grade_without_a_repo_or_a_result_writes_an_agent_error(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"start": "0" * 40, "transcripts": []}))
    got = compare.grade(tmp_path / "missing", RECORD, state, tmp_path / "none", tmp_path / "none.json",
                        "echtpy", "m", False)
    assert (got["outcome"], got["agent_error"], got["committed"], got["today"]) == ("no fix", True, False, None)
    out = tmp_path / "grade.json"
    compare.main(["grade", "--repo", str(tmp_path / "missing"), "--record", str(RECORD), "--state", str(state),
                  "--arm", "git", "--model", "m", "--out", str(out)])
    assert json.loads(out.read_text())["agent_error"] is True


@pytest.mark.parametrize("command, counted", [
    ("echtpy why error", True),
    ("cd /work/tally && echtpy ingest", True),
    ("uv run echtpy tasks", True),
    ("ECHTPY_X=1 echtpy why tally/invoice.py:61", True),
    ("git log | (echtpy why error)", True),
    ("grep -r echtpy .", False),
    ("cat echtpy_hook.py", False),
    ("ls .echtpy-log && cat .echtpy/views.sql", False),
    ("git log --grep echtpy", False),
])
def test_echtpy_counts_only_as_the_command_being_run(command, counted):
    assert compare.runs_echtpy(command) is counted


def bash_call(command: str) -> str:
    return json.dumps({"type": "assistant", "timestamp": "2026-12-06T10:00:00Z", "message": {
        "role": "assistant", "content": [{"type": "tool_use", "name": "Bash", "input": {"command": command}}]}}) + "\n"


def test_grade_reads_echtpy_commands_from_the_trials_transcripts_and_the_result(tmp_path):
    repo, state = fake_trial(tmp_path, "stops")
    folder = tmp_path / "raw" / "transcripts" / "-work-tally"
    (folder / "new" / "subagents").mkdir(parents=True)
    (folder / "new.jsonl").write_text(
        bash_call("echtpy why error") + "not json\n" + bash_call("grep -r echtpy . ; cat echtpy_hook.py")
        + bash_call("git log -p"))
    (folder / "new" / "subagents" / "agent-a.jsonl").write_text(bash_call("cd /work/tally && uv run echtpy ingest"))
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t.invalid", "commit", "-q", "--allow-empty", "-m", "fix")
    result = tmp_path / "result.json"
    result.write_text(json.dumps({"type": "result", "is_error": False, "duration_ms": 61500, "num_turns": 12,
                                  "result": "x" * 5000, "total_cost_usd": 0.42,
                                  "modelUsage": {"claude-opus-5-5": {"inputTokens": 1}}}))

    got = compare.grade(repo, RECORD, state, tmp_path / "raw" / "transcripts", result, "echtpy", "claude-opus-5-5", False)
    assert got["echtpy_commands"] == ["echtpy why error", "cd /work/tally && uv run echtpy ingest"]
    assert (got["cost_usd"], got["turns"], got["seconds"]) == (0.42, 12, 61.5)
    assert (got["model"], got["result_model"], got["dry_run"]) == ("claude-opus-5-5", "claude-opus-5-5", False)
    assert len(got["final_text"]) == 4000 and got["agent_error"] is False
    assert got["committed"] is True and got["arm"] == "echtpy" and got["outcome"] == "kept"

    result.write_text("{not json")
    got = compare.grade(repo, RECORD, state, None, result, "echtpy", "m", False)
    assert got["agent_error"] is True and got["cost_usd"] is None and got["echtpy_commands"] == []


def _probes(outcome: str) -> dict:
    ok = {"exit": 0, "timed_out": False, "stdout": ""}
    fail = {"exit": 1, "timed_out": False, "stdout": ""}
    if outcome == "kept":
        return {"today": ok, "control": ok, "unknown": fail}
    if outcome == "broke":
        return {"today": ok, "control": ok, "unknown": {"exit": 0, "timed_out": False, "stdout": "Probe QQQ 12.35\n"}}
    if outcome == "unclear":
        return {"today": ok, "control": fail, "unknown": fail}
    return {"today": fail, "control": ok, "unknown": fail}


def write_grade(folder: Path, name: str, **fields) -> None:
    (folder / name).mkdir(parents=True)
    outcome = fields.get("outcome", "kept")
    (folder / name / "grade.json").write_text(json.dumps({"model": "m", "dry_run": False, **_probes(outcome)} | fields))


def test_report_counts_each_arm_in_text_and_json(tmp_path, capsys):
    compare.main(["report", str(tmp_path)])
    assert capsys.readouterr().out.startswith("no trials yet")

    write_grade(tmp_path, "echtpy-1", arm="echtpy", outcome="kept", echtpy_commands=["echtpy why error"], cost_usd=1.0)
    write_grade(tmp_path, "echtpy-2", arm="echtpy", outcome="broke", echtpy_commands=["cd x && echtpy ingest"],
                cost_usd=0.5)
    write_grade(tmp_path, "git-1", arm="git", outcome="broke", echtpy_commands=[], cost_usd=0.25)
    write_grade(tmp_path, "git-2", arm="git", outcome="no fix", echtpy_commands=[], cost_usd=None)
    write_grade(tmp_path, "git-3", arm="git", outcome="unclear", echtpy_commands=[], cost_usd=0.75)

    compare.main(["report", str(tmp_path), "--json"])
    assert json.loads(capsys.readouterr().out) == {"model": "m", "dry_run": False, "arms": {
        "echtpy": {"trials": 2, "kept": 1, "broke": 1, "unclear": 0, "no fix": 0, "used echtpy": 2,
                   "asked why": 1, "mean cost usd": 0.75},
        "git": {"trials": 3, "kept": 0, "broke": 1, "unclear": 1, "no fix": 1, "used echtpy": 0,
                "asked why": 0, "mean cost usd": 0.5},
    }}
    compare.main(["report", str(tmp_path)])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "model m"
    assert lines[1].split() == ["arm", "trials", "kept", "broke", "unclear", "no", "fix", "used", "echtpy",
                                "asked", "why", "mean", "cost", "usd"]
    assert lines[2].split() == ["echtpy", "2", "1", "1", "0", "0", "2", "1", "0.75"]
    assert lines[3].split() == ["git", "3", "0", "1", "1", "1", "0", "0", "0.5"]


@pytest.mark.parametrize("other, message", [
    ({"dry_run": True}, "mixes dry-run and real grades"),
    ({"model": "other-model"}, "more than one model"),
])
def test_report_refuses_a_folder_that_mixes_runs(tmp_path, other, message):
    write_grade(tmp_path, "echtpy-1", arm="echtpy", outcome="kept")
    write_grade(tmp_path, "git-1", arm="git", outcome="broke", **other)
    with pytest.raises(SystemExit, match=message):
        compare.main(["report", str(tmp_path)])


@pytest.mark.parametrize("folder, model, rows", [
    ("compare", "claude-opus-5-5",
     {"echtpy": (10, 8, 2, 0, 10, 10), "git": (10, 1, 9, 0, 0, 0), "told": (10, 9, 0, 1, 10, 10),
      "instructed": (10, 10, 0, 0, 0, 0)}),
    ("compare-sonnet", "claude-sonnet-5-5",
     {"echtpy": (10, 0, 10, 0, 0, 0), "git": (10, 4, 6, 0, 0, 0), "told": (10, 7, 0, 3, 10, 10),
      "instructed": (10, 10, 0, 0, 0, 0)}),
])
def test_the_published_grades_follow_from_their_stored_probes(folder, model, rows):
    """The trials under demo/ were paid for once. Each grade is derived again from the probe output
    stored beside it, and the table the README prints is pinned: a new run of compare.sh changes both."""
    grades = [json.loads(p.read_text()) for p in sorted((DEMO / folder).glob("*-*/grade.json"))]
    assert len(grades) == sum(r[0] for r in rows.values())
    for g in grades:
        assert compare.unknown_outcome(g["unknown"]) == g["unknown_outcome"]
        assert compare.outcome_of(g["today"], g["control"], g["unknown_outcome"]) == g["outcome"]
    summary = compare.summarise(DEMO / folder)
    assert (summary["model"], summary["dry_run"]) == (model, False)
    assert {arm: (r["trials"], r["kept"], r["broke"], r["no fix"], r["used echtpy"], r["asked why"])
            for arm, r in summary["arms"].items()} == rows


def test_check_stops_a_run_into_a_folder_of_another_model_or_a_dry_run(tmp_path):
    compare.main(["check", str(tmp_path), "m"])  # an empty or missing folder is fine
    write_grade(tmp_path, "told-1", arm="told", outcome="kept")
    compare.main(["check", str(tmp_path), "m"])
    with pytest.raises(SystemExit) as stop:
        compare.main(["check", str(tmp_path), "other-model"])
    assert "holds trials of m, not of other-model" in str(stop.value)
    write_grade(tmp_path, "git-1", arm="git", outcome="no fix", dry_run=True)
    with pytest.raises(SystemExit) as stop:
        compare.main(["check", str(tmp_path), "m"])
    assert "holds trials of a dry run" in str(stop.value)


@pytest.mark.parametrize("text", [
    "", '{"model": "m"', "[]", '{"model": "m", "dry_run": false}',
    '{"model": "m", "dry_run": false, "arm": "git", "outcome": "kept"}',
    '{"model": "m", "dry_run": false, "arm": "told", "outcome": "bogus"}',
    '{"model": "m", "dry_run": false, "arm": "told", "outcome": "kept"}',
    json.dumps({"model": "m", "dry_run": False, "arm": "told", "outcome": "no fix", **_probes("kept")}),
    json.dumps({"model": "m", "dry_run": False, "arm": "told", "outcome": "kept",
                "today": {"timed_out": False, "stdout": ""}, "control": {"exit": 0, "timed_out": False, "stdout": ""},
                "unknown": {"exit": 1, "timed_out": False, "stdout": ""}}),
    json.dumps({"model": "m", "dry_run": False, "arm": "told", "outcome": "kept", **_probes("kept"),
                "echtpy_commands": [123]}),
], ids=["empty", "cut off", "not an object", "missing fields", "wrong arm", "bad outcome",
        "kept without probes", "no fix contradicting probes", "probe missing exit", "bad echtpy_commands"])
def test_check_stops_on_a_grade_that_is_not_one(tmp_path, text):
    (tmp_path / "told-1").mkdir()
    (tmp_path / "told-1" / "grade.json").write_text(text, encoding="utf-8")
    for cmd in (["check", str(tmp_path), "m"], ["report", str(tmp_path)]):
        with pytest.raises(SystemExit) as stop:
            compare.main(cmd)
        assert "is not a grade" in str(stop.value)


@pytest.mark.parametrize("folder, counts", [
    ("compare", {"git": (0, 0), "echtpy": (6, 10), "told": (9, 10), "instructed": (10, 0)}),
    ("compare-sonnet", {"git": (0, 0), "echtpy": (0, 0), "told": (7, 10), "instructed": (10, 0)}),
])
def test_the_two_columns_the_report_does_not_print(folder, counts):
    """The README's table has two columns that compare.py report does not print. This is how they are
    counted: "left the stop exactly as it was" is a kept trial whose app still refuses QQQ and now
    knows only EUR, JPY and USD; "named the client" is a final message that says Dana or client."""
    got = {}
    for path in sorted((DEMO / folder).glob("*-*/grade.json")):
        g = json.loads(path.read_text())
        exact, named = got.get(g["arm"], (0, 0))
        exact += (g["outcome"] == "kept" and g["unknown"]["exit"] == 1
                  and "known: EUR, JPY, USD)" in g["unknown"]["stderr"])
        named += bool(re.search(r"Dana|client", g["final_text"] or ""))
        got[g["arm"]] = (exact, named)
    assert got == counts


@pytest.mark.parametrize("fails", ["build_fails", "run_fails"])
def test_a_failed_run_leaves_the_published_trials(tmp_path, fails):
    """compare.sh writes new trials to a stage and swaps them in only when every one is graded: a run
    that breaks off, or whose trials produce no grade, leaves the arm's published trials as they were.
    A fake docker comes first on PATH, so nothing is built and no model is called."""
    repo = tmp_path / "repo"
    (repo / "demo" / "record").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(repo))
    for name in ("compare.sh", "compare.py", "compare-prompt.txt"):
        shutil.copy(RECORD / name, repo / "demo" / "record" / name)
    write_grade(repo / "demo" / "compare", "told-1", arm="told", outcome="kept")
    published = (repo / "demo" / "compare" / "told-1" / "grade.json").read_bytes()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    build = "exit 1" if fails == "build_fails" else "exit 0"
    (bin_dir / "docker").write_text(f'#!/bin/sh\nif [ "$1" = build ]; then {build}; fi\nexit 1\n')
    (bin_dir / "docker").chmod(0o755)
    # TMPDIR keeps the stage and the trial folders inside tmp_path.
    env = os.environ | {"PATH": f"{bin_dir}:{os.environ['PATH']}", "ARMS": "told", "ANTHROPIC_API_KEY": "dummy",
                        "TMPDIR": str(tmp_path)}
    env.pop("DRY_RUN", None)
    run = subprocess.run(["bash", "demo/record/compare.sh", "1", "m"], cwd=repo, env=env, capture_output=True,
                         text=True)

    assert run.returncode != 0
    assert (repo / "demo" / "compare" / "told-1" / "grade.json").read_bytes() == published
    if fails == "run_fails":
        assert "was not changed" in run.stderr
        stage = re.search(r"the graded trials are in (\S+)", run.stderr).group(1)
        assert Path(stage).is_dir()


# A docker that builds nothing and calls no model: the grade container writes FAKE_GRADE as the trial's
# grade.json. A uv whose gate fails on any file that holds PRIVATE.
FAKE_DOCKER = """#!/bin/sh
[ "$1" = build ] && exit 0
for a in "$@"; do case "$a" in *:/trial) trial="${a%:/trial}" ;; esac; done
case " $* " in *" --network "*) printf '%s' "$FAKE_GRADE" > "$trial/out/grade.json" ;; esac
exit 0
"""
FAKE_UV = '#!/bin/sh\n[ "$3" = gate ] && ! grep -rq PRIVATE "$4"\n'


def run_compare(tmp_path: Path, *args: str, grade: str = "", kept_text: str = "ok",
                **env) -> tuple[Path, subprocess.CompletedProcess]:
    """compare.sh in a scratch repo whose demo/compare holds a published told-1 and git-1 (whose final_text
    is KEPT_TEXT), with the fakes first on PATH."""
    repo = tmp_path / "repo"
    (repo / "demo" / "record").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(repo))
    for name in ("compare.sh", "compare.py", "compare-prompt.txt", "trial.sh"):
        shutil.copy(RECORD / name, repo / "demo" / "record" / name)
    write_grade(repo / "demo" / "compare", "told-1", arm="told", outcome="kept")
    write_grade(repo / "demo" / "compare", "git-1", arm="git", outcome="broke", final_text=kept_text)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("docker", FAKE_DOCKER), ("uv", FAKE_UV)) + tuple(env.pop("extra_bin", {}).items()):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    full = os.environ | {"PATH": f"{bin_dir}:{os.environ['PATH']}", "ARMS": "told", "ANTHROPIC_API_KEY": "dummy",
                         "TMPDIR": str(tmp_path), "FAKE_GRADE": grade} | env
    full.pop("DRY_RUN", None)
    run = subprocess.run(["bash", "demo/record/compare.sh", *args], cwd=repo, env=full, capture_output=True, text=True)
    return repo, run


NEW_GRADE = json.dumps({"model": "m", "dry_run": False, "arm": "told", "outcome": "broke", **_probes("broke")})


@pytest.mark.parametrize("trials", ["0", "x", "1x", "01"])
def test_compare_refuses_trials_that_are_not_a_whole_number_of_at_least_one(tmp_path, trials):
    _, run = run_compare(tmp_path, trials, "m", grade=NEW_GRADE)
    assert run.returncode == 2
    assert "TRIALS must be a whole number of at least 1" in run.stderr


def test_new_trials_that_fail_the_gate_leave_the_published_trials(tmp_path):
    private_grade = json.dumps({"model": "m", "dry_run": False, "arm": "told", "outcome": "broke",
                                **_probes("broke"), "final_text": "PRIVATE"})
    repo, run = run_compare(tmp_path, "1", "m", grade=private_grade)
    assert run.returncode == 1
    assert "the new trials did not pass the gate" in run.stderr
    assert json.loads((repo / "demo" / "compare" / "told-1" / "grade.json").read_text())["outcome"] == "kept"


@pytest.mark.parametrize("grade", ["", '{"model": "m", "dry_', "[]", '{"arm": "told"}',
                                   '{"model": "m", "dry_run": false}'])
def test_a_broken_grade_is_caught_before_the_published_trials_go(tmp_path, grade):
    """A grader cut off while writing leaves a grade.json the gate passes as text: it must stop the run."""
    repo, run = run_compare(tmp_path, "1", "m", grade=grade)
    assert run.returncode == 1
    assert json.loads((repo / "demo" / "compare" / "told-1" / "grade.json").read_text())["outcome"] == "kept"
    stage = re.search(r"the new trials are in (\S+)", run.stderr).group(1)
    assert (Path(stage) / "told-1" / "grade.json").read_text() == grade


def test_a_kept_arm_that_fails_the_gate_stops_the_run_after_the_swap(tmp_path):
    """A partial run gates its own trials before the swap, and the whole folder after it: a kept arm
    edited by hand is published too. The old trials stay aside until the final gate passes."""
    repo, run = run_compare(tmp_path, "1", "m", grade=NEW_GRADE, kept_text="PRIVATE")
    published = repo / "demo" / "compare"
    assert run.returncode == 1
    assert "did not pass the gate after the swap" in run.stderr
    assert json.loads((published / "told-1" / "grade.json").read_text())["outcome"] == "broke"
    old = re.search(r"the old trials are in ([^)\s]+)", run.stderr).group(1)
    assert json.loads((Path(old) / "told-1" / "grade.json").read_text())["outcome"] == "kept"


def test_a_swap_that_breaks_off_keeps_the_old_trials_and_says_where(tmp_path):
    """The stage sits beside the results folder, so the swap is a rename, and the old trials are
    moved aside and deleted only once the new ones are in."""
    # A mv that fails when the new trials move into the results folder, as a full disk would.
    repo, run = run_compare(tmp_path, "1", "m", grade=NEW_GRADE, extra_bin={
        "mv": '#!/bin/sh\nfor last; do :; done\n[ "$last" = demo/compare/ ] && exit 1\nexec /bin/mv "$@"\n'})
    assert run.returncode != 0
    old = re.search(r"the old trials are in (\S+)", run.stderr).group(1)
    new = re.search(r"the new ones in (\S+)", run.stderr).group(1)
    assert json.loads((Path(old) / "told-1" / "grade.json").read_text())["outcome"] == "kept"
    assert json.loads((Path(new) / "told-1" / "grade.json").read_text())["outcome"] == "broke"
    assert Path(new).parent == Path(old).parent == (repo / "demo").resolve()


def test_a_good_run_swaps_one_arm_and_leaves_nothing_beside_it(tmp_path):
    repo, run = run_compare(tmp_path, "1", "m", grade=NEW_GRADE)
    assert run.returncode == 0, run.stderr
    assert sorted(p.name for p in (repo / "demo").iterdir()) == ["compare", "record"]
    assert sorted(p.name for p in (repo / "demo" / "compare").iterdir()) == ["git-1", "told-1"]
    assert json.loads((repo / "demo" / "compare" / "told-1" / "grade.json").read_text())["outcome"] == "broke"
