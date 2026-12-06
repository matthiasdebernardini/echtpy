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
from echtpy import ask, cli, links, project, store, why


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
        no_session = "no session in the store is tied to this commit" in out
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


def test_sha256_repo(tmp_path, monkeypatch, capsys):
    # The fixture makes SHA-1 repos only: 64-character ids, and an uncommitted line blamed on 64 zeros.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    repo = tmp_path / "repo"
    fixture._git(tmp_path, "init", "-q", "--object-format=sha256", "-b", "main", str(repo))
    (repo / "app.py").write_text("a = 1\nb = 2\n")
    fixture._git(repo, "add", "-A")
    fixture._git(repo, "commit", "-q", "-m", "add app", when="2026-12-09T09:00:00+00:00")
    with (repo / "app.py").open("a") as f:
        f.write("c = 3\n")
    (tmp_path / "transcripts").mkdir()
    args = ["--repo", str(repo), "--store", str(tmp_path / "store"), "--log", str(tmp_path / "log"),
            "--transcripts", str(tmp_path / "transcripts"), "--recorded-root", "/nowhere"]
    cli.main([*args, "ingest", "--json"])
    capsys.readouterr()
    h = fixture._git(repo, "rev-parse", "HEAD")
    assert len(h) == 64
    for target, flags in [(h, []), (h[:50], []), ("app.py:3", []), ("app.py:3", ["--sql"]),
                          ("app.py:3", ["--history"])]:
        status = 0
        try:
            cli.main([*args, "why", target, "--json", *flags])
        except SystemExit as e:
            status = e.code
        out = capsys.readouterr().out
        assert status == 0, (target, flags)
        a = json.loads(out)
        if target == "app.py:3":
            assert a["line"]["commit"] is None
        else:
            assert a["kind"] == "commit" and a["commit"]["hash"] == h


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
    # The run's first edit came in the second after the commit's (a commit covers its whole second).
    later = [{"run_id": "r", "index": 1, "n": 1, "first_ms": 2000, "last_ms": 2000, "tool_calls": ["t"]}]
    shell = why.exact_edit(None, "return total", later, 1000)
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
    assert out == 'Text "zebra": nothing matched in prompts, commit messages, errors, log records, meetings or tasks\n'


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


def test_a_file_outside_the_repo_does_not_hide_one_the_repo_knows(fx, capsys, tmp_path, monkeypatch):
    """Run from another directory that has its own README.md: the repo's deleted one still counts."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "README.md").write_text("another project\n")
    (elsewhere / "only_here.py").write_text("x = 1\n")
    monkeypatch.chdir(elsewhere)
    (fx.repo / "README.md").unlink()
    assert "not in the working tree" in user_error(fx, capsys, "README.md:1")
    assert "not a file tracked by git" in user_error(fx, capsys, "only_here.py:1")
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
    reason = why.exact_edit(None, "return total", [{"first_ms": 2000, "tool_calls": ["t"]}], 1000)["reason"]
    assert "(" not in reason


def test_exact_edit_skips_calls_after_the_commit():
    con = duckdb.connect()
    con.execute("CREATE TABLE tool_calls (id VARCHAR, tool_name VARCHAR, tool_input VARCHAR, started_at TIMESTAMP, "
                "success BOOLEAN)")
    wrote = json.dumps({"new_string": "    return total\n"})
    con.execute("INSERT INTO tool_calls (id, tool_name, tool_input, started_at) VALUES ('before', 'Edit', ?, make_timestamp(1000000)), "
                "('after', 'Write', ?, make_timestamp(3000000))", [wrote, wrote])
    src = why.Sources(project=None, engine="sql", con=con, g=None)
    edited = [{"run_id": "r", "index": 1, "n": 2, "first_ms": 1000, "last_ms": 3000,
               "tool_calls": ["before", "after"]}]
    e = why.exact_edit(src, "    return total", edited, 2000)
    assert e["found"] and e["tool_call_id"] == "before" and e["tool"] == "Edit"


def edits_source(*new_strings: str) -> tuple[why.Sources, list[dict]]:
    """A store whose only session made one Edit call per new_string, a second apart."""
    con = duckdb.connect()
    con.execute("CREATE TABLE tool_calls (id VARCHAR, tool_name VARCHAR, tool_input VARCHAR, started_at TIMESTAMP, "
                "success BOOLEAN)")
    ids = [f"t{i}" for i in range(len(new_strings))]
    for i, s in enumerate(new_strings):
        con.execute("INSERT INTO tool_calls (id, tool_name, tool_input, started_at) VALUES (?, 'Edit', ?, make_timestamp(?))",
                    [ids[i], json.dumps({"old_string": "x", "new_string": s}), (i + 1) * 1_000_000])
    edited = [{"run_id": "r", "index": 1, "n": len(ids), "first_ms": 1000, "last_ms": len(ids) * 1000,
               "tool_calls": ids}]
    return why.Sources(project=None, engine="sql", con=con, g=None), edited


def test_a_whole_line_edit_wins_over_a_later_edit_of_a_piece_found_in_it():
    # t0 wrote the line whole; t1, later, wrote a one-line text that also sits inside it (another call site).
    src, edited = edits_source("def f(items):\n    total = compute_total(items)\n    return total\n",
                               "compute_total(items)")
    e = why.exact_edit(src, "    total = compute_total(items)", edited, 10_000)
    assert e["found"] and e["tool_call_id"] == "t0"


def test_exact_edit_finds_an_edit_that_wrote_part_of_the_line():
    # The reported case: the Edit rewrote the start of the line and left its end.
    line = 'import { addDays, dayDiff, isTimeZone, localDate } from "../../src/lib/time";'
    src, edited = edits_source("import { addDays, dayDiff }", "import { addDays, dayDiff, isTimeZone, localDate }")
    e = why.exact_edit(src, line, edited, 10_000)
    assert e["found"] and e["tool_call_id"] == "t1"
    # The first line of a longer text ends a file line; the last line of one starts a file line.
    src, edited = edits_source("round_half_up(total, places=2)\n    return result\n")
    assert why.exact_edit(src, "    result = round_half_up(total, places=2)", edited, 10_000)["found"]
    src, edited = edits_source("def total(prices):\n    return sum(prices) / len(prices)")
    assert why.exact_edit(src, "    return sum(prices) / len(prices)  # per item", edited, 10_000)["found"]
    # A text of one line inside a longer line.
    src, edited = edits_source("total([float(a) for a in sys.argv[1:]])")
    assert why.exact_edit(src, '    print("shop", total([float(a) for a in sys.argv[1:]]))', edited, 10_000)["found"]
    # A bracket or two words do not claim a line.
    src, edited = edits_source(")", "return x", "foo(\n    ) }")
    e = why.exact_edit(src, "    return x if x else foo(y) }", edited, 10_000)
    assert not e["found"] and e["reason"] == "the session edited the file 3 times but none wrote this text"


def test_a_fragment_needs_twelve_characters_and_half_the_line():
    assert why.MIN_FRAGMENT == 12
    line = "abcdefghijkl" + "m" * 12              # 24 non-space characters
    assert why._wrote(line, "abcdefghijkl")          # 12, half the line
    assert not why._wrote(line, "bcdefghijkl")       # 11
    assert why._wrote(line, "m" * 12 + "\nx = 1")    # a first line of 12 that ends the line
    assert not why._wrote(line, "x = 1\n" + "m" * 12)  # a last line must start the line, not end it
    assert not why._wrote(line + "n", "abcdefghijkl")  # 12 of 25: under half
    assert not why._wrote(line + "n", "x\nabcdefghijkl")  # a last line of 12 that starts it: under half
    assert why._wrote("ab cd ef gh ij kl", "ab cd ef gh ij kl")  # the whole line, as before
    assert why._wrote("  ) }", "  ) }")              # a whole line is not a fragment


def test_a_fragment_keeps_its_own_indentation():
    # An indented statement does not end an assignment.
    line = "total = calculate_invoice_total(items)"
    src, edited = edits_source("    calculate_invoice_total(items)\n    log_done()")
    assert not why._wrote(line, "    calculate_invoice_total(items)\n    log_done()")
    assert not why.exact_edit(src, line, edited, 10_000)["found"]
    # A last line starts a file line only with its own indentation.
    written = "    x = 1\n    return round_total(amount, currency)"
    src, edited = edits_source(written)
    assert not why._wrote("return round_total(amount, currency)  # legacy", written)
    assert not why.exact_edit(src, "return round_total(amount, currency)  # legacy", edited, 10_000)["found"]
    e = why.exact_edit(src, "    return round_total(amount, currency)  # legacy", edited, 10_000)
    assert e["found"] and e["tool_call_id"] == "t0"
    # The reported case still holds: a one-line text inside the longer import line.
    line = 'import { addDays, dayDiff, isTimeZone, localDate } from "../../src/lib/time";'
    src, edited = edits_source("import { addDays, dayDiff, isTimeZone, localDate }")
    assert why.exact_edit(src, line, edited, 10_000)["found"]


def test_a_line_inside_a_longer_written_line_is_not_its_edit():
    # t0 wrote the line whole; t1, later, wrote a longer line that starts with it.
    src, edited = edits_source("def f(items):\n    return total\n", "    return total_cost\n")
    assert why.exact_edit(src, "    return total", edited, 10_000)["tool_call_id"] == "t0"
    src, edited = edits_source("    return total_cost\n")
    e = why.exact_edit(src, "    return total", edited, 10_000)
    assert not e["found"] and e["reason"] == "the session edited the file 1 time but none wrote this text"
    assert not why._wrote("    return total", "    return total_cost")


def edit_calls(*calls: tuple[str, bool | None, int]) -> tuple[why.Sources, list[dict]]:
    """A store whose only session made one Edit call per (new_string, success, ms)."""
    con = duckdb.connect()
    con.execute("CREATE TABLE tool_calls (id VARCHAR, tool_name VARCHAR, tool_input VARCHAR, "
                "started_at TIMESTAMP, success BOOLEAN)")
    ids = [f"t{i}" for i in range(len(calls))]
    for i, (s, ok, ms) in enumerate(calls):
        con.execute("INSERT INTO tool_calls VALUES (?, 'Edit', ?, make_timestamp(?), ?)",
                    [ids[i], json.dumps({"old_string": "x", "new_string": s}), ms * 1000, ok])
    edited = [{"run_id": "r", "index": 1, "n": len(ids), "first_ms": min(c[2] for c in calls),
               "last_ms": max(c[2] for c in calls), "tool_calls": ids}]
    return why.Sources(project=None, engine="sql", con=con, g=None), edited


def test_a_failed_edit_wrote_nothing():
    line = "    total = compute_total(items)"
    # t0 wrote the line and succeeded; t1, later, wrote it again and failed; t2 has no result.
    src, edited = edit_calls((line, True, 1000), (line, False, 2000), ("unrelated = 1", None, 3000))
    e = why.exact_edit(src, line, edited, 10_000)
    assert e["found"] and e["tool_call_id"] == "t0"
    # A call with no result (NULL) still counts.
    src, edited = edit_calls((line, None, 1000), (line, False, 2000))
    assert why.exact_edit(src, line, edited, 10_000)["tool_call_id"] == "t0"
    # Only failed calls: the session made no edit-tool change.
    src, edited = edit_calls((line, False, 1000))
    e = why.exact_edit(src, line, edited, 10_000)
    assert not e["found"] and "a shell command may have written it" in e["reason"]


def test_the_miss_reason_counts_the_calls_considered():
    # Of four calls: one failed and one came after the commit; two were considered.
    src, edited = edit_calls(("a = 1", True, 1000), ("b = 2", None, 2000), ("c = 3", False, 3000),
                             ("d = 4", True, 20_000))
    e = why.exact_edit(src, "    total = compute_total(items)", edited, 10_000)
    assert not e["found"] and e["reason"] == "the session edited the file 2 times but none wrote this text"


def test_an_edit_in_the_commits_second_is_before_it():
    # Git stamps the commit 10:00 (10_000 ms); the Edit ran 200 ms into that second, then the commit.
    line = "    total = compute_total(items)"
    src, edited = edit_calls((line, True, 10_200))
    e = why.exact_edit(src, line, edited, 10_000)
    assert e["found"] and e["tool_call_id"] == "t0"
    # An edit in the following second came after the commit, as the run's first edit or a later one.
    src, edited = edit_calls((line, True, 11_000))
    e = why.exact_edit(src, line, edited, 10_000)
    assert not e["found"] and "a shell command may have written it" in e["reason"]
    src, edited = edit_calls(("a = 1", True, 9000), (line, True, 11_000))
    e = why.exact_edit(src, line, edited, 10_000)
    assert not e["found"] and e["reason"] == "the session edited the file 1 time but none wrote this text"


# ---- errors -----------------------------------------------------------------------------

@pytest.fixture
def fx_added(tmp_path, monkeypatch, capsys):
    """The fixture with add_errors()'s dirty-tree error and error with no frame inside the repo."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    fixture.add_errors(fx)
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return fx


def check_error(fx, a: dict, error_id: str) -> None:
    ran, blamed, exact = fixture.EXPECTED_WHY_ERRORS[error_id]
    assert a["kind"] == "error" and a["error"]["id"] == error_id
    if ran is not None:
        assert a["error"]["sha"] == fx.commits[ran]
    if blamed is None:
        assert a["commit"] is None and a["line"] is None and a["exact_edit"] is None
        return
    assert a["line"]["commit"] == fx.commits[blamed]
    check_commit(fx, a, blamed)
    e = a["exact_edit"]
    if exact in fx.tool_calls:
        assert e["found"] and e["tool_call_id"] == fx.tool_calls[exact]
    else:
        assert not e["found"] and e["reason"] == exact


def test_every_error(fx_added, capsys):
    for error_id in fixture.EXPECTED_WHY_ERRORS:
        check_error(fx_added, answer(fx_added, capsys, error_id), error_id)


def test_error_blamed_to_a_session_commit(fx, capsys):
    _, out, _ = run(fx, capsys, fixture.ERR_BLAMED)
    c2, c4 = fx.commits["C2"], fx.commits["C4"]
    assert out.splitlines() == [
        "Error err_00000000a1  ZeroDivisionError: division by zero  2026-12-07 10:00 UTC",
        f"  at store.py:2 in total  (version {c4[:7]}, clean tree)",
        f'  <- Commit {c2[:7]}  "add store"  2026-12-06 14:00 UTC',
        f"  <- Session {fixture.S1[:8]}  2026-12-06, 2 prompts  (rule: hash_in_output)",
        '  <- Prompt 1 of 2  "add a store module with a total function"',
        f"     exact edit: found (Write, tool call {fx.tool_calls['s1_write']}, prompt 1)",
        "Frames inside the repo, outermost first:",
        "  app.py:7 in main",
        "  store.py:2 in total",
        "Prompts in this session up to the commit:",
        "  *  1. add a store module with a total function",
        "Files the commit changed: 1",
        "  store.py",
        f"ids: error={fixture.ERR_BLAMED} commit={c2} session={fixture.S1} run={fx.runs['s1_prompt']}",
    ]


def test_error_with_an_unknown_sha(fx, capsys):
    a = answer(fx, capsys, fixture.ERR_UNKNOWN)
    check_error(fx, a, fixture.ERR_UNKNOWN)
    assert a["error"]["sha"] == fixture.UNKNOWN_SHA
    _, out, _ = run(fx, capsys, fixture.ERR_UNKNOWN)
    assert out.splitlines() == [
        "Error err_00000000b2  ValueError: could not convert string to float: 'x'  2026-12-07 11:00 UTC",
        f"  at app.py:7 in main  (version {fixture.UNKNOWN_SHA[:7]}, uncommitted changes when it ran)",
        "  the version that ran is not known, so the line cannot be blamed",
        "Frames inside the repo, outermost first:",
        "  app.py:7 in main",
        f"ids: error={fixture.ERR_UNKNOWN}",
    ]


def test_error_word_is_the_latest(fx, capsys):
    a = answer(fx, capsys, "error")
    assert a["target"] == "error" and a["error"]["id"] == fixture.EXPECTED_WHY_LATEST
    check_error(fx, a, fixture.EXPECTED_WHY_LATEST)


def test_error_word_is_the_newest_by_time(fx_added, capsys):
    # The newest error by time, not the last line of the log.
    a = answer(fx_added, capsys, "error")
    assert a["error"]["id"] == fixture.EXPECTED_WHY_LATEST_ADDED
    check_error(fx_added, a, fixture.EXPECTED_WHY_LATEST_ADDED)


def test_error_prefix(fx, capsys):
    a = answer(fx, capsys, fixture.ERR_BLAMED[:-1])
    assert a["target"] == fixture.ERR_BLAMED[:-1]
    check_error(fx, a, fixture.ERR_BLAMED)


def test_exact_edit_follows_a_rename(fx, capsys):
    # The line was written as store.py:2 and committed in C2; the file is new_store.py today.
    fixture._git(fx.repo, "mv", "store.py", "new_store.py")
    fixture._git(fx.repo, "commit", "-q", "-m", "rename store", when="2026-12-09T10:00:00+00:00")
    rename = fixture._git(fx.repo, "rev-parse", "HEAD")
    error_id = "err_00000000c3"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps({"id": error_id, "ts": "2026-12-09T11:00:00Z", "type": "ZeroDivisionError",
                            "message": "division by zero", "sha": rename, "dirty": False,
                            "frames": [{"file": "new_store.py", "line": 2, "function": "total"}]}) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    for engine in ([], ["--sql"]):
        for target in ("new_store.py:2", error_id):
            status, out, _ = run(fx, capsys, target, "--json", *engine)
            assert status == 0, (target, engine)
            a = json.loads(out)
            assert a["line"]["commit"] == fx.commits["C2"] and a["line"]["path"] == "new_store.py", (target, engine)
            e = a["exact_edit"]
            assert e["found"] and e["tool_call_id"] == fx.tool_calls["s1_write"], (target, engine)
    # The version that ran is gone from git; the commit that wrote the line is still there.
    fixture._git(fx.repo, "reset", "-q", "--hard", "HEAD~1")
    fixture._git(fx.repo, "reflog", "expire", "--expire=now", "--all")
    fixture._git(fx.repo, "gc", "-q", "--prune=now")
    for engine in ([], ["--sql"]):
        status, out, _ = run(fx, capsys, error_id, "--json", *engine)
        assert status == 0, engine
        a = json.loads(out)
        assert a["line"]["commit"] == fx.commits["C2"] and a["line"]["text"] is None, engine


def test_ambiguous_and_unknown_error(fx, capsys):
    common = "err_00000000"
    assert all(e.startswith(common) for e in (fixture.ERR_BLAMED, fixture.ERR_UNKNOWN))
    assert "ambiguous" in user_error(fx, capsys, common)
    assert "ambiguous" in user_error(fx, capsys, common, "--sql")
    assert "no error err_ff" in user_error(fx, capsys, "err_ff")
    assert "no error err_ff" in user_error(fx, capsys, "err_ff", "--sql")


def test_text_and_files_starting_with_err_are_not_error_ids(fx, capsys):
    """Only "error" and err_ plus up to 10 hex characters (the hook's id) name an error; a file
    err_handler.py is still a file and err_code is still text."""
    fixture._commit(fx.repo, {"err_handler.py": "x = 1\n"}, "err handler", datetime(2026, 12, 8, 9, 0, 0))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    for engine in ((), ("--sql",)):
        status, out, _ = run(fx, capsys, "err_handler.py:1", "--json", *engine)
        assert status == 0, engine
        a = json.loads(out)
        assert a["kind"] == "line" and a["line"]["path"] == "err_handler.py", engine
        status, out, _ = run(fx, capsys, "err_code", "--json", *engine)
        assert status == 0, engine
        assert json.loads(out)["kind"] == "text", engine
    assert "no error err_ff" in user_error(fx, capsys, "err_ff")


def test_no_errors_at_all(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    (fx.log / "errors.jsonl").unlink()
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    for engine in [[], ["--sql"]]:
        assert "no errors" in user_error(fx, capsys, "error", *engine)
        assert "no error" in user_error(fx, capsys, fixture.ERR_BLAMED, *engine)


def test_error_with_no_frame_in_the_repo(fx_added, capsys):
    a = answer(fx_added, capsys, fixture.ERR_NO_FRAME)
    check_error(fx_added, a, fixture.ERR_NO_FRAME)
    assert a["error"]["file"] is None and a["error"]["frames"] == []
    _, out, _ = run(fx_added, capsys, fixture.ERR_NO_FRAME)
    assert out.splitlines() == [
        "Error err_00000000d4  KeyboardInterrupt  2026-12-08 11:00 UTC",
        "  no frame is inside the repo",
        f"ids: error={fixture.ERR_NO_FRAME}",
    ]


def test_dirty_tree_error(fx_added, capsys):
    a = answer(fx_added, capsys, fixture.ERR_DIRTY)
    check_error(fx_added, a, fixture.ERR_DIRTY)
    assert a["error"]["dirty"] is True
    # The line as it was at the version that ran.
    assert a["line"] == {"path": "store.py", "number": 6, "text": "    return len(items)",
                         "commit": fx_added.commits["C4"]}
    _, out, _ = run(fx_added, capsys, fixture.ERR_DIRTY)
    lines = out.splitlines()
    assert lines[1] == (f"  at store.py:6 in count  (version {fx_added.commits['C5'][:7]}, uncommitted changes "
                        "when it ran, so the commit is the last committed version of that line)")
    assert lines[2] == f'  <- Commit {fx_added.commits["C4"][:7]}  "add count"  2026-12-07 09:00 UTC'
    assert lines[3] == f"  <- Session {fixture.S3[:8]}  2026-12-07, 1 prompt  (rule: shell_call_window)"


def test_error_json_fields(fx, capsys):
    a = answer(fx, capsys, fixture.ERR_BLAMED)
    assert a["engine"] == "cypher" and a["target"] == fixture.ERR_BLAMED
    assert a["error"] == {
        "id": fixture.ERR_BLAMED, "time": "2026-12-07T10:00:00Z", "type": "ZeroDivisionError",
        "message": "division by zero", "sha": fx.commits["C4"], "dirty": False,
        "file": "store.py", "line": 2, "function": "total",
        "frames": [{"file": "app.py", "line": 7, "function": "main"},
                   {"file": "store.py", "line": 2, "function": "total"}],
        "logged_before": {"count": 0, "records": []}}
    assert a["line"] == {"path": "store.py", "number": 2, "text": "    return sum(prices) / len(prices)",
                         "commit": fx.commits["C2"]}
    assert a["made"] == {"rule": "hash_in_output", "run_id": fx.runs["s1_prompt"],
                         "tool_call_id": fx.tool_calls["s1_commit"]}
    assert a["made_by"] == {"run_id": fx.runs["s1_prompt"], "index": 1}
    assert a["changed"] == {"count": 1, "files": ["store.py"]}
    assert set(a["ms"]) == {"blame", "query", "total"}
    assert "queries" not in a
    _, out, _ = run(fx, capsys, "error", "--json", "--show-query")
    assert json.loads(out)["queries"][0]["params"] == {"prefix": ""}


def test_error_hit_short_form_matches_the_error_answer(fx, capsys):
    _, hit_out, _ = run(fx, capsys, "division")
    _, out, _ = run(fx, capsys, fixture.ERR_BLAMED)
    head, at = out.splitlines()[:2]
    assert hit_out.splitlines()[1:] == [f"  {head}", "    at store.py:2"]
    assert at.startswith("  at store.py:2 ")


def test_error_show_query_runs_in_relate(fx, capsys):
    exe = links.relate_cli()
    if exe is None:
        pytest.skip("the relate command line is not on PATH at the pinned version")
    _, out, _ = run(fx, capsys, fixture.ERR_BLAMED[:-1], "--show-query")
    paste = next(line for line in out.splitlines() if line.startswith("paste: "))
    argv = shlex.split(paste.removeprefix("paste: "))
    assert argv[:2] == ["relate", "query"]
    res = subprocess.run([exe, *argv[1:], "--json"], capture_output=True, text=True, check=True)
    (row,) = json.loads(res.stdout)["data"]
    assert row["id"] == fixture.ERR_BLAMED and row["blamed"] == fx.commits["C2"] and row["matches"] == 1


def test_error_show_query_pastes_into_duckdb(fx, capsys):
    got = duckdb_pastes(fx, capsys, fixture.ERR_BLAMED, "--sql")
    assert fx.commits["C2"] in got and fixture.S1 in got
    assert fx.tool_calls["s1_write"] in got
    # With Cypher, only the frames come from the tables.
    got = duckdb_pastes(fx, capsys, "error")
    assert "app.py" in got


def uncommitted_error(fx, error_id: str, minute: int, file: str, line: int) -> dict:
    return {"id": error_id, "ts": f"2026-12-08T13:{minute:02d}:00Z", "type": "NameError",
            "message": "name 'x' is not defined", "sha": fx.commits["C5"], "dirty": True,
            "frames": [{"file": "app.py", "line": 7, "function": "main"},
                       {"file": file, "line": line, "function": "count"}]}


@pytest.mark.parametrize("file, line, why_not", [
    ("store.py", 3, "is not code"),         # blank at C5: the failing line was inserted since
    ("store.py", 9, "does not exist"),      # C5's store.py has 6 lines
    ("new.py", 1, "does not exist"),        # a file not committed at all
])
def test_dirty_error_on_a_line_never_committed_names_no_commit(fx, capsys, file, line, why_not):
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, "err_00000000e1", 0, file, line)) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = answer(fx, capsys, "err_00000000e1")
    assert a["commit"] is None and a["session"] is None and a["exact_edit"] is None
    assert a["line"] == {"path": file, "number": line, "text": "" if why_not == "is not code" else None,
                         "commit": None}
    _, sql, _ = run(fx, capsys, "err_00000000e1", "--json", "--sql")
    sql = json.loads(sql)
    assert {k: v for k, v in sql.items() if k not in ("engine", "ms")} == \
        {k: v for k, v in a.items() if k not in ("engine", "ms")}
    _, out, _ = run(fx, capsys, "err_00000000e1")
    c5 = fx.commits["C5"][:7]
    assert out.splitlines() == [
        "Error err_00000000e1  NameError: name 'x' is not defined  2026-12-08 13:00 UTC",
        f"  at {file}:{line} in count  (version {c5}, uncommitted changes when it ran)",
        f"  the failing line was not committed: line {line} of {file} at {c5} {why_not}, so no commit wrote it",
        "Frames inside the repo, outermost first:",
        "  app.py:7 in main",
        f"  {file}:{line} in count",
        "ids: error=err_00000000e1",
    ]


def test_clean_error_in_a_file_not_committed_yet_says_so(fx, capsys):
    """The hook leaves untracked files out of "dirty", so a new file that was never added
    fails on a clean tree at a version that does not hold it. That version is known."""
    error = uncommitted_error(fx, "err_00000000e2", 1, "new.py", 4) | {"dirty": False}
    error["frames"][-1]["text"] = "    return x"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(error) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = answer(fx, capsys, "err_00000000e2")
    assert a["commit"] is None and a["line"] == {"path": "new.py", "number": 4, "text": None, "commit": None}
    _, sql, _ = run(fx, capsys, "err_00000000e2", "--json", "--sql")
    assert json.loads(sql)["line"] == a["line"]
    _, out, _ = run(fx, capsys, "err_00000000e2")
    c5 = fx.commits["C5"][:7]
    assert out.splitlines()[1:3] == [
        f"  at new.py:4 in count  (version {c5}, clean tree)",
        f"  the code that ran was not committed yet: line 4 of new.py at {c5} does not exist (a new file that "
        "was never added does not count as an uncommitted change), so no commit is blamed",
    ]


def test_error_blamed_on_a_commit_that_was_amended_away_says_so(fx, capsys):
    """The commit that wrote the failing line was amended after the error. Git still knows the old
    commit by its hash, so ingest blames it, but the history no longer lists it. The line was
    committed: why must not say it was not."""
    old = fixture._commit(fx.repo, {"late.py": "def f(x):\n    return 1 / x\n"}, "add late",
                          datetime(2026, 12, 8, 14, 0, tzinfo=UTC))
    error = {"id": "err_00000000e3", "ts": "2026-12-08T14:05:00Z", "type": "ZeroDivisionError",
             "message": "division by zero", "sha": old, "dirty": False,
             "frames": [{"file": "late.py", "line": 2, "function": "f", "text": "    return 1 / x"}]}
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(error) + "\n")
    fixture._git(fx.repo, "commit", "-q", "--amend", "-m", "add late, reworded")
    assert fixture._git(fx.repo, "rev-parse", "HEAD") != old
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    for engine in ([], ["--sql"]):
        _, out, _ = run(fx, capsys, "err_00000000e3", *engine)
        assert out.splitlines()[1:3] == [
            f"  at late.py:2 in f  (version {old[:7]}, clean tree)",
            f"  the line was committed in {old[:7]}, which is no longer in the history (amended or rebased since "
            "the error), so no session can be named",
        ], engine
        _, js, _ = run(fx, capsys, "err_00000000e3", "--json", *engine)
        a = json.loads(js)
        assert a["commit"] is None and a["error"]["blame_gone"] == old


@pytest.mark.parametrize("line, why_not", [
    (5, "is not the line that ran"),  # uncommitted changes moved it down one line
    (9, "does not exist"),            # past the end of C5's store.py
    (6, None),                        # the same line at C5, so it is blamed
])
def test_dirty_error_whose_logged_text_is_not_at_that_number(fx, capsys, line, why_not):
    e = uncommitted_error(fx, "err_00000000e2", 0, "store.py", line)
    e["frames"][-1]["text"] = "return len(items)"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(e) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = answer(fx, capsys, "err_00000000e2")
    _, sql, _ = run(fx, capsys, "err_00000000e2", "--json", "--sql")
    sql = json.loads(sql)
    assert {k: v for k, v in sql.items() if k not in ("engine", "ms")} == \
        {k: v for k, v in a.items() if k not in ("engine", "ms")}
    _, out, _ = run(fx, capsys, "err_00000000e2")
    c5 = fx.commits["C5"][:7]
    if why_not is None:
        assert a["line"]["commit"] == fx.commits["C4"] == a["commit"]["hash"]
        assert out.splitlines()[2].startswith(f"  <- Commit {fx.commits['C4'][:7]}")
        return
    assert a["commit"] is None and a["session"] is None and a["exact_edit"] is None
    assert a["line"]["commit"] is None
    assert out.splitlines()[2] == (f"  the failing line cannot be placed at the committed version: line {line} "
                                   f"of store.py at {c5} {why_not}, so no commit is blamed")

def test_latest_error_takes_time_linear_in_the_log(fx, capsys):
    # The prefix count once ran inside RETURN for every error, so 1,000 errors took 0.6 s and
    # 10,000 took 49 s on Cypher. With 3,000 the quadratic form took several seconds.
    with (fx.log / "errors.jsonl").open("a") as f:
        for i in range(3000):
            e = uncommitted_error(fx, f"err_1{i:09x}", i % 60, "store.py", 6)
            f.write(json.dumps(e | {"ts": f"2026-12-09T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}Z"}) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = answer(fx, capsys, "error")
    assert a["error"]["id"] == f"err_1{2999:09x}"
    assert a["ms"]["query"] < 1500
    assert "ambiguous" in user_error(fx, capsys, "err_1")


# ---- log records ------------------------------------------------------------------------

@pytest.fixture
def fx_logs(tmp_path, monkeypatch, capsys):
    """The fixture with add_logs()'s log records."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    fixture.add_logs(fx)
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return fx


def log_line(fx, id: str, sha: str, file: str | None, line: int | None, text: str | None, **extra) -> str:
    """One more record as the hook writes it, in a launch of its own."""
    return json.dumps({"id": id, "ts": "2026-12-08T14:05:00.000+00:00", "level": "INFO", "logger": "shop",
                       "message": "late record", "exc": None, "file": file, "line": line,
                       "function": "f" if file else None, "text": text, "sha": sha, "dirty": False,
                       "launch": "launch_0000000000e3", "pid": 77, "seq": 1} | extra) + "\n"


def both_engines(fx, capsys, target: str) -> dict:
    """The --json answer without "engine" and "ms", which is the same from both engines."""
    a = {k: v for k, v in answer(fx, capsys, target).items() if k not in ("engine", "ms")}
    _, sql, _ = run(fx, capsys, target, "--json", "--sql")
    assert {k: v for k, v in json.loads(sql).items() if k not in ("engine", "ms")} == a, target
    return a


def test_a_log_record_walks_to_the_commit_session_prompt_and_exact_edit(fx_logs, capsys):
    fx = fx_logs
    c2, c4 = fx.commits["C2"], fx.commits["C4"]
    a = both_engines(fx, capsys, fixture.LOG_TOTAL)
    assert a["kind"] == "log" and a["error"] is None and a["hits"] is None and a["log_hits"] is None
    assert a["log"] == {"id": fixture.LOG_TOTAL, "time": "2026-12-07T09:59:58Z", "level": "INFO",
                        "logger": "shop.store", "message": "summing 3 prices", "exc": None, "sha": c4,
                        "dirty": False, "file": "store.py", "line": 2, "function": "total",
                        "text": "return sum(prices) / len(prices)", "launch": fixture.LAUNCH_A,
                        "pid": fixture.PID_A, "seq": 8}
    assert a["line"] == {"path": "store.py", "number": 2, "text": "    return sum(prices) / len(prices)", "commit": c2}
    check_commit(fx, a, "C2")
    assert a["exact_edit"]["found"] and a["exact_edit"]["tool_call_id"] == fx.tool_calls["s1_write"]
    for engine in ([], ["--sql"]):
        _, out, _ = run(fx, capsys, fixture.LOG_TOTAL, *engine)
        assert out.splitlines() == [
            f"Log {fixture.LOG_TOTAL}  INFO shop.store: summing 3 prices  2026-12-07 09:59 UTC",
            f"  at store.py:2 in total  (version {c4[:7]}, clean tree)",
            f'  <- Commit {c2[:7]}  "add store"  2026-12-06 14:00 UTC',
            f"  <- Session {fixture.S1[:8]}  2026-12-06, 2 prompts  (rule: hash_in_output)",
            '  <- Prompt 1 of 2  "add a store module with a total function"',
            f"     exact edit: found (Write, tool call {fx.tool_calls['s1_write']}, prompt 1)",
            "Prompts in this session up to the commit:",
            "  *  1. add a store module with a total function",
            "Files the commit changed: 1",
            "  store.py",
            f"ids: log={fixture.LOG_TOTAL} commit={c2} session={fixture.S1} run={fx.runs['s1_prompt']}",
        ], engine
    # A line another session wrote: app.py:7 is C3's, and S2's edits wrote no text of it.
    a = both_engines(fx, capsys, fixture.LOG_MAIN)
    check_commit(fx, a, "C3")
    assert a["exact_edit"]["reason"] == "the session edited the file 1 time but none wrote this text"


def test_log_is_the_newest_record_and_a_record_with_no_file_stops_at_its_head(fx_logs, capsys):
    a = both_engines(fx_logs, capsys, "log")
    assert a["target"] == "log" and a["log"]["id"] == fixture.LOG_NO_FILE
    assert a["log"]["file"] is None and a["line"] is None and a["commit"] is None and a["exact_edit"] is None
    assert both_engines(fx_logs, capsys, fixture.LOG_NO_FILE) == a | {"target": fixture.LOG_NO_FILE}
    for engine in ([], ["--sql"]):
        _, out, _ = run(fx_logs, capsys, "log", *engine)
        assert out.splitlines() == [
            f"Log {fixture.LOG_NO_FILE}  DEBUG urllib3.connectionpool: Starting new HTTPS connection (1): "
            "example.invalid:443  2026-12-08 11:30 UTC",
            "  made by code with no file in the repo (a library), so it names no line to blame",
            f"ids: log={fixture.LOG_NO_FILE}",
        ]


def test_log_prefix_unknown_ambiguous_and_text_that_only_starts_like_one(fx_logs, capsys):
    fx = fx_logs
    # Every fixture id shares its first 15 hex digits with another, so a unique prefix needs a record of its own.
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, "log_c0ffee0000000001", fx.commits["C5"], "app.py", 3, "from store import total"))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = both_engines(fx, capsys, "log_c0ffee")
    assert a["target"] == "log_c0ffee" and a["log"]["id"] == "log_c0ffee0000000001"
    assert a == both_engines(fx, capsys, "log_c0ffee0000000001") | {"target": "log_c0ffee"}
    check_commit(fx, a, "C3")
    for engine in ([], ["--sql"]):
        assert user_error(fx, capsys, "log_00000000000000a", *engine) == (
            "echtpy: log prefix log_00000000000000a is ambiguous: it matches 5 log records\n")
        assert user_error(fx, capsys, "log_ff", *engine) == "echtpy: no log record log_ff in the store\n"
        assert "--history needs a file:line target; log is a log" in user_error(fx, capsys, "log", "--history",
                                                                                 *engine)
    # Shaped like no id, so it is text.
    a = answer(fx, capsys, "log_level")
    assert a["kind"] == "text" and a["hits"] == [] and a["log_hits"] == []


def test_no_log_records_at_all(fx, capsys):
    for engine in ([], ["--sql"]):
        assert user_error(fx, capsys, "log", *engine) == "echtpy: no log records in the store\n"


def test_a_log_record_blamed_on_a_commit_that_was_amended_away_says_so(fx, capsys):
    old = fixture._commit(fx.repo, {"late.py": "import logging\nlogging.warning('late')\n"}, "add late",
                          datetime(2026, 12, 8, 14, 0, tzinfo=UTC))
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, "log_00000000000000e3", old, "late.py", 2, "logging.warning('late')"))
    fixture._git(fx.repo, "commit", "-q", "--amend", "-m", "add late, reworded")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = both_engines(fx, capsys, "log")
    assert a["commit"] is None and a["line"] is None and a["log"]["blame_gone"] == old
    for engine in ([], ["--sql"]):
        _, out, _ = run(fx, capsys, "log", *engine)
        assert out.splitlines() == [
            "Log log_00000000000000e3  INFO shop: late record  2026-12-08 14:05 UTC",
            f"  at late.py:2 in f  (version {old[:7]}, clean tree)",
            f"  the line was committed in {old[:7]}, which is no longer in the history (amended or rebased since "
            "the record), so no session can be named",
            "ids: log=log_00000000000000e3",
        ], engine


def test_an_error_lists_what_its_run_logged_before_it(fx_logs, capsys):
    fx = fx_logs
    a = both_engines(fx, capsys, fixture.ERR_BLAMED)
    before = a["error"]["logged_before"]
    # Not the record after it, nor the forked child's, nor the other launch's.
    assert before["count"] == 3
    assert [r["id"] for r in before["records"]] == fixture.LOGS_BEFORE_BLAMED[::-1]
    assert before["records"][0] == {"id": fixture.LOG_MAIN, "time": "2026-12-07T09:59:57Z", "level": "INFO",
                                    "logger": "shop", "message": "pricing 3 items", "exc": None, "file": "app.py",
                                    "line": 7}
    c2, c4 = fx.commits["C2"], fx.commits["C4"]
    for engine in ([], ["--sql"]):
        _, out, _ = run(fx, capsys, fixture.ERR_BLAMED, *engine)
        assert out.splitlines() == [
            "Error err_00000000a1  ZeroDivisionError: division by zero  2026-12-07 10:00 UTC",
            f"  at store.py:2 in total  (version {c4[:7]}, clean tree)",
            f'  <- Commit {c2[:7]}  "add store"  2026-12-06 14:00 UTC',
            f"  <- Session {fixture.S1[:8]}  2026-12-06, 2 prompts  (rule: hash_in_output)",
            '  <- Prompt 1 of 2  "add a store module with a total function"',
            f"     exact edit: found (Write, tool call {fx.tool_calls['s1_write']}, prompt 1)",
            "Frames inside the repo, outermost first:",
            "  app.py:7 in main",
            "  store.py:2 in total",
            "Log records the same run of the app wrote before the error: the last 3 of 3, oldest first",
            f"  09:59:57 UTC  INFO shop: pricing 3 items  at app.py:7  {fixture.LOG_MAIN}",
            f"  09:59:58 UTC  INFO shop.store: summing 3 prices  at store.py:2  {fixture.LOG_TOTAL}",
            f"  09:59:59 UTC  WARNING shop.store: summing 0 prices  at store.py:2  {fixture.LOG_TOTAL_AGAIN}",
            "Prompts in this session up to the commit:",
            "  *  1. add a store module with a total function",
            "Files the commit changed: 1",
            "  store.py",
            f"ids: error={fixture.ERR_BLAMED} commit={c2} session={fixture.S1} run={fx.runs['s1_prompt']}",
        ], engine
    # An error an older hook wrote names no launch, so nothing can be said of what came before it.
    a = both_engines(fx, capsys, fixture.ERR_UNKNOWN)
    assert a["error"]["logged_before"] is None


def test_the_last_five_records_before_an_error_and_the_count_of_all(fx, capsys):
    with (fx.log / "logs.jsonl").open("a") as f:
        for seq in range(1, 10):
            f.write(log_line(fx, f"log_{seq:016x}", fx.commits["C4"], "store.py", 2, "return sum(prices) / len(prices)",
                             launch=fixture.LAUNCH_A, pid=fixture.PID_A, seq=seq, message=f"step {seq}",
                             ts=f"2026-12-07T09:59:{50 + seq:02d}.000+00:00"))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    before = both_engines(fx, capsys, fixture.ERR_BLAMED)["error"]["logged_before"]
    assert before["count"] == 9
    assert [r["message"] for r in before["records"]] == [f"step {n}" for n in range(5, 10)]
    _, out, _ = run(fx, capsys, fixture.ERR_BLAMED)
    assert "Log records the same run of the app wrote before the error: the last 5 of 9, oldest first" in out


def test_text_search_finds_log_records_apart_from_the_hits(fx, capsys):
    want = {t: answer(fx, capsys, t)["hits"] for t in fixture.EXPECTED_WHY_TEXT}
    fixture.add_logs(fx)
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    for target, hits in want.items():
        # Logs never take a place among the hits, however new they are.
        assert answer(fx, capsys, target)["hits"] == hits, target
    # Two records from one call site, the newest first, are one log hit.
    a = both_engines(fx, capsys, "counting")
    assert a["hits"] == [] and a["log_hits"] == [
        {"id": fixture.LOG_AFTER, "time": "2026-12-07T10:00:00Z", "level": "INFO", "logger": "shop.store",
         "message": "counting 0 items", "exc": None, "file": "store.py", "line": 6, "count": 2}]
    _, out, _ = run(fx, capsys, "counting")
    assert out.splitlines() == [
        'Text "counting": nothing matched in prompts, commit messages, errors, meetings or tasks',
        "Log records: 1 hit, one per place that logged them, newest first",
        f"  Log {fixture.LOG_AFTER}  INFO shop.store: counting 0 items  2026-12-07 10:00 UTC",
        "    at store.py:6, 2 records",
    ]
    # At most two, the newest places first; a record with no file is its own place.
    a = both_engines(fx, capsys, "s")
    assert [h["id"] for h in a["log_hits"]] == [fixture.LOG_NO_FILE, fixture.LOG_LATER]
    _, out, _ = run(fx, capsys, "s")
    lines = out.splitlines()
    assert lines[-5:] == [
        "Log records: 2 hits, one per place that logged them, newest first",
        f"  Log {fixture.LOG_NO_FILE}  DEBUG urllib3.connectionpool: Starting new HTTPS connection (1): "
        "example.invalid:443  2026-12-08 11:30 UTC",
        "    1 record",
        f"  Log {fixture.LOG_LATER}  INFO shop: imported store  2026-12-08 11:30 UTC",
        "    at app.py:3, 1 record",
    ]
    assert lines[0].startswith('Text "s": 5 hits, newest first')
    # A text target with hits and no log record: its output is as it was.
    a = answer(fx, capsys, "show total")
    assert a["log_hits"] == []
    _, out, _ = run(fx, capsys, "show total")
    assert "Log records" not in out


def test_an_old_store_says_to_ingest_again(fx, capsys):
    (fx.store / "tables" / "logs.parquet").unlink()
    for engine in ([], ["--sql"]):
        err = user_error(fx, capsys, "error", *engine)
        assert err == (f"echtpy: the store at {fx.store} was built by an older echtpy and has no logs table; "
                       "run echtpy ingest\n")
    proj = project.resolve(repo=fx.repo, store=fx.store, log=fx.log, transcripts=fx.transcripts,
                           recorded_root=fx.recorded_root)
    with pytest.raises(SystemExit, match="older echtpy and has no logs table; run echtpy ingest"):
        ask.connect(proj, ask.VISIBLE_TABLES)


def test_two_records_from_one_line_with_two_levels_are_one_hit(fx_logs, capsys):
    # LOG_TOTAL (INFO) and LOG_TOTAL_AGAIN (WARNING) both come from store.py:2.
    a = both_engines(fx_logs, capsys, "summing")
    assert [(h["id"], h["level"], h["file"], h["line"], h["count"]) for h in a["log_hits"]] == [
        (fixture.LOG_TOTAL_AGAIN, "WARNING", "store.py", 2, 2)]


def test_records_with_no_file_are_one_hit_per_level_logger_and_message(fx, capsys):
    sha = fx.commits["C5"]
    with (fx.log / "logs.jsonl").open("a") as f:
        for n, message in enumerate(["retrying the upload", "retrying the upload", "retrying the download"], 1):
            f.write(log_line(fx, f"log_{n:016x}", sha, None, None, None, level="WARNING", logger="urllib3",
                             message=message, seq=n, ts=f"2026-12-08T14:05:0{n}.000+00:00"))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = both_engines(fx, capsys, "retrying")
    assert [(h["id"], h["message"], h["file"], h["count"]) for h in a["log_hits"]] == [
        (f"log_{3:016x}", "retrying the download", None, 1), (f"log_{2:016x}", "retrying the upload", None, 2)]


def test_an_error_with_no_frame_in_the_repo_still_lists_what_its_run_logged_before_it(fx, capsys):
    sha = fx.commits["C5"]
    with (fx.log / "logs.jsonl").open("a") as f:
        for seq in (1, 2):
            f.write(log_line(fx, f"log_{seq:016x}", sha, None, None, None, message=f"step {seq}", seq=seq,
                             ts=f"2026-12-08T14:05:0{seq}.000+00:00"))
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps({"id": "err_00000000e1", "ts": "2026-12-08T14:05:03Z", "type": "OSError",
                            "message": "disk full", "sha": sha, "dirty": False, "launch": "launch_0000000000e3",
                            "pid": 77, "seq": 3, "frames": []}) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = both_engines(fx, capsys, "err_00000000e1")
    assert a["error"]["file"] is None
    before = a["error"]["logged_before"]
    assert before["count"] == 2 and [r["id"] for r in before["records"]] == [f"log_{1:016x}", f"log_{2:016x}"]
    for engine in ([], ["--sql"]):
        _, out, _ = run(fx, capsys, "err_00000000e1", *engine)
        lines = out.splitlines()
        i = lines.index("Log records the same run of the app wrote before the error: the last 2 of 2, oldest first")
        assert lines[i + 1:i + 3] == [f"  14:05:01 UTC  INFO shop: step 1  log_{1:016x}",
                                      f"  14:05:02 UTC  INFO shop: step 2  log_{2:016x}"], engine


def test_a_records_exc_is_searched_and_shown(fx, capsys):
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, "log_00000000000000e4", fx.commits["C5"], None, None, None, level="ERROR",
                         message="pricing failed", exc="KeyError: 'JPY'"))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = both_engines(fx, capsys, "JPY")
    assert [(h["id"], h["message"], h["exc"]) for h in a["log_hits"]] == [
        ("log_00000000000000e4", "pricing failed", "KeyError: 'JPY'")]
    _, out, _ = run(fx, capsys, "JPY")
    assert ("  Log log_00000000000000e4  ERROR shop: pricing failed  (KeyError: 'JPY')  2026-12-08 14:05 UTC"
            in out.splitlines())


def test_show_query_log_pastes_run_in_duckdb(fx_logs, capsys):
    for engine in [[], ["--sql"]]:
        assert fixture.LOG_NO_FILE in duckdb_pastes(fx_logs, capsys, "log", *engine)
        assert fixture.LOG_TOTAL in duckdb_pastes(fx_logs, capsys, fixture.LOG_TOTAL, *engine)
        got = duckdb_pastes(fx_logs, capsys, fixture.ERR_BLAMED, *engine)
        assert all(r in got for r in fixture.LOGS_BEFORE_BLAMED)
        assert fixture.LOG_TOTAL_AGAIN in duckdb_pastes(fx_logs, capsys, "summing", *engine)


# ---- a store older than the raw files ---------------------------------------------------------

@pytest.mark.parametrize("engine", [[], ["--sql"]])
def test_stale_store_says_run_ingest(fx_logs, capsys, engine):
    """What git, errors.jsonl, logs.jsonl or tasks.jsonl holds and the store does not is never
    answered as something else: why says to ingest, or for `why log` answers and warns."""
    fx = fx_logs
    ingest = "run echtpy ingest"

    # (a) A commit made since the ingest is not text.
    fixture._git(fx.repo, "commit", "-q", "--allow-empty", "-m", "late", when="2026-12-09T09:00:00+00:00")
    new = fixture._git(fx.repo, "rev-parse", "HEAD")
    assert user_error(fx, capsys, new[:10], *engine) == (
        f"echtpy: commit {new[:7]} is in git but not in the store; {ingest}\n")

    # (b) Amended away, ingest cannot store it: it must not say to ingest.
    fixture._git(fx.repo, "commit", "-q", "--amend", "--allow-empty", "-m", "late, reworded",
                 when="2026-12-09T09:00:00+00:00")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    err = user_error(fx, capsys, new[:10], *engine)
    assert f"commit {new[:7]} is in git but no longer in the history" in err and ingest not in err

    # (c) A branch named in hex letters names some other commit: still text, with no alarm.
    fixture._git(fx.repo, "branch", "cafe")
    if not any(h.startswith("cafe") for h in fixture._git(fx.repo, "rev-list", "--all").split()):
        status, out, err = run(fx, capsys, "cafe", "--json", *engine)
        assert (status, json.loads(out)["kind"], err) == (0, "text", "")

    # (d) A newer error: `why error` would explain an older one.
    late_error = "err_00000000f6"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, late_error, 0, "store.py", 6) | {"ts": "2026-12-09T10:00:00Z"})
                + "\n")
    assert user_error(fx, capsys, "error", *engine) == (
        f"echtpy: the newest error in errors.jsonl, {late_error}, is not in the store; {ingest}\n")
    assert user_error(fx, capsys, late_error, *engine) == (
        f"echtpy: {late_error} is in errors.jsonl but not in the store; {ingest}\n")

    # (e) A newer log record: `why log` still answers, and says newer ones wait.
    late_log = "log_00000000000000f7"
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, late_log, fx.commits["C5"], None, None, None, ts="2026-12-09T10:00:00.000+00:00"))
    status, out, err = run(fx, capsys, "log", "--json", *engine)
    assert status == 0 and json.loads(out)["log"]["id"] == fixture.LOG_NO_FILE
    assert err == ("echtpy: logs.jsonl has records newer than the store; this is the newest stored record. "
                   "Run echtpy ingest for the newer ones\n")
    assert user_error(fx, capsys, late_log, *engine) == (
        f"echtpy: {late_log} is in logs.jsonl but not in the store; {ingest}\n")

    # (f) A task added since the ingest.
    late_task = "task_000000f8"
    (fx.log / "tasks.jsonl").write_text(json.dumps(
        {"id": late_task, "segment_id": "seg_0000000000_0", "title": "ship it", "ts": "2026-12-09T10:00:00Z"}) + "\n")
    assert user_error(fx, capsys, late_task, *engine) == (
        f"echtpy: {late_task} is in tasks.jsonl but not in the store; {ingest}\n")

    # (g) After an ingest every one of them answers, with nothing on stderr.
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    for target, kind in ((late_error, "error"), ("error", "error"), ("log", "log"), (late_log, "log"),
                         (late_task, "task")):
        status, out, err = run(fx, capsys, target, "--json", *engine)
        assert (status, json.loads(out)["kind"], err) == (0, kind, ""), target
    assert json.loads(run(fx, capsys, "error", "--json", *engine)[1])["error"]["id"] == late_error
    assert json.loads(run(fx, capsys, "log", "--json", *engine)[1])["log"]["id"] == late_log

    # A tie in the same millisecond goes to the later line, as ingest orders them.
    tied = "err_00000000f9"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, tied, 0, "store.py", 6) | {"ts": "2026-12-09T10:00:00Z"}) + "\n")
    assert tied in user_error(fx, capsys, "error", *engine)


@pytest.mark.parametrize("engine", [[], ["--sql"]])
def test_a_short_hex_word_that_only_an_amended_commit_starts_with_is_text(fx, capsys, engine):
    """A word of 4 to 6 hex letters (beef, 2026) is a search unless a stored or listed commit
    starts with it: a commit amended away is no reason to refuse it. From 7, git's own short id,
    the refusal stands; a listed commit not yet stored is refused at any length."""
    fixture._git(fx.repo, "commit", "-q", "--allow-empty", "-m", "late", when="2026-12-09T09:00:00+00:00")
    gone = fixture._git(fx.repo, "rev-parse", "HEAD")
    assert user_error(fx, capsys, gone[:4], *engine) == (
        f"echtpy: commit {gone[:7]} is in git but not in the store; run echtpy ingest\n")
    fixture._git(fx.repo, "commit", "-q", "--amend", "--allow-empty", "-m", "late, reworded",
                 when="2026-12-09T09:00:00+00:00")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    assert not any(h.startswith(gone[:4]) for h in fixture._git(fx.repo, "rev-list", "--all").split())
    for word in (gone[:4], gone[:6]):
        status, out, err = run(fx, capsys, word, "--json", *engine)
        assert (status, json.loads(out)["kind"], err) == (0, "text", ""), word
    assert "no longer in the history" in user_error(fx, capsys, gone[:7], *engine)


def compact(line: str) -> str:
    """The same record in the compact JSON an app in another language writes."""
    return json.dumps(json.loads(line), separators=(",", ":"))


def test_stale_store_finds_compact_ids(fx_logs, capsys):
    """An id in errors.jsonl or logs.jsonl written as compact JSON is still found there."""
    fx, ingest = fx_logs, "run echtpy ingest"
    late_error, late_log = "err_00000000fa", "log_00000000000000fb"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, late_error, 0, "store.py", 6), separators=(",", ":")) + "\n")
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(compact(log_line(fx, late_log, fx.commits["C5"], None, None, None)) + "\n")
    assert user_error(fx, capsys, late_error) == (
        f"echtpy: {late_error} is in errors.jsonl but not in the store; {ingest}\n")
    assert user_error(fx, capsys, late_log) == (
        f"echtpy: {late_log} is in logs.jsonl but not in the store; {ingest}\n")


def test_newer_logs_recovers_a_compact_record_after_a_cut_off_line(fx_logs, capsys):
    """The last line of logs.jsonl is a cut-off record with a compact one appended: that one is newer."""
    fx = fx_logs
    cut = compact(log_line(fx, "log_00000000000000fc", fx.commits["C5"], None, None, None))[:60]
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(cut + compact(log_line(fx, "log_00000000000000fd", fx.commits["C5"], None, None, None)) + "\n")
    status, out, err = run(fx, capsys, "log", "--json")
    assert status == 0 and json.loads(out)["log"]["id"] == fixture.LOG_NO_FILE
    assert err == ("echtpy: logs.jsonl has records newer than the store; this is the newest stored record. "
                   "Run echtpy ingest for the newer ones\n")


def test_newest_error_ties_on_the_engines_millisecond_not_the_microsecond(fx, capsys):
    """Both engines order errors by epoch_ms, then by line: an error appended in the same
    millisecond but a few microseconds earlier is the newest once ingested."""
    first, later = "err_00000000e5", "err_00000000e6"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, first, 0, "store.py", 6) | {"ts": "2026-12-09T10:00:00.123400Z"})
                + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, later, 0, "store.py", 6) | {"ts": "2026-12-09T10:00:00.123100Z"})
                + "\n")
    for engine in ([], ["--sql"]):
        assert user_error(fx, capsys, "error", *engine) == (
            f"echtpy: the newest error in errors.jsonl, {later}, is not in the store; run echtpy ingest\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    assert both_engines(fx, capsys, "error")["error"]["id"] == later


def test_log_with_an_empty_store_and_records_waiting_says_run_ingest(fx, capsys):
    """The first run: ingest found no log records, then the app logged one."""
    late_log = "log_00000000000000e7"
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, late_log, fx.commits["C5"], None, None, None))
    for engine in ([], ["--sql"]):
        assert user_error(fx, capsys, "log", *engine) == (
            f"echtpy: the newest record in logs.jsonl, {late_log}, is not in the store; run echtpy ingest\n")


def test_newer_logs_walks_back_past_a_cut_off_last_line(fx_logs, capsys, monkeypatch):
    """The app appended records and was killed writing the next: its last line is cut off and holds
    no whole record, so the record before it is the newest. Small reads make the walk cross several."""
    fx = fx_logs
    monkeypatch.setattr(why, "TAIL_READ", 50)
    with (fx.log / "logs.jsonl").open("a") as f:
        for n in range(3):
            f.write(log_line(fx, f"log_00000000000000e{n}", fx.commits["C5"], None, None, None, seq=n + 1))
        f.write(log_line(fx, "log_00000000000000e3", fx.commits["C5"], None, None, None)[:70])
    for engine in ([], ["--sql"]):
        status, out, err = run(fx, capsys, "log", "--json", *engine)
        assert status == 0 and json.loads(out)["log"]["id"] == fixture.LOG_NO_FILE
        assert err == ("echtpy: logs.jsonl has records newer than the store; this is the newest stored record. "
                       "Run echtpy ingest for the newer ones\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    status, out, err = run(fx, capsys, "log", "--json")
    assert (status, err) == (0, "") and json.loads(out)["log"]["id"] == "log_00000000000000e2"


def test_an_error_id_of_sixteen_hex_digits_is_an_error_id(fx, capsys):
    """An app in another language may write up to 16 hex digits; why takes the id it stores."""
    long_id = "err_0123456789abcdef"
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, long_id, 0, "store.py", 6)) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    for target in (long_id, long_id[:15]):
        a = both_engines(fx, capsys, target)
        assert a["kind"] == "error" and a["error"]["id"] == long_id


def test_exact_short_error_and_log_ids_win_over_longer_ids_with_same_prefix(fx, capsys):
    """A valid short id (1..16 hex digits) that prefixes another stored id is still addressable."""
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, "err_a1", 0, "store.py", 6) | {"ts": "2026-12-08T10:00:00Z"}) + "\n")
        f.write(json.dumps(uncommitted_error(fx, "err_a1b2", 0, "store.py", 6) | {"ts": "2026-12-08T11:00:00Z"}) + "\n")
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, "log_a1", fx.commits["C5"], None, None, None, message="short", seq=1,
                         ts="2026-12-08T10:00:00.000+00:00"))
        f.write(log_line(fx, "log_a1b2", fx.commits["C5"], None, None, None, message="longer", seq=2,
                         ts="2026-12-08T11:00:00.000+00:00"))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a_err = both_engines(fx, capsys, "err_a1")
    assert a_err["error"]["id"] == "err_a1"
    a_log = both_engines(fx, capsys, "log_a1")
    assert a_log["log"]["id"] == "log_a1" and a_log["log"]["message"] == "short"
    # A non-exact prefix matching both is still ambiguous in both engines.
    for engine in ([], ["--sql"]):
        assert "ambiguous" in user_error(fx, capsys, "err_a", *engine)
        assert "ambiguous" in user_error(fx, capsys, "log_a", *engine)
    # A newly appended short exact id says to run ingest even while a longer stored id shares its prefix.
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, "err_b1b2", 0, "store.py", 6) | {"ts": "2026-12-08T12:00:00Z"}) + "\n")
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, "log_b1b2", fx.commits["C5"], None, None, None, message="stored long", seq=3,
                         ts="2026-12-08T12:00:00.000+00:00"))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write(json.dumps(uncommitted_error(fx, "err_b1", 0, "store.py", 6) | {"ts": "2026-12-08T12:01:00Z"}) + "\n")
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(log_line(fx, "log_b1", fx.commits["C5"], None, None, None, message="new short", seq=4,
                         ts="2026-12-08T12:01:00.000+00:00"))
    for engine in ([], ["--sql"]):
        assert "run echtpy ingest" in user_error(fx, capsys, "err_b1", *engine)
        assert "run echtpy ingest" in user_error(fx, capsys, "log_b1", *engine)


def test_written_handles_non_list_edits():
    assert why._written('{"edits": 123}') == []
