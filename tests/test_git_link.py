import json
import os
import subprocess
from datetime import datetime, timedelta

import pytest

from echtpy import errors, gittables, linker, project, store

IDENTITY = {"GIT_AUTHOR_NAME": "Test Author", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test Author", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
# Every commit is written at +02:00, so its UTC time is two hours earlier.
BASE = datetime(2026, 12, 1, 8, 0, 0)


def git(repo, *args, when: datetime | None = None, authored: datetime | None = None) -> str:
    env = {**os.environ, **IDENTITY}
    if when:
        stamp = lambda t: (t + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+02:00")
        env |= {"GIT_AUTHOR_DATE": stamp(authored or when), "GIT_COMMITTER_DATE": stamp(when)}
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(repo, message: str, when: datetime, files: dict[str, str | None],
           authored: datetime | None = None) -> str:
    """Write (or delete, for None) files and commit them at a UTC time; returns the hash.
    authored is an earlier author time, as a rebase, an amend or a cherry-pick leaves it."""
    for name, text in files.items():
        if text is None:
            git(repo, "rm", "-q", name)
        else:
            (repo / name).write_text(text, encoding="utf-8")
            git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message, when=when, authored=authored)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def env(tmp_path):
    repo = tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    proj = project.resolve(repo=repo, store=tmp_path / "store", log=tmp_path / "log",
                           transcripts=tmp_path / "claude" / "projects", recorded_root=repo)
    con = store.open_staging(store.new_build(proj.store))
    yield repo, proj, con
    con.close()


def rows(con, sql):
    cur = con.execute(sql)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


# --- git tables ---------------------------------------------------------------

def test_empty_repo(env):
    repo, proj, con = env
    gittables.load(con, proj)
    assert con.execute("SELECT count(*) FROM commits").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM commit_files").fetchone()[0] == 0


def test_commits_and_files(env):
    repo, proj, con = env
    c1 = commit(repo, "add files", BASE, {"calc.py": "a\nb\n", "café.py": "x\n"})
    c2 = commit(repo, "change calc\n\nWhy it changed.\n\n"
                "Claude-Session: https://claude.ai/code/session_AbC123\n"
                "Co-Authored-By: Helper <helper@example.invalid>",
                BASE + timedelta(hours=1), {"calc.py": "a\nB\nc\n", "café.py": "x\ny\n"})
    c3 = commit(repo, "remove calc", BASE + timedelta(hours=2), {"calc.py": None})
    gittables.load(con, proj)

    commits = {r["hash"]: r for r in rows(con, "SELECT * FROM commits")}
    assert set(commits) == {c1, c2, c3}
    first, second = commits[c1], commits[c2]
    assert first["short"] == c1[:7]
    assert first["author_name"] == "Test Author" and first["author_email"] == "test@example.invalid"
    assert first["committed_at"] == BASE and first["authored_at"] == BASE
    assert first["parents"] == [] and first["is_merge"] is False
    assert first["claude_session"] is None and first["has_coauthor"] is False and first["body"] is None
    assert second["subject"] == "change calc"
    assert second["body"].startswith("Why it changed.")
    assert second["claude_session"] == "https://claude.ai/code/session_AbC123"
    assert second["has_coauthor"] is True
    assert second["parents"] == [c1]

    files = {(r["hash"], r["file"]): (r["status"], r["additions"], r["deletions"])
             for r in rows(con, "SELECT * FROM commit_files")}
    assert files == {
        (c1, "calc.py"): ("A", 2, 0), (c1, "café.py"): ("A", 1, 0),
        (c2, "calc.py"): ("M", 2, 1), (c2, "café.py"): ("M", 1, 0),
        (c3, "calc.py"): ("D", 0, 3),
    }


def test_merge_commit(env):
    repo, proj, con = env
    base = commit(repo, "base", BASE, {"a.txt": "a\n"})
    git(repo, "checkout", "-q", "-b", "side")
    side = commit(repo, "side", BASE + timedelta(hours=1), {"s.txt": "s\n"})
    git(repo, "checkout", "-q", "main")
    main = commit(repo, "main", BASE + timedelta(hours=2), {"m.txt": "m\n"})
    git(repo, "merge", "-q", "--no-edit", "side", when=BASE + timedelta(hours=3))
    merge = git(repo, "rev-parse", "HEAD")
    gittables.load(con, proj)

    commits = {r["hash"]: r for r in rows(con, "SELECT hash, parents, is_merge FROM commits")}
    assert set(commits) == {base, side, main, merge}
    assert commits[merge]["is_merge"] is True and commits[merge]["parents"] == [main, side]
    assert commits[side]["is_merge"] is False
    # A merge lists no files of its own: the lines came from the commits it joins.
    assert con.execute("SELECT count(*) FROM commit_files WHERE hash = ?", [merge]).fetchone()[0] == 0
    assert con.execute("SELECT file FROM commit_files WHERE hash = ?", [side]).fetchall() == [("s.txt",)]


def test_control_bytes_in_commit_messages(env):
    # git allows \x1c-\x1f in messages and paths; only NUL is refused, so only NUL may frame.
    repo, proj, con = env
    c1 = commit(repo, "subj \x1f here\n\nbody has \x1e rs byte\nand \x1d gs byte \x1d",
                BASE, {"p\x1eq.txt": "a\n"})
    git(repo, "commit", "-q", "--allow-empty", "-m", "empty \x1d", when=BASE + timedelta(hours=1))
    empty = git(repo, "rev-parse", "HEAD")
    c3 = commit(repo, "after", BASE + timedelta(hours=2), {"p\x1eq.txt": "a\nb\n", "x.txt": "x\n"})
    gittables.load(con, proj)

    commits = {r["hash"]: r for r in rows(con, "SELECT hash, subject, body FROM commits")}
    assert set(commits) == {c1, empty, c3}
    assert commits[c1]["subject"] == "subj \x1f here"
    # The trailing \x1d stays: only spaces, tabs and line ends are stripped from a body.
    assert commits[c1]["body"] == "body has \x1e rs byte\nand \x1d gs byte \x1d"
    assert commits[empty]["subject"] == "empty \x1d" and commits[empty]["body"] is None
    files = {(r["hash"], r["file"]): (r["status"], r["additions"], r["deletions"])
             for r in rows(con, "SELECT * FROM commit_files")}
    assert files == {
        (c1, "p\x1eq.txt"): ("A", 1, 0),
        (c3, "p\x1eq.txt"): ("M", 1, 0), (c3, "x.txt"): ("A", 1, 0),
    }


# --- the commit-to-session rule -----------------------------------------------

def at(minutes: float) -> datetime:
    return BASE + timedelta(minutes=minutes)


def call(cid, session, start, end, *, commit_call=False, hashes=None, tool="Bash", in_repo=True):
    return {"id": cid, "tool_call_id": cid, "run_id": f"run_{cid}", "session_id": session,
            "tool_name": tool, "started_at": start, "ended_at": end, "in_repo": in_repo,
            "is_git_commit": commit_call, "commit_hashes": hashes}


@pytest.fixture
def linked(env):
    repo, proj, con = env
    h = {}
    h["hash"] = commit(repo, "c hash", at(0), {"f.txt": "1\n"})
    h["commit_win"] = commit(repo, "c commit window", at(10), {"f.txt": "2\n"})
    h["shell_win"] = commit(repo, "c shell window", at(20), {"f.txt": "3\n"})
    h["shared"] = commit(repo, "c shared window", at(30), {"f.txt": "4\n"})
    h["outside"] = commit(repo, "c outside", at(40), {"f.txt": "5\n"})
    h["continues"] = commit(repo, "c continues\n\nClaude-Session: https://claude.ai/code/session_Xyz9",
                            at(50), {"f.txt": "6\n"})
    h["same"] = commit(repo, "c same session\n\nClaude-Session: https://claude.ai/code/session_Same1",
                       at(60), {"f.txt": "7\n"})
    h["trailer_only"] = commit(repo, "c trailer only\n\nClaude-Session: https://claude.ai/code/session_Xyz9",
                               at(70), {"f.txt": "8\n"})
    h["two_calls"] = commit(repo, "c two calls", at(80), {"f.txt": "9\n"})
    # Written earlier, by whoever, and given a new commit time inside a later call.
    h["rebased"] = commit(repo, "c rebased", at(90), {"f.txt": "10\n"}, authored=at(85))
    h["amended"] = commit(repo, "c amended", at(92), {"f.txt": "11\n"}, authored=at(86))
    h["amended_printed"] = commit(repo, "c amended, hash printed", at(94), {"f.txt": "12\n"}, authored=at(87))
    gittables.load(con, proj)

    store.upsert(con, "sessions", [{"session_id": s, "started_at": at(-60)} for s in ("s1", "s2", "s3")])
    store.upsert(con, "session_bridges", [{"session_id": "s1", "bridge_id": "cse_Xyz9"},
                                          {"session_id": "s3", "bridge_id": "cse_Same1"}])
    store.upsert(con, "tool_calls", [
        # Rule 1, against a conflicting window in s2.
        call("t_hash", "s1", at(95), at(95.1), commit_call=True, hashes=[h["hash"][:7]]),
        call("t_hash_conflict", "s2", at(-0.1), at(0.1)),
        # Rule 2 wins over a plain shell window in s2.
        call("t_commit", "s1", at(9.9), at(10.01), commit_call=True),
        call("t_commit_conflict", "s2", at(9), at(11)),
        # Rule 3.
        call("t_shell", "s2", at(19.99), at(20.01)),
        # Shared by two sessions: no tie.
        call("t_shared1", "s1", at(29.9), at(30.1)),
        call("t_shared2", "s2", at(29.95), at(30.05)),
        # A Read call is not a shell call, and a shell call outside the repo does not count.
        call("t_read", "s3", at(39), at(41), tool="Read"),
        call("t_elsewhere", "s1", at(39), at(41), in_repo=False),
        # Tied to s2; its trailer names s1.
        call("t_cont", "s2", at(49.99), at(50.01), commit_call=True),
        # Tied to s3; its trailer names s3 itself.
        call("t_same", "s3", at(61), at(61.1), commit_call=True, hashes=[h["same"][:10]]),
        # Two calls, one session: tied, but no single call.
        call("t_two_a", "s3", at(79.99), at(80.01)),
        call("t_two_b", "s3", at(79.98), at(80.02)),
        # A rebase in a shell call, and an amend in a git commit call: neither wrote the commit.
        call("t_rebase", "s1", at(89.9), at(90.1)),
        call("t_amend", "s2", at(91.9), at(92.1), commit_call=True),
        # An amend that printed the new hash is tied by rule 1: the session did make that commit.
        call("t_amend_printed", "s3", at(93.9), at(94.1), commit_call=True, hashes=[h["amended_printed"][:7]]),
    ])
    linker.link(con, proj)
    made = {r["hash"]: r for r in rows(con, "SELECT * FROM commit_sessions")}
    cont = rows(con, "SELECT * FROM session_continues")
    return h, made, cont


def test_rule_hash_in_output_wins_over_window(linked):
    h, made, _ = linked
    assert made[h["hash"]] == {"hash": h["hash"], "session_id": "s1", "rule": "hash_in_output",
                               "tool_call_id": "t_hash", "run_id": "run_t_hash"}


def test_rule_commit_call_window(linked):
    h, made, _ = linked
    r = made[h["commit_win"]]
    assert (r["session_id"], r["rule"], r["tool_call_id"]) == ("s1", "commit_call_window", "t_commit")


def test_rule_shell_call_window(linked):
    h, made, _ = linked
    r = made[h["shell_win"]]
    assert (r["session_id"], r["rule"], r["tool_call_id"], r["run_id"]) == \
        ("s2", "shell_call_window", "t_shell", "run_t_shell")


def test_no_tie_when_shared_or_outside(linked):
    h, made, _ = linked
    assert h["shared"] not in made
    assert h["outside"] not in made


def test_a_commit_only_rewritten_in_a_call_is_not_tied_by_its_window(linked):
    h, made, _ = linked
    assert h["rebased"] not in made and h["amended"] not in made
    r = made[h["amended_printed"]]
    assert (r["session_id"], r["rule"], r["tool_call_id"]) == ("s3", "hash_in_output", "t_amend_printed")


def test_one_session_two_calls(linked):
    h, made, _ = linked
    r = made[h["two_calls"]]
    assert (r["session_id"], r["rule"], r["tool_call_id"], r["run_id"]) == \
        ("s3", "shell_call_window", None, None)


def test_trailer_gives_continues_not_made(linked):
    h, made, cont = linked
    assert made[h["continues"]]["session_id"] == "s2"
    assert h["trailer_only"] not in made
    assert cont == [{"session_id": "s2", "earlier_session_id": "s1", "via_commit": h["continues"]}]


def test_trailer_to_same_session_gives_nothing(linked):
    h, made, cont = linked
    assert made[h["same"]]["session_id"] == "s3" and made[h["same"]]["rule"] == "hash_in_output"
    assert not [c for c in cont if c["session_id"] == "s3"]


def commit_by(repo, author: str, message: str, when: datetime, files: dict[str, str]) -> str:
    """Commit as another author ("Name <email>") at a UTC time; returns the hash."""
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
        git(repo, "add", name)
    git(repo, "commit", "-q", f"--author={author}", "-m", message, when=when)
    return git(repo, "rev-parse", "HEAD")


def link_calls(con, proj, calls) -> dict:
    gittables.load(con, proj)
    store.upsert(con, "sessions", [{"session_id": s, "started_at": at(-60)} for s in ("s1", "s2")])
    store.upsert(con, "tool_calls", calls)
    linker.link(con, proj)
    return {r["hash"]: r for r in rows(con, "SELECT * FROM commit_sessions")}


def test_shell_window_ties_only_an_author_who_commits_from_the_sessions(env):
    repo, proj, con = env
    own = commit(repo, "own, by git commit", at(0), {"f.txt": "1\n"})
    fetched = commit_by(repo, "Other Person <other@example.invalid>", "made elsewhere, fetched later",
                        at(10), {"g.txt": "1\n"})
    scripted = commit(repo, "own, by a script", at(20), {"f.txt": "2\n"})
    made = link_calls(con, proj, [
        call("t_commit", "s1", at(-0.1), at(0.1), commit_call=True),
        # A long-running command that happens to cover the other person's commit time.
        call("t_long", "s2", at(5), at(15)),
        call("t_script", "s1", at(19.9), at(20.1)),
    ])
    assert made[own]["rule"] == "commit_call_window"
    assert fetched not in made
    r = made[scripted]
    assert (r["session_id"], r["rule"], r["tool_call_id"]) == ("s1", "shell_call_window", "t_script")


def test_shell_window_ties_nothing_without_a_git_commit_tie(env):
    repo, proj, con = env
    scripted = commit(repo, "own, by a script", at(20), {"f.txt": "1\n"})
    made = link_calls(con, proj, [call("t_script", "s1", at(19.9), at(20.1))])
    assert scripted not in made


def test_author_email_case_does_not_matter(env):
    repo, proj, con = env
    own = commit_by(repo, "Dev <Dev@Example.com>", "by git commit", at(0), {"f.txt": "1\n"})
    scripted = commit_by(repo, "Dev <dev@example.com>", "by a script", at(20), {"f.txt": "2\n"})
    made = link_calls(con, proj, [
        call("t_commit", "s1", at(-0.1), at(0.1), commit_call=True, hashes=[own[:7]]),
        call("t_script", "s2", at(19.9), at(20.1)),
    ])
    assert made[own]["rule"] == "hash_in_output"
    assert made[scripted]["rule"] == "shell_call_window" and made[scripted]["session_id"] == "s2"


def test_a_commit_shared_by_two_sessions_does_not_vouch_for_its_author(env):
    repo, proj, con = env
    shared = commit(repo, "by git commit, in two sessions' windows", at(0), {"f.txt": "1\n"})
    scripted = commit(repo, "by a script", at(10), {"f.txt": "2\n"})
    made = link_calls(con, proj, [
        call("t_commit1", "s1", at(-0.1), at(0.1), commit_call=True),
        call("t_commit2", "s2", at(-0.2), at(0.2), commit_call=True),
        call("t_long", "s1", at(5), at(15)),
    ])
    assert shared not in made and scripted not in made


def test_a_missing_or_empty_author_email_never_ties_by_shell_window(env):
    repo, proj, con = env
    own = commit_by(repo, "Dev <dev@example.com>", "by git commit", at(0), {"f.txt": "1\n"})
    own_empty = commit_by(repo, "Nobody <>", "by git commit, no email", at(5), {"f.txt": "2\n"})
    empty = commit_by(repo, "Nobody <>", "by a script, no email", at(20), {"f.txt": "3\n"})
    missing = commit_by(repo, "Dev <dev@example.com>", "by a script, email lost", at(21), {"f.txt": "4\n"})
    gittables.load(con, proj)
    con.execute("UPDATE commits SET author_email = NULL WHERE hash = ?", [missing])
    store.upsert(con, "sessions", [{"session_id": s, "started_at": at(-60)} for s in ("s1", "s2")])
    store.upsert(con, "tool_calls", [
        call("t_commit", "s1", at(-0.1), at(0.1), commit_call=True),
        call("t_commit_empty", "s1", at(4.9), at(5.1), commit_call=True),
        call("t_long", "s2", at(15), at(25)),
    ])
    linker.link(con, proj)
    made = {r["hash"]: r for r in rows(con, "SELECT * FROM commit_sessions")}
    assert con.execute("SELECT author_email FROM commits WHERE hash = ?", [empty]).fetchone() == ("",)
    assert made[own]["rule"] == made[own_empty]["rule"] == "commit_call_window"
    assert empty not in made and missing not in made


# --- errors -------------------------------------------------------------------

def write_log(proj, lines):
    proj.log.mkdir(parents=True, exist_ok=True)
    proj.errors_log.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def error_line(eid, sha, file="calc.py", line=2, **extra):
    return json.dumps({
        "id": eid, "ts": "2026-12-01T12:00:00+02:00", "type": "ZeroDivisionError",
        "message": "division by zero", "sha": sha, "dirty": False,
        "frames": [{"file": "main.py", "line": 5, "function": "<module>"},
                   {"file": file, "line": line, "function": "share"}], **extra})


def test_missing_error_log(env):
    repo, proj, con = env
    errors.load(con, proj)
    assert con.execute("SELECT count(*) FROM errors").fetchone()[0] == 0


def test_errors_with_blame(env, capsys):
    repo, proj, con = env
    first = commit(repo, "calc", BASE, {"calc.py": "def share(a, b):\n    return a / b\n"})
    second = commit(repo, "main", BASE + timedelta(hours=1),
                    {"calc.py": "def share(a, b):\n    return a / b\n# end\n", "main.py": "x\n"})
    write_log(proj, [
        error_line("err_00000000a1", second),
        "{not json",
        error_line("err_00000000a2", "0" * 40),
        "",
        error_line("err_00000000a3", second, line=99),
        json.dumps({"id": "err_00000000a4", "frames": []}),
    ])
    errors.load(con, proj)
    assert "skipped 2 malformed" in capsys.readouterr().err

    got = {r["error_id"]: r for r in rows(con, "SELECT * FROM errors")}
    assert set(got) == {"err_00000000a1", "err_00000000a2", "err_00000000a3"}
    e = got["err_00000000a1"]
    assert e["blame_commit"] == first
    assert (e["file"], e["line"], e["function"]) == ("calc.py", 2, "share")
    assert e["occurred_at"] == datetime(2026, 12, 1, 10, 0, 0)
    assert (e["exc_type"], e["message"], e["git_sha"], e["dirty"]) == \
        ("ZeroDivisionError", "division by zero", second, False)
    assert [f["file"] for f in json.loads(e["frames"])] == ["main.py", "calc.py"]
    assert e["source_line"] == 1
    assert got["err_00000000a2"]["blame_commit"] is None
    assert got["err_00000000a2"]["source_line"] == 3
    assert got["err_00000000a3"]["blame_commit"] is None


GOOD = {"id": "err_00000000b1", "ts": "2026-12-01T12:00:00Z", "type": "ZeroDivisionError",
        "message": "division by zero", "sha": None, "dirty": False,
        "frames": [{"file": "calc.py", "line": 2, "function": "share"}]}


def frame(**change):
    return {**GOOD, "frames": [{**GOOD["frames"][0], **change}]}


@pytest.mark.parametrize("bad", [
    {**GOOD, "id": 7}, {**GOOD, "ts": 5}, {**GOOD, "sha": 123}, {**GOOD, "type": 1},
    {**GOOD, "message": ["a"]}, {**GOOD, "dirty": "yes"}, {**GOOD, "dirty": None},
    frame(file=3), frame(line=10**20), frame(line="2"), frame(line=True), frame(function=4),
    {**GOOD, "frames": {"file": "calc.py"}}, {**GOOD, "frames": "calc.py"}, {**GOOD, "frames": ["calc.py"]},
    {**GOOD, "ts": "0001-01-01T00:00:00+05:00"},
    {**GOOD, "launch": 5}, {**GOOD, "pid": 2**31}, {**GOOD, "pid": True}, {**GOOD, "seq": True},
    {**GOOD, "seq": "1"},
], ids=lambda b: json.dumps(b)[:60])
def test_a_badly_typed_log_line_is_skipped_not_fatal(env, capsys, bad):
    repo, proj, con = env
    write_log(proj, [json.dumps(bad), json.dumps(GOOD)])
    errors.load(con, proj)
    assert "skipped 1 malformed" in capsys.readouterr().err
    assert con.execute("SELECT error_id, message FROM errors").fetchall() == [(GOOD["id"], GOOD["message"])]


def test_a_lone_surrogate_is_kept_as_its_escape(env):
    repo, proj, con = env
    # json.dumps writes a lone surrogate as \udcff, as the hook does for str() of undecodable bytes.
    write_log(proj, [json.dumps({**GOOD, "message": "unknown currency \udcff",
                                 "frames": [{"file": "caf\udce9.py", "line": 1, "function": "f\udcff"}]})])
    errors.load(con, proj)
    assert con.execute("SELECT message, file, function FROM errors").fetchall() == [
        ("unknown currency \\udcff", "caf\\udce9.py", "f\\udcff")]


def test_dirty_error_on_a_line_that_is_not_code_at_that_sha_blames_nothing(env):
    repo, proj, con = env
    sha = commit(repo, "calc", BASE, {"calc.py": "def share(a, b):\n\n    # note\n    return a / b\n"})
    write_log(proj, [error_line(f"err_00000000c{i}", sha, line=n, dirty=dirty)
                     for i, (n, dirty) in enumerate([(1, True), (2, True), (3, True), (4, True), (5, True),
                                                     (2, False)], 1)])
    errors.load(con, proj)
    got = dict(con.execute("SELECT error_id, blame_commit FROM errors").fetchall())
    # Lines 2 and 3 are blank and a comment, and 5 is past the end: with uncommitted changes
    # the failing line was never committed. Clean, a blank line is still blamed as git says.
    assert got == {"err_00000000c1": sha, "err_00000000c2": None, "err_00000000c3": None,
                   "err_00000000c4": sha, "err_00000000c5": None, "err_00000000c6": sha}


# Python's default spacing, and the compact JSON an app in another language writes.
@pytest.mark.parametrize("sep", [None, (",", ":")])
def test_error_appended_to_a_cut_off_line_is_recovered(env, capsys, sep):
    repo, proj, con = env
    sha = commit(repo, "calc", BASE, {"calc.py": "def share(a, b):\n    return a / b\n"})
    # The app was killed in mid-write: the line stops short and has no newline. The hook then
    # appends the next error to it.
    spaced = lambda eid: json.dumps(json.loads(error_line(eid, sha)), separators=sep)
    cut = spaced("err_00000000d1")[:80]
    proj.log.mkdir(parents=True, exist_ok=True)
    proj.errors_log.write_text(cut + spaced("err_00000000d2") + "\n", encoding="utf-8")
    errors.load(con, proj)
    assert "skipped 1 malformed" in capsys.readouterr().err
    assert con.execute("SELECT error_id, blame_commit FROM errors").fetchall() == [("err_00000000d2", sha)]


def test_all_lines_of_a_file_are_blamed_by_one_git_process(env, monkeypatch):
    repo, proj, con = env
    first = commit(repo, "calc", BASE, {"calc.py": "".join(f"a{n} = {n}\n" for n in range(1, 41))})
    second = commit(repo, "more", BASE + timedelta(hours=1),
                    {"calc.py": "".join(f"a{n} = {n}\n" if n % 2 else f"b{n} = {n}\n" for n in range(1, 41))})
    write_log(proj, [error_line(f"err_{n:010x}", second, line=n) for n in range(1, 41)])
    calls = []
    real = errors.subprocess.run
    monkeypatch.setattr(errors.subprocess, "run", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    errors.load(con, proj)
    assert len(calls) == 1
    got = dict(con.execute("SELECT line, blame_commit FROM errors").fetchall())
    # The second commit rewrote the even lines.
    assert got == {n: (first if n % 2 else second) for n in range(1, 41)}


def test_a_line_past_the_end_does_not_cost_the_other_lines_their_blame(env):
    repo, proj, con = env
    sha = commit(repo, "calc", BASE, {"calc.py": "def share(a, b):\n    return a / b\n"})
    write_log(proj, [error_line("err_00000000e1", sha, line=1), error_line("err_00000000e2", sha, line=2),
                     error_line("err_00000000e3", sha, line=99)])
    errors.load(con, proj)
    assert dict(con.execute("SELECT error_id, blame_commit FROM errors").fetchall()) == {
        "err_00000000e1": sha, "err_00000000e2": sha, "err_00000000e3": None}


@pytest.mark.parametrize("eid", ["err_", "err_0123456789abcdef0", "err_00000000AB", "err_0000 0001", "e1"])
def test_an_error_id_not_err_and_1_to_16_lowercase_hex_is_a_bad_line(env, capsys, eid):
    repo, proj, con = env
    write_log(proj, [json.dumps({**GOOD, "id": eid}), json.dumps({**GOOD, "id": "err_0123456789abcdef"})])
    errors.load(con, proj)
    assert "skipped 1 malformed" in capsys.readouterr().err
    assert con.execute("SELECT error_id FROM errors").fetchall() == [("err_0123456789abcdef",)]
