"""echtpy why for lines, commits and text, through the command line, against the invented project."""
import json
import re
import shlex
import shutil
import subprocess
from datetime import UTC, datetime

import duckdb
import pytest

import fixture
from echtpy import cli, links, project, store, why


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    # No real Claude Code history may be read: every path is given, and the default points nowhere.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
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


def answer(fx, capsys, target: str) -> dict:
    status, out, _ = run(fx, capsys, target, "--json")
    assert status == 0
    return json.loads(out)


def user_error(fx, capsys, *args) -> str:
    status, out, err = run(fx, capsys, *args)
    assert status == 2
    assert out == ""
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: ")
    return err


def check_commit(fx, a: dict, name: str) -> None:
    assert a["commit"]["hash"] == fx.commits[name]
    want = fixture.EXPECTED_WHY_COMMITS[name]
    if want is None:
        assert a["session"] is None and a["made"] is None and a["made_by"] is None and a["prompts"] == []
        return
    session, rule, made_by, up_to, total, continues = want
    assert a["session"]["id"] == session
    assert a["session"]["prompts"] == total
    assert a["made"]["rule"] == rule
    assert a["made_by"]["index"] == made_by
    assert len(a["prompts"]) == up_to
    assert [p["index"] for p in a["prompts"] if p["made_commit"]] == [made_by]
    assert [c["session"] for c in a["continues"]] == continues


def test_lines(fx, capsys):
    for target, (name, text, exact) in fixture.EXPECTED_WHY_LINES.items():
        a = answer(fx, capsys, target)
        assert a["kind"] == "line"
        assert a["line"] == {"path": target.split(":")[0], "number": int(target.split(":")[1]),
                             "text": text, "commit": fx.commits[name]}, target
        check_commit(fx, a, name)
        e = a["exact_edit"]
        if exact is None:
            assert e is None
        elif exact in fx.tool_calls:
            assert e["found"] and e["tool_call_id"] == fx.tool_calls[exact] and e["index"] == 1, target
        else:
            assert not e["found"] and e["reason"] == exact, target


def test_commits(fx, capsys):
    for name, h in fx.commits.items():
        a = answer(fx, capsys, h)
        assert a["kind"] == "commit"
        check_commit(fx, a, name)
        assert a["exact_edit"] is None
        _, out, _ = run(fx, capsys, h)
        no_session = "no session in the history made this commit" in out
        assert no_session == (fixture.EXPECTED_WHY_COMMITS[name] is None)
        assert out.splitlines()[-1].startswith(f"ids: commit={h}")


def test_first_four_lines_have_the_planned_shape(fx, capsys):
    _, out, _ = run(fx, capsys, "store.py:2")
    lines = out.splitlines()
    short = fx.commits["C2"][:7]
    assert lines[0] == "Line 2 of store.py"
    assert lines[1] == f'  <- Commit {short}  "add store"  2026-12-06 14:00 UTC'
    assert lines[2] == f"  <- Session {fixture.S1[:8]}  2026-12-06, 2 prompts  (rule: hash_in_output)"
    assert lines[3] == '  <- Prompt 1 of 2  "add a store module with a total function"'
    assert lines[4] == f"     exact edit: found (Write, tool call {fx.tool_calls['s1_write']}, prompt 1)"
    assert "Prompts in this session up to the commit:" in lines
    assert "  *  1. add a store module with a total function" in lines
    assert lines[-1] == (f"ids: commit={fx.commits['C2']} session={fixture.S1} "
                         f"run={fx.runs['s1_prompt']}")
    for line in lines[:4]:
        assert re.fullmatch(r'(Line \d+ of \S+|  <- Commit [0-9a-f]{7}  ".*"  \d{4}-\d\d-\d\d \d\d:\d\d UTC|'
                            r'  <- Session \S{8}  \d{4}-\d\d-\d\d, \d+ prompts?  \(rule: \w+\)|'
                            r'  <- Prompt \d+ of \d+  ".*")', line), line


def test_uncommitted_line(fx, capsys):
    with (fx.repo / "store.py").open("a") as f:
        f.write("# not committed\n")
    a = answer(fx, capsys, "store.py:7")
    assert a["line"]["commit"] is None and a["commit"] is None
    assert [(e["session"], e["run_id"]) for e in a["edits"]] == [
        (s, fx.runs[r]) for s, r in fixture.EXPECTED_WHY_UNCOMMITTED_STORE]
    _, out, _ = run(fx, capsys, "store.py:7")
    assert out.splitlines()[:2] == ["Line 7 of store.py", "  <- not committed yet"]


def test_path_relative_to_a_subdirectory(fx, capsys, monkeypatch):
    monkeypatch.chdir(fx.repo / "web")
    a = answer(fx, capsys, "index.html:2")
    assert a["line"]["path"] == "web/index.html"
    check_commit(fx, a, "C3")


def test_commit_prefix(fx, capsys):
    h = fx.commits["C4"]
    prefix = next(h[:n] for n in range(4, 41) if sum(c.startswith(h[:n]) for c in fx.commits.values()) == 1)
    a = answer(fx, capsys, prefix)
    assert a["kind"] == "commit"
    check_commit(fx, a, "C4")
    assert answer(fx, capsys, h[:7].upper())["commit"]["hash"] == h


def test_unknown_and_ambiguous_prefix(fx, capsys):
    proj = project.resolve(repo=fx.repo, store=fx.store, log=fx.log, transcripts=fx.transcripts,
                           recorded_root=fx.recorded_root)
    unknown = next(p for p in ("deadbeef", "cafef00d", "facade00")
                   if not any(c.startswith(p) for c in fx.commits.values()))
    assert why.resolve(proj, unknown) == {"kind": "text", "target": unknown}
    assert why.resolve(proj, "abc")["kind"] == "text"  # shorter than four characters

    # Add a second commit row sharing C1's first four characters.
    h = fx.commits["C1"]
    twin = h[:4] + ("0" if h[4] != "0" else "1") * 36
    parquet = fx.store / "tables" / "commits.parquet"
    tmp = parquet.with_name("commits.tmp.parquet")
    src = store.literal(str(parquet))
    duckdb.execute(f"COPY (SELECT * FROM read_parquet({src}) UNION ALL "
                   f"SELECT * REPLACE ('{twin}' AS hash) FROM read_parquet({src}) WHERE hash = '{h}') "
                   f"TO {store.literal(str(tmp))} (FORMAT parquet)")
    tmp.replace(parquet)
    assert "ambiguous" in user_error(fx, capsys, h[:4])
    assert why.resolve(proj, h[:5]) == {"kind": "commit", "target": h[:5], "hash": h}


def test_user_errors(fx, capsys, tmp_path):
    (fx.repo / "notes.txt").write_text("not tracked\n")
    assert "not a file tracked by git" in user_error(fx, capsys, "notes.txt:1")
    assert "out of range" in user_error(fx, capsys, "store.py:99")
    assert "out of range" in user_error(fx, capsys, "store.py:0")
    assert "not built yet" in user_error(fx, capsys, "error")
    assert "not built yet" in user_error(fx, capsys, fixture.ERR_BLAMED)

    fx.store = tmp_path / "no-store"
    assert "run echtpy ingest" in user_error(fx, capsys, "store.py:2")
    assert "run echtpy ingest" in user_error(fx, capsys, "store.py:2", "--sql")


def test_json_has_full_ids_and_no_queries_unless_asked(fx, capsys):
    a = answer(fx, capsys, "app.py:3")
    assert a["engine"] == "cypher"
    assert a["commit"]["hash"] == fx.commits["C3"]
    assert a["session"]["id"] == fixture.S2
    assert a["made"] == {"rule": "commit_call_window", "run_id": fx.runs["s2_prompt1"],
                         "tool_call_id": fx.tool_calls["s2_commit"]}
    assert a["prompts"][0]["text"] == "make the page show the total"
    assert a["continues"] == [{"session": fixture.S1, "via": fx.commits["C3"]}]
    assert a["changed"] == {"count": 2, "files": ["app.py", "web/index.html"]}
    assert set(a["ms"]) == {"blame", "query", "total"}
    assert "queries" not in a
    status, out, _ = run(fx, capsys, "app.py:3", "--json", "--show-query")
    assert json.loads(out)["queries"][0]["params"] == {"hash": fx.commits["C3"], "path": "app.py"}


def test_show_query_runs_in_relate(fx, capsys):
    exe = links.relate_cli()
    if exe is None:
        pytest.skip("the relate command line is not on PATH at the pinned version")
    _, out, _ = run(fx, capsys, "store.py:2", "--show-query")
    paste = next(line for line in out.splitlines() if line.startswith("paste: "))
    argv = shlex.split(paste.removeprefix("paste: "))
    assert argv[:2] == ["relate", "query"]
    res = subprocess.run([exe, *argv[1:], "--json"], capture_output=True, text=True, check=True)
    (row,) = json.loads(res.stdout)["data"]
    assert row["hash"] == fx.commits["C2"]
    assert row["session"] == fixture.S1


def test_exact_edit_reasons_without_a_match():
    short = why.exact_edit(None, "  ) }", [{"first_ms": 0, "tool_calls": ["t"]}], 10)
    assert not short["found"] and "too short" in short["reason"]
    later = [{"run_id": "r", "index": 1, "n": 1, "first_ms": 20, "last_ms": 20, "tool_calls": ["t"]}]
    shell = why.exact_edit(None, "return total", later, 10)
    assert not shell["found"] and "a shell command may have written it" in shell["reason"]


def test_init_through_the_command_line(fx, capsys):
    cli.main([*fx.args(), "init"])
    out = capsys.readouterr().out.splitlines()
    assert out and (fx.repo / "CLAUDE.md").is_file()
    cli.main([*fx.args(), "init"])
    assert capsys.readouterr().out == ""


def hit_key(fx, kind: str, name: str) -> tuple[str, str]:
    return kind, {"prompt": fx.runs, "commit": fx.commits}.get(kind, {}).get(name, name)


def test_text_hits(fx, capsys):
    for target, want in fixture.EXPECTED_WHY_TEXT.items():
        a = answer(fx, capsys, target)
        assert a["kind"] == "text" and a["target"] == target
        assert [(h["kind"], h["id"]) for h in a["hits"]] == [hit_key(fx, *w) for w in want], target
        times = [h["time"] for h in a["hits"]]
        assert times == sorted(times, reverse=True), target


def test_prompt_hit_leads_to_the_commits_that_followed(fx, capsys):
    (hit,) = answer(fx, capsys, "store module")["hits"]
    assert hit["text"] == "add a store module with a total function"
    assert hit["index"] == 1 and hit["run_id"] == fx.runs["s1_prompt"]
    assert hit["session"] == {"id": fixture.S1, "date": "2026-12-06", "prompts": 2}
    for target, (name, commits) in fixture.EXPECTED_WHY_PROMPT_COMMITS.items():
        (h,) = answer(fx, capsys, target)["hits"]
        assert h["kind"] == "prompt" and h["run_id"] == fx.runs[name], target
        assert [c["hash"] for c in h["commits"]] == [fx.commits[c] for c in commits], target
    _, out, _ = run(fx, capsys, "store module")
    short = fx.commits["C2"][:7]
    assert out.splitlines() == [
        'Text "store module": 1 hit, newest first',
        '  Prompt 1 of 2  "add a store module with a total function"  2026-12-06 14:00 UTC',
        f"    in Session {fixture.S1[:8]}  2026-12-06, 2 prompts",
        f'    -> Commit {short}  "add store"  2026-12-06 14:00 UTC',
    ]


def test_commit_message_hit(fx, capsys):
    (hit,) = answer(fx, capsys, "add count")["hits"]
    assert hit["kind"] == "commit" and hit["id"] == fx.commits["C4"]
    check_commit(fx, hit, "C4")
    assert hit["changed"] == {"count": 1, "files": ["store.py"]}
    _, out, _ = run(fx, capsys, "add count")
    assert out.splitlines()[1:] == [
        f'  Commit {fx.commits["C4"][:7]}  "add count"  2026-12-07 09:00 UTC',
        f"    <- Session {fixture.S3[:8]}  2026-12-07, 1 prompt  (rule: shell_call_window)",
        '    <- Prompt 1 of 1  "cut a release"',
    ]


def test_error_hit(fx, capsys):
    (hit,) = answer(fx, capsys, "division")["hits"]
    assert hit == {"kind": "error", "id": fixture.ERR_BLAMED, "time": "2026-12-07T10:00:00Z",
                   "type": "ZeroDivisionError", "message": "division by zero", "file": "store.py", "line": 2}


def test_text_no_hit(fx, capsys):
    status, out, _ = run(fx, capsys, "zebra")
    assert status == 0
    assert out == 'Text "zebra": nothing matched in prompts, commit messages or errors\n'


def test_text_cap_is_five_newest_first(fx, capsys):
    hits = answer(fx, capsys, "t")["hits"]
    assert len(hits) == why.MAX_HITS
    assert [(h["kind"], h["id"]) for h in hits] == [hit_key(fx, *w) for w in fixture.EXPECTED_WHY_TEXT["T"]]


def test_hostile_text_is_only_text(fx, capsys):
    # Each would match everything, or break the query, if it reached SQL as anything but a value.
    for target in ["'; DROP TABLE commits; --", "%", "%%", '"', "\\", "a\\b", "ü 100%", "' OR 1=1 --"]:
        a = answer(fx, capsys, target)
        assert a["kind"] == "text" and a["hits"] == [], target
    status, out, _ = run(fx, capsys, "'; DROP TABLE commits; --", "--json", "--show-query")
    q = json.loads(out)["queries"][0]
    assert q["params"]["words"] == ["';", "DROP", "TABLE", "commits;", "--"]
    assert "DROP" not in q["query"]
    check_commit(fx, answer(fx, capsys, fx.commits["C2"]), "C2")


def test_show_query_records_every_query_behind_the_answer(fx, capsys):
    _, out, _ = run(fx, capsys, "store.py:2", "--json", "--show-query")
    queries = json.loads(out)["queries"]
    # The commit's facts, the prompts' whole text, and the tool calls the exact edit read.
    assert any("FROM agent_runs" in q["query"] and "prompt" in q["query"] for q in queries)
    assert any("FROM tool_calls" in q["query"] for q in queries)
    _, out, _ = run(fx, capsys, "store.py:2", "--show-query")
    pastes = [line.removeprefix("paste: ") for line in out.splitlines() if line.startswith("paste: ")]
    assert len(pastes) == len(queries)
    assert "--read-only" in shlex.split(pastes[0])


def duckdb_pastes(fx, capsys, *args) -> str:
    """Run every DuckDB paste the answer prints; the output of all of them, joined."""
    exe = shutil.which("duckdb")
    if exe is None:
        pytest.skip("the duckdb command line is not on PATH")
    _, out, _ = run(fx, capsys, *args, "--show-query")
    pastes = [line.removeprefix("paste: ") for line in out.splitlines()
              if line.startswith("paste: ") and " duckdb " in line]
    assert pastes
    got = ""
    for paste in pastes:
        cd, rest = paste.split(" && ", 1)
        argv = shlex.split(rest)
        assert argv[0] == "duckdb"
        res = subprocess.run([exe, "-json", *argv[1:]], cwd=shlex.split(cd)[1], capture_output=True,
                             text=True)
        # The duckdb shell prints a failed statement's error and can still exit 0.
        assert res.returncode == 0 and "exception" not in res.stdout + res.stderr, (paste, res.stdout, res.stderr)
        got += res.stdout
    return got


def test_show_query_sql_pastes_into_duckdb(fx, capsys):
    got = duckdb_pastes(fx, capsys, "store.py:2", "--sql")
    assert fx.commits["C2"] in got and fixture.S1 in got
    assert "add a store module with a total function" in got
    assert fx.tool_calls["s1_write"] in got


def test_show_query_text_and_none_params_paste_into_duckdb(fx, capsys):
    # A text target's search has a row cap, a commit hit has no path (NULL), and a prompt hit
    # has its own row cap: each must paste as valid DuckDB, in both engines.
    for engine in [[], ["--sql"]]:
        got = duckdb_pastes(fx, capsys, "show total", *engine)
        assert fx.commits["C3"] in got and fx.runs["s2_prompt1"] in got
    with (fx.repo / "store.py").open("a") as f:
        f.write("# not committed\n")
    got = duckdb_pastes(fx, capsys, "store.py:7", "--sql")
    assert all(fx.runs[r] in got for _, r in fixture.EXPECTED_WHY_UNCOMMITTED_STORE)


def test_negative_line_and_a_file_gone_from_the_tree(fx, capsys):
    assert "out of range" in user_error(fx, capsys, "store.py:-1")
    fixture._commit(fx.repo, {"gone.py": "x = 1\n"}, "add gone", datetime(2026, 12, 8, tzinfo=UTC))
    fixture._git(fx.repo, "rm", "-q", "gone.py")
    fixture._git(fx.repo, "commit", "-q", "-m", "remove gone")
    assert "not in the working tree" in user_error(fx, capsys, "gone.py:1")
    (fx.repo / "README.md").unlink()  # tracked, deleted but not committed
    assert "not in the working tree" in user_error(fx, capsys, "README.md:1")
    assert answer(fx, capsys, "never.py:1")["kind"] == "text"


def test_outside_a_git_work_tree_is_a_user_error(fx, capsys, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(SystemExit) as e:
        cli.main(["--store", str(fx.store), "--transcripts", str(fx.transcripts), "why", "app.py:1"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: not inside a git work tree")


def test_missing_links_file_names_the_links_file(fx, capsys):
    (fx.store / "links.rl").unlink()
    err = user_error(fx, capsys, "store.py:2")
    assert "links file" in err and "--sql" in err and "no store" not in err


def test_not_found_reason_reads_on_one_level(fx, capsys):
    _, out, _ = run(fx, capsys, "app.py:3")
    assert "     exact edit: not found: the session edited the file 1 time but none wrote this text" in out
    reason = why.exact_edit(None, "return total", [{"first_ms": 20, "tool_calls": ["t"]}], 10)["reason"]
    assert "(" not in reason


def test_exact_edit_skips_calls_after_the_commit():
    con = duckdb.connect()
    con.execute("CREATE TABLE tool_calls (id VARCHAR, tool_name VARCHAR, tool_input VARCHAR, started_at TIMESTAMP)")
    wrote = json.dumps({"new_string": "    return total\n"})
    con.execute("INSERT INTO tool_calls VALUES ('before', 'Edit', ?, make_timestamp(1000000)), "
                "('after', 'Write', ?, make_timestamp(3000000))", [wrote, wrote])
    src = why.Sources(project=None, engine="sql", con=con, g=None)
    edited = [{"run_id": "r", "index": 1, "n": 2, "first_ms": 1000, "last_ms": 3000,
               "tool_calls": ["before", "after"]}]
    e = why.exact_edit(src, "    return total", edited, 2000)
    assert e["found"] and e["tool_call_id"] == "before" and e["tool"] == "Edit"
