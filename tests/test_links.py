import os

import duckdb
import pytest
import relate

from echtpy import links, schema

SESSIONS = [
    ("sess-a", "2026-12-06 10:00:00", "2026-12-06 11:00:00", 2),
    ("sess-b", "2026-12-07 09:00:00", "2026-12-07 09:30:00", 1),
]
RUNS = [
    ("run-a0", "sess-a", None, "preamble", "2026-12-06 10:00:00", "setup"),
    ("run-a1", "sess-a", 1, "typed", "2026-12-06 10:01:00", "make an invoice page " + "x" * 300),
    ("run-a2", "sess-a", 2, "typed", "2026-12-06 10:20:00", "round totals per currency"),
    ("run-b1", "sess-b", 1, "typed", "2026-12-07 09:01:00", "fix the yen rounding"),
]
TOUCHES = [
    # The two edits are inserted out of time order, to check tool_calls is ordered by time.
    ("tc-3", "/w/app/invoice.py", "app/invoice.py", "edit", "run-a1", "2026-12-06 10:05:00"),
    ("tc-1", "/w/app/invoice.py", "app/invoice.py", "read", "run-a1", "2026-12-06 10:02:00"),
    ("tc-2", "/w/app/invoice.py", "app/invoice.py", "edit", "run-a1", "2026-12-06 10:03:00"),
    ("tc-4", "/w/app/money.py", "app/money.py", "write", "run-a2", "2026-12-06 10:21:00"),
    ("tc-5", "/outside/notes.md", None, "read", "run-a2", "2026-12-06 10:22:00"),
    ("tc-6", "/w/app/invoice.py", "app/invoice.py", "read", "run-b1", "2026-12-07 09:02:00"),
]
HASH_1 = "1" * 40
HASH_2 = "2" * 40
COMMITS = [
    (HASH_1, "2026-12-06 10:30:00", "add invoice page"),
    (HASH_2, "2026-12-07 09:10:00", "round totals per currency"),
]
COMMIT_FILES = [
    (HASH_1, "app/invoice.py", "A"), (HASH_1, "app/money.py", "A"),
    (HASH_2, "app/invoice.py", "M"), (HASH_2, "README.md", "M"),
]
COMMIT_SESSIONS = [
    (HASH_1, "sess-a", "printed_hash", "tc-9", "run-a2"),
    (HASH_2, "sess-b", "inside_commit_call", "tc-10", "run-b1"),
]
CONTINUES = [("sess-b", "sess-a", HASH_1)]
ERRORS = [
    ("err_00000000a1", "2026-12-06 12:00:00", "ZeroDivisionError", "division by zero",
     "app/invoice.py", 88, "total", HASH_1, False, HASH_1),
    ("err_00000000b2", "2026-12-06 12:05:00", "KeyError", "'JPY'",
     "app/rates.py", 12, "rate", None, True, None),
]


def write_tables(tables_dir, extra_sessions=(), failed_touches=()):
    tables_dir.mkdir(parents=True)
    con = duckdb.connect()
    for t in schema.TABLE_NAMES:
        # No primary key here, so a test can write a duplicate row for the graph to reject.
        cols = ", ".join(f'"{n}" {typ}' for n, typ in schema.TABLES[t]["columns"])
        con.execute(f"CREATE TABLE {t} ({cols})")
    con.executemany("INSERT INTO sessions (session_id, started_at, ended_at, n_prompts) VALUES (?, ?, ?, ?)",
                    [*SESSIONS, *extra_sessions])
    con.executemany("""INSERT INTO agent_runs (run_id, session_id, prompt_index, prompt_kind, started_at, prompt)
                       VALUES (?, ?, ?, ?, ?, ?)""", RUNS)
    con.executemany("""INSERT INTO file_touches (tool_call_id, file_path, rel_path, kind, run_id, started_at)
                       VALUES (?, ?, ?, ?, ?, ?)""", TOUCHES)
    if failed_touches:
        con.executemany("""INSERT INTO file_touches (tool_call_id, file_path, rel_path, kind, run_id, started_at,
                           success) VALUES (?, ?, ?, ?, ?, ?, false)""", failed_touches)
    con.executemany("""INSERT INTO commits (hash, short, committed_at, subject)
                       VALUES (?, left(?, 7), ?, ?)""", [(h, h, at, s) for h, at, s in COMMITS])
    con.executemany("INSERT INTO commit_files (hash, file, status) VALUES (?, ?, ?)", COMMIT_FILES)
    con.executemany("INSERT INTO commit_sessions VALUES (?, ?, ?, ?, ?)", COMMIT_SESSIONS)
    con.executemany("INSERT INTO session_continues VALUES (?, ?, ?)", CONTINUES)
    con.executemany("""INSERT INTO errors (error_id, occurred_at, exc_type, message, file, line, function,
                                          git_sha, dirty, blame_commit) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    ERRORS)
    for t in schema.TABLE_NAMES:
        con.execute(f"COPY {t} TO '{tables_dir / t}.parquet' (FORMAT parquet)")
    con.close()


def ms(ts):
    return duckdb.connect().execute(f"SELECT epoch_ms(TIMESTAMP '{ts}')").fetchone()[0]


def query(path, cypher, params=None):
    g = relate.connect(str(path), read_only=True)
    try:
        return [r.data() for r in g.execute(cypher, params or {})]
    finally:
        g.close()


@pytest.fixture
def built(tmp_path):
    write_tables(tmp_path / "tables")
    out = tmp_path / "out" / "links.rl"
    out.parent.mkdir()
    result = links.build(tmp_path / "tables", out)
    return out, result


def test_counts(built):
    out, (nodes, rels, _) = built
    expected_nodes = {"Commit": 2, "Error": 2, "File": 4, "Run": 4, "Session": 2}
    expected_rels = {"AT": 2, "BLAMES": 1, "CHANGED": 4, "CONTINUES": 1, "EDITED": 2,
                     "HAS_RUN": 4, "MADE": 2, "READ": 2}
    assert nodes == expected_nodes
    assert rels == expected_rels
    for label, n in expected_nodes.items():
        assert query(out, f"MATCH (n:{label}) RETURN count(n) AS c") == [{"c": n}]
    for rel, n in expected_rels.items():
        assert query(out, f"MATCH ()-[r:{rel}]->() RETURN count(r) AS c") == [{"c": n}]


def test_only_the_file_is_left(built):
    out, (_, _, compacted) = built
    assert os.listdir(out.parent) == ["links.rl"]
    assert compacted == (links.relate_cli() is not None)


def test_node_properties(built):
    out, _ = built
    assert query(out, "MATCH (s:Session {id: 'sess-a'}) RETURN properties(s) AS p")[0]["p"] == {
        "id": "sess-a", "started_ms": ms("2026-12-06 10:00:00"), "ended_ms": ms("2026-12-06 11:00:00"),
        "date": "2026-12-06", "prompts": 2}
    run = query(out, "MATCH (r:Run {id: 'run-a1'}) RETURN properties(r) AS p")[0]["p"]
    assert run == {"id": "run-a1", "session_id": "sess-a", "index": 1, "kind": "typed",
                   "ms": ms("2026-12-06 10:01:00"), "prompt": RUNS[1][5][:200]}
    assert query(out, "MATCH (r:Run {id: 'run-a0'}) RETURN r.index AS i, r.kind AS k") == [
        {"i": None, "k": "preamble"}]
    assert query(out, "MATCH (f:File) RETURN f.path AS p ORDER BY p") == [
        {"p": p} for p in ["README.md", "app/invoice.py", "app/money.py", "app/rates.py"]]
    assert query(out, f"MATCH (c:Commit {{hash: '{HASH_2}'}}) RETURN properties(c) AS p")[0]["p"] == {
        "hash": HASH_2, "short": HASH_2[:7], "ms": ms("2026-12-07 09:10:00"),
        "subject": "round totals per currency"}
    assert query(out, "MATCH (e:Error {id: 'err_00000000a1'}) RETURN properties(e) AS p")[0]["p"] == {
        "id": "err_00000000a1", "ms": ms("2026-12-06 12:00:00"), "type": "ZeroDivisionError",
        "message": "division by zero", "sha": HASH_1, "dirty": False}


def test_read_and_edited_aggregate(built):
    out, _ = built
    assert query(out, """MATCH (:Run {id: 'run-a1'})-[e:EDITED]->(:File {path: 'app/invoice.py'})
                         RETURN e.n AS n, e.first_ms AS f, e.last_ms AS l, e.tool_calls AS t""") == [
        {"n": 2, "f": ms("2026-12-06 10:03:00"), "l": ms("2026-12-06 10:05:00"), "t": ["tc-2", "tc-3"]}]
    assert query(out, """MATCH (:Run {id: 'run-a1'})-[e:READ]->(:File {path: 'app/invoice.py'})
                         RETURN e.n AS n, e.tool_calls AS t""") == [{"n": 1, "t": ["tc-1"]}]
    # A write counts as an edit.
    assert query(out, "MATCH (:Run {id: 'run-a2'})-[e:EDITED]->(f:File) RETURN f.path AS p, e.n AS n") == [
        {"p": "app/money.py", "n": 1}]
    # The touch outside the repo makes neither a relationship nor a node.
    assert query(out, "MATCH (:Run {id: 'run-a2'})-[:READ]->(f) RETURN count(f) AS c") == [{"c": 0}]
    assert query(out, "MATCH (f:File) WHERE f.path CONTAINS 'notes' RETURN count(f) AS c") == [{"c": 0}]


def test_failed_read_makes_no_read(tmp_path):
    # A read call that failed saw nothing, so like a failed edit it makes no link.
    write_tables(tmp_path / "tables", failed_touches=[
        ("tc-7", "/w/app/money.py", "app/money.py", "read", "run-b1", "2026-12-07 09:03:00")])
    links.build(tmp_path / "tables", tmp_path / "links.rl")
    assert query(tmp_path / "links.rl", """MATCH (:Run {id: 'run-b1'})-[e:READ]->(f:File)
                                           RETURN f.path AS p, e.tool_calls AS t""") == [
        {"p": "app/invoice.py", "t": ["tc-6"]}]


def test_commit_relationships(built):
    out, _ = built
    assert query(out, f"""MATCH (:Commit {{hash: '{HASH_2}'}})-[r:CHANGED]->(f:File)
                          RETURN f.path AS p, r.status AS s ORDER BY p""") == [
        {"p": "README.md", "s": "M"}, {"p": "app/invoice.py", "s": "M"}]
    assert query(out, """MATCH (s:Session)-[m:MADE]->(c:Commit) RETURN s.id AS s, c.short AS c,
                         m.rule AS rule, m.run_id AS run, m.tool_call_id AS tc ORDER BY s""") == [
        {"s": "sess-a", "c": HASH_1[:7], "rule": "printed_hash", "run": "run-a2", "tc": "tc-9"},
        {"s": "sess-b", "c": HASH_2[:7], "rule": "inside_commit_call", "run": "run-b1", "tc": "tc-10"}]
    assert query(out, "MATCH (a:Session)-[c:CONTINUES]->(b:Session) RETURN a.id AS a, b.id AS b, c.via AS v") == [
        {"a": "sess-b", "b": "sess-a", "v": HASH_1}]


def test_error_relationships(built):
    out, _ = built
    assert query(out, """MATCH (e:Error)-[a:AT]->(f:File) RETURN e.id AS e, f.path AS p,
                         a.line AS line, a.function AS fn ORDER BY e""") == [
        {"e": "err_00000000a1", "p": "app/invoice.py", "line": 88, "fn": "total"},
        {"e": "err_00000000b2", "p": "app/rates.py", "line": 12, "fn": "rate"}]
    assert query(out, "MATCH (e:Error)-[:BLAMES]->(c:Commit) RETURN e.id AS e, c.hash AS c") == [
        {"e": "err_00000000a1", "c": HASH_1}]


def test_error_to_prompts(built):
    out, _ = built
    rows = query(out, """MATCH (e:Error {id: $id})-[:BLAMES]->(c:Commit)<-[:MADE]-(s:Session)-[:HAS_RUN]->(r:Run)
                         RETURN r.id AS run ORDER BY r.ms""", {"id": "err_00000000a1"})
    assert rows == [{"run": "run-a0"}, {"run": "run-a1"}, {"run": "run-a2"}]


def test_constraints(built, tmp_path):
    out, _ = built
    assert len(query(out, "SHOW CONSTRAINTS")) == 8
    write_tables(tmp_path / "dup", extra_sessions=[SESSIONS[0]])
    with pytest.raises(relate.Error):
        links.build(tmp_path / "dup", tmp_path / "dup.rl")


def test_empty_tables(tmp_path):
    tables = tmp_path / "tables"
    tables.mkdir()
    con = duckdb.connect()
    for t in schema.TABLE_NAMES:
        con.execute(schema.ddl(t))
        con.execute(f"COPY {t} TO '{tables / t}.parquet' (FORMAT parquet)")
    nodes, rels, _ = links.build(tables, tmp_path / "links.rl")
    assert (nodes, rels) == ({}, {})
    assert query(tmp_path / "links.rl", "MATCH (n) RETURN count(n) AS c") == [{"c": 0}]
    assert len(query(tmp_path / "links.rl", "SHOW CONSTRAINTS")) == 8
