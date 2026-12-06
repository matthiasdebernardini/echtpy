"""Step 1's check: ingest the invented project end to end through the command line."""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time

import duckdb
import pytest
import relate

import fixture
from echtpy import cli, schema


@pytest.fixture
def fx(tmp_path, monkeypatch):
    # No real Claude Code history may be read: every path is given, and the default points nowhere.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    return fixture.build(tmp_path)


def ingest(fx, capsys) -> dict:
    cli.main([*fx.args(), "ingest", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"tables", "nodes", "relationships", "seconds"}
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


def cypher(fx, query: str, params: dict | None = None) -> list[dict]:
    g = relate.connect(str(fx.store / "links.rl"), read_only=True)
    try:
        return [dict(r) for r in g.execute(query, params or {})]
    finally:
        g.close()


def _digest(items) -> str:
    """Order-independent: each item is serialised, the lines sorted, then hashed."""
    lines = sorted(json.dumps(i, sort_keys=True, default=str) for i in items)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def digests(fx) -> dict[str, str]:
    out = {t: _digest(map(list, rows(fx, f"SELECT * FROM {t}"))) for t in schema.TABLE_NAMES}
    out["nodes"] = _digest(cypher(fx, "MATCH (n) RETURN labels(n) AS l, properties(n) AS p"))
    out["relationships"] = _digest(cypher(
        fx, "MATCH (a)-[r]->(b) RETURN properties(a) AS a, type(r) AS t, properties(r) AS p, properties(b) AS b"))
    return out


def raw_snapshot(fx) -> dict:
    """Every byte of the raw inputs that ingest may read and must never change."""
    def tree(root):
        return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(root.rglob("*")) if p.is_file() and ".git" not in p.relative_to(root).parts}

    def git(*args):
        return subprocess.run(["git", *args], cwd=fx.repo, capture_output=True, text=True, check=True).stdout
    return {"transcripts": tree(fx.transcripts), "log": tree(fx.log), "work_tree": tree(fx.repo),
            "status": git("status", "--porcelain", "--ignored"), "head": git("rev-parse", "HEAD"),
            "refs": git("for-each-ref")}


def test_counts_and_links(fx, capsys):
    out = ingest(fx, capsys)
    assert out["tables"] == fx.tables
    assert out["nodes"] == fx.nodes
    assert out["relationships"] == fx.relationships
    for t, n in fx.tables.items():
        assert rows(fx, f"SELECT count(*) FROM {t}")[0][0] == n, t

    # The neighbour project left nothing behind.
    assert not rows(fx, f"SELECT * FROM sessions WHERE session_id = '{fixture.S4}'")
    assert rows(fx, "SELECT session_id, cwd FROM sessions ORDER BY 1") == [
        (fixture.S1, fixture.RECORDED_ROOT), (fixture.S2, f"{fixture.RECORDED_ROOT}/web"),
        (fixture.S3, fixture.RECORDED_ROOT)]

    made = {r["hash"]: (r["sid"], r["rule"], r["tool"], r["run"]) for r in cypher(
        fx, "MATCH (s:Session)-[m:MADE]->(c:Commit) "
            "RETURN c.hash AS hash, s.id AS sid, m.rule AS rule, m.tool_call_id AS tool, m.run_id AS run")}
    assert made == fx.made()
    unmade = cypher(fx, "MATCH (c:Commit) WHERE NOT EXISTS { MATCH (:Session)-[:MADE]->(c) } "
                        "RETURN c.hash AS h ORDER BY h")
    assert {r["h"] for r in unmade} == {fx.commits["C1"], fx.commits["C5"]}

    assert cypher(fx, "MATCH (s:Session)-[r:CONTINUES]->(e:Session) RETURN s.id AS s, e.id AS e, r.via AS via") == [
        {"s": fixture.S2, "e": fixture.S1, "via": fx.commits["C3"]}]

    at = {r["id"]: (r["path"], r["line"], r["fn"]) for r in cypher(
        fx, "MATCH (e:Error)-[a:AT]->(f:File) RETURN e.id AS id, f.path AS path, a.line AS line, a.function AS fn")}
    assert at == {fixture.ERR_BLAMED: ("store.py", 2, "total"), fixture.ERR_UNKNOWN: ("app.py", 7, "main")}
    assert cypher(fx, "MATCH (e:Error)-[:BLAMES]->(c:Commit) RETURN e.id AS e, c.hash AS c") == [
        {"e": fixture.ERR_BLAMED, "c": fx.commits["C2"]}]
    assert rows(fx, "SELECT error_id, git_sha, dirty, blame_commit FROM errors ORDER BY 1") == [
        (fixture.ERR_BLAMED, fx.commits["C4"], False, fx.commits["C2"]),
        (fixture.ERR_UNKNOWN, fixture.UNKNOWN_SHA, True, None)]

    # From the error back to the prompt that wrote the failing line.
    path = cypher(fx, """
        MATCH (e:Error {id: $id})-[:BLAMES]->(c:Commit)<-[m:MADE]-(s:Session)-[:HAS_RUN]->(r:Run)
        WHERE r.id = m.run_id
        RETURN c.subject AS subject, s.id AS session, r.index AS ix, r.prompt AS prompt""",
                  {"id": fixture.ERR_BLAMED})
    assert path == [{"subject": "add store", "session": fixture.S1, "ix": 1,
                     "prompt": "add a store module with a total function"}]


def test_second_ingest_and_rebuild_from_raw(fx, capsys):
    raw = raw_snapshot(fx)
    first = ingest(fx, capsys)
    first_digests = digests(fx)

    assert ingest(fx, capsys) == first
    assert digests(fx) == first_digests

    shutil.rmtree(fx.store)
    assert ingest(fx, capsys) == first
    assert digests(fx) == first_digests

    assert raw_snapshot(fx) == raw


def test_open_readers_do_not_block_ingest(fx, capsys):
    first = ingest(fx, capsys)
    handles = [open(p, "rb") for p in sorted((fx.store / "tables").glob("*.parquet"))]
    handles.append(open(fx.store / "links.rl", "rb"))
    con = duckdb.connect()
    con.execute(f"CREATE VIEW commits AS SELECT * FROM '{fx.store / 'tables' / 'commits.parquet'}'")
    g = relate.connect(str(fx.store / "links.rl"), read_only=True)
    try:
        assert ingest(fx, capsys) == first
        # The readers still answer after their files were replaced underneath them.
        assert list(g.execute("MATCH (c:Commit) RETURN count(c) AS n"))[0]["n"] == fx.nodes["Commit"]
        assert con.execute("SELECT count(*) FROM commits").fetchone()[0] == fx.tables["commits"]
    finally:
        g.close()
        con.close()
        for h in handles:
            h.close()
    assert not list(fx.store.glob(".build-*"))
    assert sorted(p.name for p in fx.store.iterdir()) == ["links.rl", "tables", "views.sql"]


def test_a_second_ingest_waits_for_the_first(fx, capsys):
    first = ingest(fx, capsys)
    # The test plays the first ingest by holding the store's lock. Each os.open is its own
    # open file description, so flock blocks the thread below as it would another process.
    fd = os.open(fx.store, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    result = []

    def second():
        try:
            cli.main([*fx.args(), "ingest", "--json"])
            result.append("ok")
        except BaseException as e:
            result.append(e)

    thread = threading.Thread(target=second)
    thread.start()
    try:
        time.sleep(0.3)
        assert thread.is_alive()
        assert not list(fx.store.glob(".build-*"))
    finally:
        os.close(fd)
        thread.join(timeout=30)
    assert not thread.is_alive()
    assert result == ["ok"]
    assert sorted(p.name for p in fx.store.iterdir()) == ["links.rl", "tables", "views.sql"]
    out = json.loads(capsys.readouterr().out)
    del out["seconds"]
    assert out == first


def test_command_line_output(fx):
    text = subprocess.run(["echtpy", *fx.args(), "ingest"], capture_output=True, text=True, check=True).stdout
    lines = text.splitlines()
    for t, n in fx.tables.items():
        assert any(line.split() == [t, str(n)] for line in lines), t
    assert any(line.startswith("nodes: ") and "Session=3" in line for line in lines)
    assert any(line.startswith("relationships: ") and "MADE=3" in line for line in lines)
    assert any(line.startswith("seconds: ") and "total=" in line for line in lines)

    out = json.loads(subprocess.run(["echtpy", *fx.args(), "ingest", "--json"],
                                    capture_output=True, text=True, check=True).stdout)
    assert out["tables"] == fx.tables
    assert out["nodes"] == fx.nodes
    assert out["relationships"] == fx.relationships
    assert {"transcripts", "git", "errors", "links", "publish", "total"} <= set(out["seconds"])


def test_log_records_are_counted_and_a_rebuild_adds_none(fx, capsys):
    fixture.add_logs(fx)
    first = ingest(fx, capsys)
    assert first["tables"] == fx.tables | {"logs": 7}
    # Log records are a table only: the graph is what it is without them.
    assert (first["nodes"], first["relationships"]) == (fx.nodes, fx.relationships)
    c = fx.commits
    assert rows(fx, "SELECT log_id, blame_commit FROM logs ORDER BY 1") == [
        (fixture.LOG_MAIN, c["C3"]), (fixture.LOG_TOTAL, c["C2"]), (fixture.LOG_TOTAL_AGAIN, c["C2"]),
        (fixture.LOG_AFTER, c["C4"]), (fixture.LOG_CHILD, c["C4"]), (fixture.LOG_LATER, c["C3"]),
        (fixture.LOG_NO_FILE, None)]
    assert rows(fx, "SELECT error_id, launch_id, pid, seq FROM errors ORDER BY 1") == [
        (fixture.ERR_BLAMED, fixture.LAUNCH_A, fixture.PID_A, 10), (fixture.ERR_UNKNOWN, None, None, None)]
    # Before the error: the same launch and process, a smaller seq.
    assert [r[0] for r in rows(fx, f"""SELECT l.log_id FROM logs l JOIN errors e USING (launch_id, pid)
                                     WHERE e.error_id = '{fixture.ERR_BLAMED}' AND l.seq < e.seq
                                     ORDER BY l.seq DESC""")] == fixture.LOGS_BEFORE_BLAMED
    before = digests(fx)
    assert ingest(fx, capsys) == first
    assert digests(fx) == before
    shutil.rmtree(fx.store)
    assert ingest(fx, capsys) == first
    assert digests(fx) == before
