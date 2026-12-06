"""Sessions that worked on the repo from outside it, never with a cwd inside it.

Above it: Claude Code run from <parent>, working on <parent>/app with relative paths,
`cd app && git commit` and `git -C app commit`, beside a second repo <parent>/other.
Beside it: run from <base>/thing, working on <base>/thing-app by absolute paths. Every
expected answer is written by hand from the records below."""
import json
import os
from datetime import datetime

import duckdb
import pytest

import fixture
from cc_records import Transcript, bash_result, edit_result, read_result
from echtpy import cli, project, schema, transcripts

P1 = "22222222-0000-4000-8000-000000000001"  # edits app/x.py, commits it with cd app; also commits into other
P2 = "22222222-0000-4000-8000-000000000002"  # names the app in a prompt, edits its own notes
P3 = "22222222-0000-4000-8000-000000000003"  # commits only into the sibling repo other
P4 = "22222222-0000-4000-8000-000000000004"  # edits by an absolute path, commits with git -C app
P5 = "22222222-0000-4000-8000-000000000005"  # only reads a file of the app

X_V1 = "def rate():\n    return 1\n"
X_LINE = "def rounded(total):  # half up, to the cent"
X_V2 = X_V1 + X_LINE + "\n    return round(total, 2)\n"


@pytest.fixture
def parent(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    root = tmp_path / "parent"
    app, other = root / "app", root / "other"
    for repo in (app, other):
        repo.mkdir(parents=True)
        fixture._git(repo, "init", "-q", "-b", "main")
    # Transcripts record the real path, as Claude Code does.
    top = os.path.realpath(root)
    cc = tmp_path / "claude" / "projects"
    folder = transcripts.folder_name(top)
    c, ids = {}, {}
    c["A1"] = fixture._commit(app, {"x.py": X_V1}, "start", datetime(2026, 12, 6, 13, 0, 0))
    c["O1"] = fixture._commit(other, {"y.py": "y = 1\n"}, "start other", datetime(2026, 12, 6, 13, 0, 0))

    p1 = Transcript(P1, cwd=top, start=datetime(2026, 12, 6, 14, 0, 0))
    ids["p1_prompt"] = p1.prompt("add a rounding helper to the app")
    ids["p1_edit"] = p1.tool("Edit", {"file_path": "app/x.py", "old_string": "    return 1\n",
                                      "new_string": "    return 1\n" + X_LINE + "\n    return round(total, 2)\n"},
                             "The file has been updated.", tool_use_result=edit_result("app/x.py"))
    c["A2"] = fixture._commit(app, {"x.py": X_V2}, "add rounding", datetime(2026, 12, 6, 14, 0, 30))
    ids["p1_commit"] = p1.bash_commit("cd app && git commit -am 'add rounding'", c["A2"][:7], "add rounding")
    p1.tool("Edit", {"file_path": "other/y.py", "old_string": "1", "new_string": "2"}, "ok")
    c["O2"] = fixture._commit(other, {"y.py": "y = 2\n"}, "bump y", datetime(2026, 12, 6, 14, 1, 0))
    p1.bash_commit("cd other && git commit -am 'bump y'", c["O2"][:7], "bump y")
    p1.write(cc, folder=folder)

    p2 = Transcript(P2, cwd=top, start=datetime(2026, 12, 6, 15, 0, 0))
    p2.prompt("is the app ok? write it down in my notes")
    p2.tool("Edit", {"file_path": "notes.md", "old_string": "a", "new_string": "b"}, "ok")
    p2.write(cc, folder=folder)

    p3 = Transcript(P3, cwd=top, start=datetime(2026, 12, 6, 16, 0, 0))
    p3.prompt("bump z in other, not in the app")
    p3.tool("Edit", {"file_path": f"{top}/other/z.py", "old_string": "a", "new_string": "b"}, "ok")
    c["O3"] = fixture._commit(other, {"z.py": "z = 1\n"}, "add z", datetime(2026, 12, 6, 16, 0, 30))
    p3.bash_commit("git -C other commit -am 'add z'", c["O3"][:7], "add z")
    p3.write(cc, folder=folder)

    p4 = Transcript(P4, cwd=top, start=datetime(2026, 12, 6, 17, 0, 0))
    ids["p4_prompt"] = p4.prompt("add a readme to the app")
    p4.tool("Write", {"file_path": f"{top}/app/README.md", "content": "# app\n"}, "File created.")
    c["A3"] = fixture._commit(app, {"README.md": "# app\n"}, "readme", datetime(2026, 12, 6, 17, 0, 30))
    ids["p4_commit"] = p4.bash_commit("git -C app commit -m readme", c["A3"][:7], "readme")
    p4.write(cc, folder=folder)

    p5 = Transcript(P5, cwd=top, start=datetime(2026, 12, 6, 18, 0, 0))
    p5.prompt("what does the app's x.py do?")
    p5.tool("Read", {"file_path": f"{top}/app/x.py"}, "x", tool_use_result=read_result(f"{top}/app/x.py"))
    p5.write(cc, folder=folder)

    args = ["--repo", str(app), "--store", str(tmp_path / "store"), "--log", str(tmp_path / "log"),
            "--transcripts", str(cc)]
    cli.main([*args, "ingest", "--json"])
    capsys.readouterr()
    return {"args": args, "app": app, "cc": cc, "top": top, "folder": folder, "commits": c, "ids": ids}


def why(p, capsys, *extra) -> dict:
    cli.main([*p["args"], "why", *extra, "--json"])
    return json.loads(capsys.readouterr().out)


def query(p, sql: str) -> list[tuple]:
    con = duckdb.connect()
    tables = os.path.join(p["args"][3], "tables")
    for f in os.listdir(tables):
        con.execute(f"CREATE VIEW {f.removesuffix('.parquet')} AS SELECT * FROM '{tables}/{f}'")
    return con.execute(sql).fetchall()


def test_a_session_started_above_the_repo_is_found_through_its_folder(parent):
    # Its file names the app only relative to where it ran: no line holds the repo's path,
    # so only the folder named after the parent directory finds it.
    session = parent["cc"] / parent["folder"] / f"{P1}.jsonl"
    assert f'{parent["top"]}/app'.encode() not in session.read_bytes()
    proj = project.resolve(repo=parent["app"], transcripts=parent["cc"])
    paths = transcripts.PathMap(proj.recorded_root, transcripts.RepoIndex(proj.repo))
    found = {f.stem: (origin, entered) for f, origin, entered in transcripts.candidates(proj, paths)}
    assert found == {s: (parent["top"], False) for s in (P1, P2, P3, P4, P5)}


def test_only_the_sessions_that_changed_the_repo_are_kept(parent):
    c, ids = parent["commits"], parent["ids"]
    assert query(parent, "SELECT session_id FROM sessions ORDER BY 1") == [(P1,), (P4,)]
    assert query(parent, "SELECT hash, session_id, rule, tool_call_id FROM commit_sessions ORDER BY 1") == sorted([
        (c["A2"], P1, "hash_in_output", ids["p1_commit"]), (c["A3"], P4, "hash_in_output", ids["p4_commit"])])
    # The whole session is kept: its edit in the other repo too, with no path in this one.
    assert query(parent, f"SELECT file_path, rel_path FROM file_touches WHERE session_id = '{P1}' "
                         f"ORDER BY started_at") == [("app/x.py", "x.py"), ("other/y.py", None)]
    # Its calls ran in the parent folder, never inside the repo.
    assert query(parent, f"SELECT DISTINCT in_repo FROM tool_calls WHERE session_id = '{P1}'") == [(False,)]
    # The commit into the other repo printed a hash this repo does not have: it ties nothing here.
    assert query(parent, f"SELECT count(*) FROM commits WHERE starts_with(hash, '{c['O2'][:7]}')") == [(0,)]


@pytest.mark.parametrize("engine", [[], ["--sql"]])
def test_why_walks_from_the_line_to_the_parent_folder_session(parent, capsys, engine):
    c, ids = parent["commits"], parent["ids"]
    a = why(parent, capsys, "x.py:3", *engine)
    assert a["line"]["text"] == X_LINE and a["line"]["commit"] == c["A2"]
    assert a["session"]["id"] == P1 and a["made"]["rule"] == "hash_in_output"
    assert [(p["run_id"], p["text"], p["made_commit"]) for p in a["prompts"]] == [
        (ids["p1_prompt"], "add a rounding helper to the app", True)]
    assert a["exact_edit"]["found"] and a["exact_edit"]["tool_call_id"] == ids["p1_edit"]
    b = why(parent, capsys, "README.md:1", *engine)
    assert b["session"]["id"] == P4 and b["made_by"]["run_id"] == ids["p4_prompt"]


def test_a_commit_command_may_name_its_repo():
    for command in ["git commit -m x", "cd app && git commit -am x", "git -C app commit -m x",
                    "git -C 'my app' commit -m x", "git -c commit.gpgsign=false commit -m x",
                    "git --no-pager -C app commit", 'git -c user.name="Jane Doe" commit -m "fix"',
                    "git -c 'core.editor=vim -n' -C app commit", "git -Capp commit -m fix",
                    "git  -C app commit -m fix", "git\tcommit", "(cd app && git commit)", "git commit;"]:
        assert transcripts.GIT_COMMIT.search(command), command
    for command in ["git log", "git -C app log --grep commit", "git status", "git commit-tree abc",
                    "git commit-graph write", "git -C app commit-tree abc", "git commits"]:
        assert not transcripts.GIT_COMMIT.search(command), command


def test_the_directory_a_commit_command_ran_in():
    paths = transcripts.PathMap("/b/app", None)
    wt, tools = "/b/app-wt", "/b/app-tools"
    for command, cwd, where in [
            ("git commit -m x", wt, wt),
            ("cd sub && git commit -m x", wt, f"{wt}/sub"),
            ("git -C sub commit -m x", wt, f"{wt}/sub"),
            ("git -Csub commit", wt, f"{wt}/sub"),
            ("(cd sub; git commit -m 'a b')", wt, f"{wt}/sub"),
            ("git -C /b/app commit -m x", tools, "/b/app"),
            ("cd /b/app && git commit -m x", tools, "/b/app"),
            ('git -c user.name="J D" -C ../app commit', tools, "/b/app"),
            ("cd $APP && git commit", tools, None),
            ("cd && git commit", tools, None),
            ("cd ~/app && git commit", tools, None),
            ("cd - && git commit", tools, None),
            ("popd && git commit", tools, None),
            ('cd "$(git rev-parse --show-toplevel)" && git commit', tools, None),
            ("git --git-dir=/b/app/.git commit", tools, None),
            ("GIT_DIR=/b/app/.git git commit", tools, None),
            ('sh -c "cd /b/app && git commit"', tools, None)]:
        assert paths.commit_dir(command, cwd) == where, command


B1 = "33333333-0000-4000-8000-000000000001"  # beside: edits and commits thing-app by its absolute path
B2 = "33333333-0000-4000-8000-000000000002"  # elsewhere: names thing-app in a prompt and reads a file of it
B3 = "33333333-0000-4000-8000-000000000003"  # beside: names thing-app, commits only into its own repo
B4 = "33333333-0000-4000-8000-000000000004"  # elsewhere: names and edits only longer-named neighbours
LIB_LINE = "def per_item(total, count):  # never divide by zero"


@pytest.fixture
def beside(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    base = tmp_path / "base"
    app, own = base / "thing-app", base / "thing"
    for repo in (app, own):
        repo.mkdir(parents=True)
        fixture._git(repo, "init", "-q", "-b", "main")
    top = os.path.realpath(base)
    abs_app, here = f"{top}/thing-app", f"{top}/thing"
    cc = tmp_path / "claude" / "projects"
    c, ids = {}, {}
    c["A1"] = fixture._commit(app, {"lib.py": "X = 1\n"}, "start", datetime(2026, 12, 6, 13, 0, 0))
    c["T1"] = fixture._commit(own, {"a.py": "a = 1\n"}, "start thing", datetime(2026, 12, 6, 13, 0, 0))

    b1 = Transcript(B1, cwd=here, start=datetime(2026, 12, 6, 14, 0, 0))
    ids["b1_prompt"] = b1.prompt("add a safe per-item helper to the app")
    b1.tool("Bash", {"command": f"cd {abs_app} && ls"}, "lib.py", tool_use_result=bash_result("lib.py"))
    ids["b1_edit"] = b1.tool("Edit", {"file_path": f"{abs_app}/lib.py", "old_string": "X = 1\n",
                                      "new_string": "X = 1\n" + LIB_LINE + "\n    return total / max(count, 1)\n"},
                             "The file has been updated.", tool_use_result=edit_result(f"{abs_app}/lib.py"))
    c["A2"] = fixture._commit(app, {"lib.py": "X = 1\n" + LIB_LINE + "\n    return total / max(count, 1)\n"},
                              "per item", datetime(2026, 12, 6, 14, 0, 30))
    ids["b1_commit"] = b1.bash_commit(f"cd {abs_app} && git commit -am 'per item'", c["A2"][:7], "per item")
    b1.write(cc)

    b2 = Transcript(B2, cwd=os.path.realpath(tmp_path) + "/elsewhere", start=datetime(2026, 12, 6, 15, 0, 0))
    b2.prompt(f"what is in {abs_app}/lib.py?")
    b2.tool("Read", {"file_path": f"{abs_app}/lib.py"}, "x", tool_use_result=read_result(f"{abs_app}/lib.py"))
    b2.write(cc)

    b3 = Transcript(B3, cwd=here, start=datetime(2026, 12, 6, 16, 0, 0))
    b3.prompt(f"bump a in this folder, not in {abs_app}")
    b3.tool("Edit", {"file_path": f"{here}/a.py", "old_string": "1", "new_string": "2"}, "ok")
    c["T2"] = fixture._commit(own, {"a.py": "a = 2\n"}, "bump a", datetime(2026, 12, 6, 16, 0, 30))
    b3.bash_commit("git commit -am 'bump a'", c["T2"][:7], "bump a")
    b3.write(cc)

    b4 = Transcript(B4, cwd=os.path.realpath(tmp_path) + "/elsewhere", start=datetime(2026, 12, 6, 17, 0, 0))
    b4.prompt(f"compare {top}/thing-application with {top}/thing-app-tools")
    b4.tool("Edit", {"file_path": f"{top}/thing-app-tools/x.py", "old_string": "a", "new_string": "b"}, "ok",
            tool_use_result=edit_result(f"{top}/thing-app-tools/x.py"))
    b4.tool("Bash", {"command": f"cd {top}/thing-application && git commit -am x"}, "[main 1234567] x")
    b4.write(cc)

    args = ["--repo", str(app), "--store", str(tmp_path / "store"), "--log", str(tmp_path / "log"),
            "--transcripts", str(cc)]
    cli.main([*args, "ingest", "--json"])
    capsys.readouterr()
    return {"args": args, "app": app, "cc": cc, "commits": c, "ids": ids}


def test_sessions_beside_or_elsewhere_that_name_the_repo_are_candidates(beside):
    proj = project.resolve(repo=beside["app"], transcripts=beside["cc"])
    paths = transcripts.PathMap(proj.recorded_root, transcripts.RepoIndex(proj.repo))
    found = {f.stem: entered for f, _, entered in transcripts.candidates(proj, paths)}
    # B4 names only thing-app-tools and thing-application: not even a candidate.
    assert found == {B1: False, B2: False, B3: False}


def test_only_the_session_beside_that_changed_the_repo_is_kept(beside):
    c, ids = beside["commits"], beside["ids"]
    assert query(beside, "SELECT session_id FROM sessions") == [(B1,)]
    assert query(beside, "SELECT hash, session_id, rule, tool_call_id FROM commit_sessions") == [
        (c["A2"], B1, "hash_in_output", ids["b1_commit"])]
    assert query(beside, "SELECT DISTINCT in_repo FROM tool_calls") == [(False,)]


@pytest.mark.parametrize("engine", [[], ["--sql"]])
def test_why_walks_from_the_line_to_the_session_beside(beside, capsys, engine):
    c, ids = beside["commits"], beside["ids"]
    a = why(beside, capsys, "lib.py:2", *engine)
    assert a["line"]["text"] == LIB_LINE and a["line"]["commit"] == c["A2"]
    assert a["session"]["id"] == B1 and a["made"]["rule"] == "hash_in_output"
    assert [(p["run_id"], p["text"], p["made_commit"]) for p in a["prompts"]] == [
        (ids["b1_prompt"], "add a safe per-item helper to the app", True)]
    assert a["exact_edit"]["found"] and a["exact_edit"]["tool_call_id"] == ids["b1_edit"]


def test_the_repo_path_counts_only_as_a_whole_path(tmp_path):
    full = b"/home/dev/base/thing-app"
    f = tmp_path / "s.jsonl"
    # As JSON writes it: a path, a quoted end, a space, an escaped newline, quote or tab, the file's end.
    for after in [b"/src/x.py", b'"}', b" && git commit", b"\\n", b'\\"', b"\\t", b"'", b""]:
        f.write_bytes(b'{"command": "cd ' + full + after)
        assert transcripts._names_path(f, full), after
    for after in [b"-tools/x.py", b"lication", b"Intake", b"-rs", b"_old", b".bak", b"2", "\u00e9".encode()]:
        f.write_bytes(b'{"command": "cd ' + full + after + b'"}')
        assert not transcripts._names_path(f, full), after
    # A whole path found across the 1 MiB chunk boundary, and one cut there that goes on in the next.
    edge = (1 << 20) - len(full)
    f.write_bytes(b"x" * edge + full + b"/a")
    assert transcripts._names_path(f, full)
    f.write_bytes(b"x" * edge + full + b"-tools")
    assert not transcripts._names_path(f, full)


N1 = "44444444-0000-4000-8000-000000000001"  # in thing-app-tools: commits into thing-app with git -C
N2 = "44444444-0000-4000-8000-000000000002"  # in thing-app-tools: commits into thing-app after cd
N3 = "44444444-0000-4000-8000-000000000003"  # in thing-app-wt: a plain git commit prints a commit of thing-app


@pytest.fixture
def neighbour(tmp_path, monkeypatch, capsys):
    """thing-app-tools beside the repo thing-app: a separate project whose sessions commit into the repo."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    base = tmp_path / "base"
    app = base / "thing-app"
    app.mkdir(parents=True)
    fixture._git(app, "init", "-q", "-b", "main")
    (base / "thing-app-tools").mkdir()
    top = os.path.realpath(base)
    abs_app, tools, wt = f"{top}/thing-app", f"{top}/thing-app-tools", f"{top}/thing-app-wt"
    cc = tmp_path / "claude" / "projects"
    c, ids = {}, {}
    c["A1"] = fixture._commit(app, {"README.md": "# app\n", "lib.py": "X = 1\n"}, "start",
                              datetime(2026, 12, 6, 13, 0, 0))
    for n, (sid, command) in enumerate([(N1, f"git -C {abs_app} commit -am 'x {{}}'"),
                                        (N2, f"cd {abs_app} && git commit -am 'x {{}}'")], start=1):
        t = Transcript(sid, cwd=tools, start=datetime(2026, 12, 6, 13 + n, 0, 0))
        t.prompt("bump X in the app, and note it in this folder's readme")
        ids[f"n{n}_readme"] = t.tool("Edit", {"file_path": f"{tools}/README.md", "old_string": "a",
                                              "new_string": "b"}, "ok",
                                     tool_use_result=edit_result(f"{tools}/README.md"))
        t.tool("Edit", {"file_path": f"{abs_app}/lib.py", "old_string": "X = 1", "new_string": f"X = {n + 1}"}, "ok",
               tool_use_result=edit_result(f"{abs_app}/lib.py"))
        c[f"A{n + 1}"] = fixture._commit(app, {"lib.py": f"X = {n + 1}\n"}, f"x {n}",
                                         datetime(2026, 12, 6, 13 + n, 0, 30))
        ids[f"n{n}_commit"] = t.bash_commit(command.format(n), c[f"A{n + 1}"][:7], f"x {n}")
        # A long plain shell call there: were the folder a checkout, it would be in the repo.
        ids[f"n{n}_shell"] = t.tool("Bash", {"command": "make test"}, "ok", tool_use_result=bash_result("ok"))
        t.write(cc)

    n3 = Transcript(N3, cwd=wt, start=datetime(2026, 12, 6, 16, 0, 0))
    n3.prompt("bump X in this checkout")
    ids["n3_edit"] = n3.tool("Edit", {"file_path": f"{wt}/lib.py", "old_string": "X = 3", "new_string": "X = 4"},
                             "ok", tool_use_result=edit_result(f"{wt}/lib.py"))
    c["A4"] = fixture._commit(app, {"lib.py": "X = 4\n"}, "x 3", datetime(2026, 12, 6, 16, 0, 30))
    ids["n3_commit"] = n3.bash_commit("git commit -am 'x 3'", c["A4"][:7], "x 3")
    n3.write(cc)

    args = ["--repo", str(app), "--store", str(tmp_path / "store"), "--log", str(tmp_path / "log"),
            "--transcripts", str(cc)]
    cli.main([*args, "ingest", "--json"])
    capsys.readouterr()
    return {"args": args, "commits": c, "ids": ids}


def test_a_commit_into_the_repo_from_a_neighbour_does_not_prove_the_neighbour(neighbour):
    c, ids = neighbour["commits"], neighbour["ids"]
    # Each session is kept because its own commit changed the repo, and the commit is tied to it.
    assert query(neighbour, "SELECT session_id FROM sessions ORDER BY 1") == [(N1,), (N2,), (N3,)]
    assert query(neighbour, "SELECT hash, session_id, rule, tool_call_id FROM commit_sessions ORDER BY 1") == sorted([
        (c["A2"], N1, "hash_in_output", ids["n1_commit"]), (c["A3"], N2, "hash_in_output", ids["n2_commit"]),
        (c["A4"], N3, "hash_in_output", ids["n3_commit"])])
    for n in (1, 2):
        # The neighbour's own readme is not the repo's README.md, and its shell calls ran outside the repo.
        assert query(neighbour, f"SELECT rel_path FROM file_touches WHERE tool_call_id = '{ids[f'n{n}_readme']}'") \
            == [(None,)]
        assert query(neighbour, f"SELECT in_repo FROM tool_calls WHERE id = '{ids[f'n{n}_shell']}'") == [(False,)]
        assert query(neighbour, f"SELECT in_repo FROM tool_calls WHERE id = '{ids[f'n{n}_commit']}'") == [(False,)]


def test_a_plain_commit_in_a_sibling_still_proves_it_a_checkout(neighbour):
    ids = neighbour["ids"]
    assert query(neighbour, f"SELECT DISTINCT in_repo FROM tool_calls WHERE session_id = '{N3}'") == [(True,)]
    assert query(neighbour, f"SELECT rel_path FROM file_touches WHERE tool_call_id = '{ids['n3_edit']}'") \
        == [("lib.py",)]


R1 = "55555555-0000-4000-8000-000000000001"  # in thing-app-tools, not a checkout: only reads a file of thing-app
R2 = "55555555-0000-4000-8000-000000000002"  # in thing-app-tools: edits a file of thing-app by its absolute path
R3 = "55555555-0000-4000-8000-000000000003"  # in thing-app-wt, a worktree git lists: only reads a file there
R4 = "55555555-0000-4000-8000-000000000004"  # starts in thing-app-tools, moves into thing-app, only reads


@pytest.fixture
def readers(tmp_path, monkeypatch, capsys):
    """thing-app-tools beside the repo thing-app is a separate project; thing-app-wt is a worktree of it."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    base = tmp_path / "base"
    app = base / "thing-app"
    app.mkdir(parents=True)
    fixture._git(app, "init", "-q", "-b", "main")
    (base / "thing-app-tools").mkdir()
    top = os.path.realpath(base)
    abs_app, tools, wt = f"{top}/thing-app", f"{top}/thing-app-tools", f"{top}/thing-app-wt"
    fixture._commit(app, {"README.md": "# app\n", "lib.py": "X = 1\n"}, "start", datetime(2026, 12, 6, 13, 0, 0))
    fixture._git(app, "worktree", "add", "-q", wt)
    cc = tmp_path / "claude" / "projects"

    r1 = Transcript(R1, cwd=tools, start=datetime(2026, 12, 6, 14, 0, 0))
    r1.prompt("what does the app's readme say?")
    r1.tool("Read", {"file_path": f"{abs_app}/README.md"}, "# app",
            tool_use_result=read_result(f"{abs_app}/README.md"))
    r1.write(cc)

    r2 = Transcript(R2, cwd=tools, start=datetime(2026, 12, 6, 15, 0, 0))
    r2.prompt("bump X in the app")
    r2.tool("Edit", {"file_path": f"{abs_app}/lib.py", "old_string": "X = 1", "new_string": "X = 2"}, "ok",
            tool_use_result=edit_result(f"{abs_app}/lib.py"))
    r2.write(cc)

    r3 = Transcript(R3, cwd=wt, start=datetime(2026, 12, 6, 16, 0, 0))
    r3.prompt("what does lib.py hold?")
    r3.tool("Read", {"file_path": f"{wt}/lib.py"}, "X = 1", tool_use_result=read_result(f"{wt}/lib.py"))
    r3.write(cc)

    r4 = Transcript(R4, cwd=tools, start=datetime(2026, 12, 6, 17, 0, 0))
    r4.prompt("go into the app and read its readme")
    r4.cwd = abs_app
    r4.tool("Read", {"file_path": f"{abs_app}/README.md"}, "# app",
            tool_use_result=read_result(f"{abs_app}/README.md"))
    r4.write(cc, folder=transcripts.folder_name(tools))

    args = ["--repo", str(app), "--store", str(tmp_path / "store"), "--log", str(tmp_path / "log"),
            "--transcripts", str(cc)]
    cli.main([*args, "ingest", "--json"])
    capsys.readouterr()
    return {"args": args, "app": app, "cc": cc}


def test_a_cwd_beside_the_repo_enters_it_only_in_a_checkout(readers):
    proj = project.resolve(repo=readers["app"], transcripts=readers["cc"])
    paths = transcripts.PathMap(proj.recorded_root, transcripts.RepoIndex(proj.repo))
    found = {f.stem: entered for f, _, entered in transcripts.candidates(proj, paths)}
    # Every one is still a candidate; only the worktree and the repo itself are entered.
    assert found == {R1: False, R2: False, R3: True, R4: True}


def test_a_read_from_a_sibling_that_is_not_a_checkout_does_not_keep_the_session(readers):
    # R1 only read the repo from a separate project beside it; R2 changed it, R3 worked in a
    # worktree and R4 moved into the repo itself.
    assert query(readers, "SELECT session_id FROM sessions ORDER BY 1") == [(R2,), (R3,), (R4,)]
    assert query(readers, f"SELECT rel_path, kind FROM file_touches WHERE session_id = '{R2}'") == [("lib.py", "edit")]
    assert query(readers, f"SELECT rel_path, kind FROM file_touches WHERE session_id = '{R3}'") == [("lib.py", "read")]


N1 = "77777777-0000-4000-8000-000000000001"  # in the worktree app-worktrees/feature: prompt only
N2 = "77777777-0000-4000-8000-000000000002"  # in app-worktrees/other, a plain folder: edits its own lib.py
N3 = "77777777-0000-4000-8000-000000000003"  # in feature: edits sub/lib.py, a file the repo does not have
N4 = "77777777-0000-4000-8000-000000000004"  # in app-worktrees itself, the folder around the worktree: prompt only
N5 = "77777777-0000-4000-8000-000000000005"  # in the worktree elsewhere, not named like the repo: edits lib.py


@pytest.fixture
def nested(tmp_path, monkeypatch, capsys):
    """Worktrees of base/app at base/app-worktrees/feature and base/elsewhere, beside a plain
    folder base/app-worktrees/other that is no checkout."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    base = tmp_path / "base"
    app = base / "app"
    app.mkdir(parents=True)
    fixture._git(app, "init", "-q", "-b", "main")
    top = os.path.realpath(base)
    holder, feature, other, elsewhere = (f"{top}/app-worktrees", f"{top}/app-worktrees/feature",
                                         f"{top}/app-worktrees/other", f"{top}/elsewhere")
    fixture._commit(app, {"lib.py": "X = 1\n", "sub/mod.py": "Y = 1\n"}, "start", datetime(2026, 12, 6, 13, 0, 0))
    fixture._git(app, "worktree", "add", "-q", "-b", "feature", feature)
    fixture._git(app, "worktree", "add", "-q", "-b", "elsewhere", elsewhere)
    os.makedirs(other)
    cc = tmp_path / "claude" / "projects"

    n1 = Transcript(N1, cwd=feature, start=datetime(2026, 12, 6, 14, 0, 0))
    n1.prompt("look around the feature branch")
    n1.write(cc)

    n2 = Transcript(N2, cwd=other, start=datetime(2026, 12, 6, 15, 0, 0))
    n2.prompt("bump X in this unrelated project")
    n2.tool("Edit", {"file_path": f"{other}/lib.py", "old_string": "X = 1", "new_string": "X = 2"}, "ok",
            tool_use_result=edit_result(f"{other}/lib.py"))
    n2.write(cc)

    n3 = Transcript(N3, cwd=feature, start=datetime(2026, 12, 6, 16, 0, 0))
    n3.prompt("add sub/lib.py on the feature branch")
    n3.tool("Edit", {"file_path": f"{feature}/sub/lib.py", "old_string": "a", "new_string": "b"}, "ok",
            tool_use_result=edit_result(f"{feature}/sub/lib.py"))
    n3.write(cc)

    n4 = Transcript(N4, cwd=holder, start=datetime(2026, 12, 6, 17, 0, 0))
    n4.prompt("which branches are checked out here?")
    n4.write(cc)

    n5 = Transcript(N5, cwd=elsewhere, start=datetime(2026, 12, 6, 18, 0, 0))
    n5.prompt("bump X in this worktree")
    n5.tool("Edit", {"file_path": f"{elsewhere}/lib.py", "old_string": "X = 1", "new_string": "X = 2"}, "ok",
            tool_use_result=edit_result(f"{elsewhere}/lib.py"))
    n5.write(cc)

    args = ["--repo", str(app), "--store", str(tmp_path / "store"), "--log", str(tmp_path / "log"),
            "--transcripts", str(cc)]
    cli.main([*args, "ingest", "--json"])
    capsys.readouterr()
    return {"args": args, "app": app, "cc": cc, "other": other}


def test_a_worktree_counts_by_its_own_path_not_the_folder_around_it(nested):
    proj = project.resolve(repo=nested["app"], transcripts=nested["cc"])
    paths = transcripts.PathMap(proj.recorded_root, transcripts.RepoIndex(proj.repo))
    found = {f.stem: entered for f, _, entered in transcripts.candidates(proj, paths)}
    # The folder around a worktree, and a plain folder in it, are not the repo; a worktree is,
    # wherever git keeps it.
    assert found == {N1: True, N2: False, N3: True, N4: False, N5: True}
    assert query(nested, "SELECT session_id FROM sessions ORDER BY 1") == [(N1,), (N3,), (N5,)]
    # A worktree maps like the repo root: a file it adds keeps its whole path.
    assert query(nested, f"SELECT rel_path, kind FROM file_touches WHERE session_id = '{N3}'") == [("sub/lib.py", "edit")]
    assert query(nested, f"SELECT rel_path, kind FROM file_touches WHERE session_id = '{N5}'") == [("lib.py", "edit")]
    assert query(nested, f"SELECT count(*) FROM file_touches WHERE starts_with(file_path, '{nested['other']}/')") == [(0,)]


F1 = "66666666-0000-4000-8000-000000000001"  # above the repo: its only touch of it is a denied edit
F2 = "66666666-0000-4000-8000-000000000002"  # inside the repo: one failed edit


@pytest.fixture
def failed(tmp_path, monkeypatch, capsys):
    """A failed edit-tool call: no evidence that a session outside worked on the repo, and no edit."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    root = tmp_path / "parent"
    app = root / "app"
    app.mkdir(parents=True)
    fixture._git(app, "init", "-q", "-b", "main")
    top = os.path.realpath(root)
    cc = tmp_path / "claude" / "projects"
    fixture._commit(app, {"x.py": X_V1}, "start", datetime(2026, 12, 6, 13, 0, 0))

    f1 = Transcript(F1, cwd=top, start=datetime(2026, 12, 6, 14, 0, 0))
    f1.prompt("private client work, unrelated")
    f1.tool("Edit", {"file_path": "app/x.py", "old_string": "    return 1\n", "new_string": "    return 2\n"},
            "Permission denied", is_error=True)
    f1.tool("Edit", {"file_path": "other/secret.py", "old_string": "a", "new_string": "b"}, "ok",
            tool_use_result=edit_result("other/secret.py"))
    f1.write(cc, folder=transcripts.folder_name(top))

    f2 = Transcript(F2, cwd=os.path.realpath(app), start=datetime(2026, 12, 6, 15, 0, 0))
    f2.prompt("add a line to x.py")
    f2.tool("Edit", {"file_path": f"{os.path.realpath(app)}/x.py", "old_string": "nope", "new_string": X_LINE},
            "String to replace not found in file.", is_error=True)
    f2.write(cc)

    # Written after the commits, so the line is uncommitted and why lists the runs that edited x.py.
    (app / "x.py").write_text(X_V1 + X_LINE + "\n")
    args = ["--repo", str(app), "--store", str(tmp_path / "store"), "--log", str(tmp_path / "log"),
            "--transcripts", str(cc)]
    cli.main([*args, "ingest", "--json"])
    ingested = json.loads(capsys.readouterr().out)
    return {"args": args, "ingested": ingested}


@pytest.mark.parametrize("engine", [[], ["--sql"]])
def test_a_failed_edit_is_no_evidence_and_no_edit(failed, capsys, engine):
    assert query(failed, "SELECT session_id FROM sessions") == [(F2,)]
    assert query(failed, f"SELECT count(*) FROM tool_calls WHERE session_id = '{F1}'") == [(0,)]
    assert query(failed, f"SELECT count(*) FROM file_touches WHERE session_id = '{F1}'") == [(0,)]
    assert "EDITED" not in failed["ingested"]["relationships"]
    cli.main([*failed["args"], "why", "x.py:3", *engine, "--json"])
    out = capsys.readouterr().out
    a = json.loads(out)
    assert a["line"]["commit"] is None and a["edits"] == []
    assert "private client work" not in out


def test_a_failed_edit_is_no_edit_in_file_choices(failed):
    # echtpy ask reads this view, so it must agree with the links: the call is there, the edit is not.
    assert query(failed, f"SELECT rel_path, read, edited, written, touches FROM ({schema.FILE_CHOICES_SQL})") == [
        ("x.py", False, False, False, 1)]
