"""echtpy ask's raw record folded into the ask tables by ingest, and the replay view."""
import json
import os
import shutil
import subprocess
from datetime import datetime

import anthropic
import duckdb
import httpx2
import pytest

import fixture
from echtpy import ask, cli, links, project, schema, why
from test_ask import Response, Script, Text, Usage, submit, tools

ASK_TABLES = ["ask_runs", "ask_traces", "ask_api_calls", "ask_tool_calls"]
# Every model call below uses this usage. At the claude-opus-5-5 list price (USD per million:
# input 4, 5-minute cache write 5, cache read 0.20, output 20) one call costs
# 1000 * 4 + 300 * 5 + 5000 * 0.20 + 200 * 20 = 10,500 millionths of a dollar.
USAGE = Usage(input_tokens=1000, output_tokens=200, cache_creation_input_tokens=300, cache_read_input_tokens=5000)
CALL_USD = 0.0105
SQL = "SELECT short, subject FROM commits ORDER BY committed_at LIMIT 2"
CYPHER = "MATCH (s:Session)-[:MADE]->(c:Commit) RETURN s.id AS session, c.short AS short ORDER BY short"


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fx = fixture.build(tmp_path)
    ingest(fx, capsys)
    return fx


@pytest.fixture
def proj(fx):
    return project.resolve(repo=fx.repo, store=fx.store, log=fx.log, transcripts=fx.transcripts,
                           recorded_root=fx.recorded_root)


def ingest(fx, capsys) -> dict:
    cli.main([*fx.args(), "ingest", "--json"])
    out = json.loads(capsys.readouterr().out)
    del out["seconds"]
    return out


def rows(fx, sql: str) -> list[tuple]:
    con = duckdb.connect()
    for t in schema.TABLE_NAMES:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM '{fx.store / 'tables' / f'{t}.parquet'}'")
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def answered_run(proj, question="which session made each commit?", question_id="q01") -> dict:
    """Four steps: describe, then sql and cypher in one turn after a rate limit, then submit."""
    limited = anthropic.RateLimitError("slow down", body=None, response=httpx2.Response(
        429, request=httpx2.Request("POST", "https://api.invalid/v1/messages")))
    steps = [tools(("tu_d", "describe", {}), thinking="Schema first."),
             limited,
             tools(("tu_s", "sql", {"query": SQL}), ("tu_c", "cypher", {"query": CYPHER})),
             submit("tu_a", answer="three sessions made three commits", evidence=[fixture.S1])]
    for s in steps:
        if isinstance(s, Response):
            s.usage = USAGE
    return ask.run(proj, question, Script(*steps), question_id=question_id, sleep=lambda s: None)


def test_ingest_folds_a_run_into_four_tables(fx, proj, capsys):
    result = answered_run(proj)
    rid = result["run_id"]
    out = ingest(fx, capsys)
    assert {t: out["tables"][t] for t in ASK_TABLES} == {"ask_runs": 1, "ask_traces": 3, "ask_api_calls": 4,
                                                         "ask_tool_calls": 4}
    run = dict(zip(schema.columns("ask_runs"), rows(fx, "SELECT * FROM ask_runs")[0]))
    started, ended = run.pop("started_at"), run.pop("ended_at")
    assert isinstance(started, datetime) and ended >= started
    assert run.pop("duration_ms") >= 0
    assert run.pop("estimated_cost_usd") == pytest.approx(3 * CALL_USD)
    assert run == {
        "run_id": rid, "question_id": "q01", "prompt": "which session made each commit?",
        "final_response": "three sessions made three commits", "evidence": [fixture.S1], "total_iterations": 3,
        "status": "answered", "stop_reason": "tool_use", "model": "claude-opus-5-5", "toolset": "graph-first",
        "api_calls": 4, "input_tokens": 3000, "cache_creation_input_tokens": 900, "cache_read_input_tokens": 15000,
        "output_tokens": 600, "tool_call_count": 4, "source_file": f"asks/{rid}.jsonl", "source_line": 1}

    calls = rows(fx, "SELECT id, iteration, attempt, model, request_id, input_tokens, estimated_cost_usd, "
                     "price_source, error FROM ask_api_calls ORDER BY iteration, attempt")
    assert [c[:3] for c in calls] == [(f"{rid}-1-1", 1, 1), (f"{rid}-2-1", 2, 1), (f"{rid}-2-2", 2, 2),
                                      (f"{rid}-3-1", 3, 1)]
    assert calls[1][4:] == (None, None, None, None, "RateLimitError: slow down")
    assert calls[2][3:] == ("claude-opus-5-5", "req_test", 1000, pytest.approx(CALL_USD),
                            "list_price_2026-12-02", None)

    traces = rows(fx, "SELECT id, iteration, action, tool_name, tool_calls, thinking, claude_response "
                      "FROM ask_traces ORDER BY iteration")
    assert traces == [
        (f"{rid}-1", 1, "tool_use", "describe", '[{"id": "tu_d", "name": "describe"}]', "Schema first.", None),
        (f"{rid}-2", 2, "tool_use", "sql",
         '[{"id": "tu_s", "name": "sql"}, {"id": "tu_c", "name": "cypher"}]', None, None),
        (f"{rid}-3", 3, "tool_use", "submit_answer", '[{"id": "tu_a", "name": "submit_answer"}]', None, None)]

    record = {r["tool_use_id"]: r for r in map(json.loads, open(result["record"])) if r["type"] == "tool_call"}
    tcalls = rows(fx, "SELECT id, run_id, iteration, tool_name, tool_call_id, tool_input, output, output_rows, "
                      "output_summary, success, truncated, result_chars, error_type FROM ask_tool_calls")
    assert len(tcalls) == 4
    for (id_, run_id, it, name, tcid, tin, output, n, summary, ok, trunc, chars, etype) in tcalls:
        r = record[tcid]
        assert id_ == f"{rid}-{tcid}"
        assert (run_id, it, name, tcid, json.loads(tin), output, n, ok, trunc, chars, etype) == (
            rid, r["iteration"], r["name"], r["tool_use_id"], r["input"], r["output"], r["rows"], True, False,
            len(r["output"]), None)
        assert summary == output[:2000]
    assert record["tu_s"]["rows"] == 2 and record["tu_c"]["rows"] == 3
    assert rows(fx, "SELECT query_result FROM ask_traces WHERE iteration = 2") == [(record["tu_s"]["output"],)]


def test_a_run_with_no_end_line_is_incomplete(fx, proj, capsys):
    result = ask.run(proj, "q", Script(tools(("tu_1", "describe", {})), submit()))
    path = result["record"]
    lines = open(path).read().splitlines()
    with open(path, "w") as f:
        f.write("\n".join(lines[:3]) + "\n")  # run, api_call, tool_call: killed before the second step
    ingest(fx, capsys)
    assert rows(fx, "SELECT status, final_response, ended_at, total_iterations, api_calls, tool_call_count "
                    "FROM ask_runs") == [("incomplete", None, None, 1, 1, 1)]


def test_a_malformed_line_is_skipped_with_a_warning(fx, proj, capsys):
    result = ask.run(proj, "q", Script(tools(("tu_1", "describe", {})), submit()))
    with open(result["record"], "a") as f:
        f.write('{"type": "tool_call", "run_id": "cut off\n{"type": "api_call"}\nnot json\n')
    cli.main([*fx.args(), "ingest", "--json"])
    err = capsys.readouterr().err
    assert err.splitlines() == [f"echtpy: skipped 3 malformed line(s) in asks/{result['run_id']}.jsonl"]
    assert rows(fx, "SELECT status, tool_call_count FROM ask_runs") == [("answered", 2)]


@pytest.mark.parametrize("kind, field, value", [
    ("end", "evidence", "notalist"), ("end", "evidence", [1]), ("end", "duration_ms", "abc"),
    ("end", "answer", 5), ("end", "ended_at", 7),
    ("api_call", "latency_ms", "abc"), ("api_call", "iteration", "1"), ("api_call", "attempt", 2 ** 40),
    ("api_call", "usage", "none"), ("api_call", "usage", {"input_tokens": "many"}),
    ("api_call", "content", [{"type": "text", "text": 5}]), ("api_call", "content", "text"),
    ("api_call", "error", {"a": 1}),
    ("tool_call", "rows", "x"), ("tool_call", "rows", 2 ** 40), ("tool_call", "success", "maybe"),
    ("tool_call", "truncated", 1), ("tool_call", "output", ["a"]), ("tool_call", "tool_use_id", 9),
    ("tool_call", "name", 3), ("tool_call", "duration_ms", 1.5),
])
def test_a_line_with_a_value_of_the_wrong_type_is_skipped(fx, proj, capsys, kind, field, value):
    """Valid JSON that a table's column would refuse must not stop the ingest of everything."""
    result = ask.run(proj, "q", Script(tools(("tu_1", "describe", {})), submit()))
    lines = [json.loads(x) for x in open(result["record"])]
    before = len(lines)
    bad = dict(next(r for r in lines if r["type"] == kind), **{field: value})
    if kind == "tool_call":
        bad.setdefault("tool_use_id", "tu_bad")
        if field != "tool_use_id":
            bad["tool_use_id"] = "tu_bad"
    with open(result["record"], "a") as f:
        f.write(json.dumps(bad) + "\n")
    assert cli.main([*fx.args(), "ingest", "--json"]) in (None, 0)
    err = capsys.readouterr().err
    assert err.splitlines() == [f"echtpy: skipped 1 malformed line(s) in asks/{result['run_id']}.jsonl"]
    assert rows(fx, "SELECT status, tool_call_count FROM ask_runs") == [("answered", 2)]
    assert len(lines) == before


def test_a_run_line_with_no_run_id_is_no_run(fx, proj, capsys):
    path = fx.log / "asks" / "aaaaaaaaaaaa.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "run", "run_id": None, "question": "q", "started_at": "2026-12-10T10:00:00Z"})
                    + "\n" + json.dumps({"type": "run", "run_id": 7, "question": "q",
                                         "started_at": "2026-12-10T10:00:00Z"}) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    assert capsys.readouterr().err.splitlines() == ["echtpy: skipped asks/aaaaaaaaaaaa.jsonl: it has no run line"]
    assert rows(fx, "SELECT count(*) FROM ask_runs") == [(0,)]


def test_two_runs_may_reuse_a_tool_call_id(fx, proj, capsys):
    for _ in range(2):
        ask.run(proj, "q", Script(tools(("tu_1", "describe", {})), submit("tu_2", answer="a", evidence=[])))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    assert rows(fx, "SELECT count(*), count(DISTINCT id), count(DISTINCT tool_call_id) FROM ask_tool_calls") \
        == [(4, 4, 2)]
    assert rows(fx, "SELECT sum(tool_call_count) FROM ask_runs") == [(4,)]


def ask_digest(fx) -> dict:
    return {t: sorted(map(repr, rows(fx, f"SELECT * FROM {t}"))) for t in ASK_TABLES}


def test_ingest_twice_and_after_deleting_the_store(fx, proj, capsys):
    answered_run(proj)
    ask.run(proj, "q", Script(Response([Text("no idea")], stop_reason="end_turn")))
    ingest(fx, capsys)
    first = ask_digest(fx)
    assert len(first["ask_runs"]) == 2
    ingest(fx, capsys)
    assert ask_digest(fx) == first
    shutil.rmtree(fx.store)
    ingest(fx, capsys)
    assert ask_digest(fx) == first


def test_runs_change_neither_the_graph_nor_why(fx, proj, capsys):
    before = ingest(fx, capsys)
    targets = ["store module", "show total", "T", fixture.ERR_BLAMED, "store.py:2", fx.commits["C3"][:7]]

    def answers():
        out = {}
        for t in targets:
            for engine in ("cypher", "sql"):
                a = why.answer(proj, t, engine)
                del a["ms"], a["queries"]
                out[(t, engine)] = a
        return out

    old = answers()
    # The questions hold the text searched for; they must not become hits.
    answered_run(proj, question="where is the store module? show total")
    ask.run(proj, "add count T", Script(Response([Text("show total")], stop_reason="end_turn")))
    after = ingest(fx, capsys)
    assert after["tables"]["ask_runs"] == 2
    assert (after["nodes"], after["relationships"]) == (before["nodes"], before["relationships"])
    assert (after["nodes"], after["relationships"]) == (fixture.EXPECTED_NODES, fixture.EXPECTED_RELATIONSHIPS)
    assert answers() == old


def command_line(name: str) -> str | None:
    """The pinned command line's directory, from mise or PATH."""
    out = subprocess.run(["mise", "which", name], capture_output=True, text=True) if shutil.which("mise") else None
    exe = out.stdout.strip() if out and out.returncode == 0 else shutil.which(name)
    return os.path.dirname(exe) if exe else None


def test_replay_runs_the_same_query_again(fx, proj, capsys):
    duckdb_dir, relate_dir = command_line("duckdb"), command_line("relate")
    if duckdb_dir is None or relate_dir is None:
        pytest.skip("the duckdb or relate command line is not installed (mise or PATH)")
    env = {**os.environ, "PATH": os.pathsep.join([duckdb_dir, relate_dir, os.environ.get("PATH", "")])}
    version = subprocess.run(["relate", "--version"], env=env, capture_output=True, text=True).stdout.split()
    if version[1].lstrip("v") != links.importlib.metadata.version("relate-db"):
        pytest.skip(f"the relate command line is {version[1]}, not the pinned relate-db version")
    if not subprocess.run(["duckdb", "--version"], env=env, capture_output=True, text=True).stdout.startswith("v2."):
        pytest.skip("the duckdb command line is not DuckDB 2.x")
    answered_run(proj)
    ingest(fx, capsys)
    con = duckdb.connect()
    cwd = os.getcwd()
    os.chdir(fx.store.parent)
    try:
        con.execute((fx.store / "views.sql").read_text())
        replay = con.execute("SELECT tool_call_id, tool_name, success, query, command FROM replay "
                             "ORDER BY tool_call_id").fetchall()
        outputs = dict(con.execute("SELECT tool_call_id, output FROM ask_tool_calls").fetchall())
    finally:
        os.chdir(cwd)
    assert [r[:4] for r in replay] == [("tu_c", "cypher", True, CYPHER), ("tu_s", "sql", True, SQL)]
    for tcid, name, _, _, command in replay:
        assert command.startswith("relate query --database store/links.rl --read-only '" if name == "cypher"
                                  else "duckdb -init store/views.sql -c '")
        # Only the output format is added, so the rows can be compared as JSON.
        cmd = command.replace("--read-only", "--read-only --mode jsonl", 1) if name == "cypher" \
            else command.replace("duckdb", "duckdb -json", 1)
        out = subprocess.run(cmd, shell=True, cwd=fx.store.parent, env=env, capture_output=True, text=True,
                             check=True).stdout
        got = [json.loads(line) for line in out.splitlines()] if name == "cypher" else json.loads(out)
        assert got == [json.loads(line) for line in outputs[tcid].splitlines()]
        assert len(got) == (3 if name == "cypher" else 2)


def test_replay_keeps_the_query_unchanged(fx, proj, capsys):
    """Spaces and newlines inside string literals, and a -- comment, survive the command."""
    duckdb_dir, relate_dir = command_line("duckdb"), command_line("relate")
    if duckdb_dir is None or relate_dir is None:
        pytest.skip("the duckdb or relate command line is not installed (mise or PATH)")
    env = {**os.environ, "PATH": os.pathsep.join([duckdb_dir, relate_dir, os.environ.get("PATH", "")])}
    if not subprocess.run(["duckdb", "--version"], env=env, capture_output=True, text=True).stdout.startswith("v2."):
        pytest.skip("the duckdb command line is not DuckDB 2.x")
    queries = ["SELECT 'a  b' AS spaced, 'line1\nline2' AS nl, 'it''s' AS quote -- a comment\n, 2 AS b",
               "RETURN 'a  b' AS spaced, 'line1\nline2' AS nl // a comment\n, 2 AS b"]
    ask.run(proj, "q", Script(tools(("tu_s", "sql", {"query": queries[0]}), ("tu_c", "cypher", {"query": queries[1]})),
                              submit()))
    ingest(fx, capsys)
    con = duckdb.connect()
    cwd = os.getcwd()
    os.chdir(fx.store.parent)
    try:
        con.execute((fx.store / "views.sql").read_text())
        replay = con.execute("SELECT tool_call_id, tool_name, query, command FROM replay ORDER BY tool_call_id").fetchall()
        outputs = dict(con.execute("SELECT tool_call_id, output FROM ask_tool_calls").fetchall())
    finally:
        os.chdir(cwd)
    assert [r[2] for r in replay] == [queries[1], queries[0]]
    expected = {"spaced": "a  b", "nl": "line1\nline2", "b": 2}
    for tcid, name, _, command in replay:
        assert json.loads(outputs[tcid]) == expected | ({"quote": "it's"} if name == "sql" else {})
        cmd = command.replace("--read-only", "--read-only --mode jsonl", 1) if name == "cypher" \
            else command.replace("duckdb", "duckdb -json", 1)
        out = subprocess.run(cmd, shell=True, cwd=fx.store.parent, env=env, capture_output=True, text=True,
                             check=True).stdout
        got = [json.loads(line) for line in out.splitlines()] if name == "cypher" else json.loads(out)
        assert got == [json.loads(outputs[tcid])]


def test_replay_gives_no_command_for_a_refused_call(fx, proj, capsys, tmp_path):
    """The duckdb command line runs without the sql tool's fences, so only a query that passed
    them is printed ready to paste."""
    out = tmp_path / "out.csv"
    copy = f"COPY (SELECT 'x') TO '{out}'"
    ask.run(proj, "q", Script(tools(("tu_1", "sql", {"query": copy}),
                                    ("tu_2", "sql", {"query": f"SELECT 1 AS a; {copy}"}),
                                    ("tu_3", "cypher", {"query": "CREATE (:Commit {hash: 'x'})"}),
                                    ("tu_4", "sql", {"query": "SELECT 1 AS a"})),
                              submit()))
    ingest(fx, capsys)
    con = duckdb.connect()
    cwd = os.getcwd()
    os.chdir(fx.store.parent)
    try:
        con.execute((fx.store / "views.sql").read_text())
        replay = con.execute("SELECT tool_call_id, success, command IS NOT NULL FROM replay "
                             "ORDER BY tool_call_id").fetchall()
    finally:
        os.chdir(cwd)
    assert replay == [("tu_1", False, False), ("tu_2", False, False), ("tu_3", False, False), ("tu_4", True, True)]
    assert not out.exists()
