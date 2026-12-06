"""The Relate links file, built from a directory of Parquet tables."""
import importlib.metadata
import shutil
import subprocess
from pathlib import Path

import duckdb
import relate

from echtpy import store

CONSTRAINTS = [
    "CREATE CONSTRAINT session_id FOR (n:Session) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT run_id FOR (n:Run) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT file_path FOR (n:File) REQUIRE n.path IS UNIQUE",
    "CREATE CONSTRAINT commit_hash FOR (n:Commit) REQUIRE n.hash IS UNIQUE",
    "CREATE CONSTRAINT error_id FOR (n:Error) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT meeting_id FOR (n:Meeting) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT segment_id FOR (n:Segment) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT task_id FOR (n:Task) REQUIRE n.id IS UNIQUE",
]

# Each step is (DuckDB query over the Parquet views, Cypher that consumes its rows as $rows).
# Nodes come first so the relationship steps can MATCH them.
STEPS = [
    ("""SELECT session_id AS id, epoch_ms(started_at) AS started_ms, epoch_ms(ended_at) AS ended_ms,
               strftime(started_at, '%Y-%m-%d') AS date, n_prompts AS prompts FROM sessions""",
     """UNWIND $rows AS r CREATE (:Session {id: r.id, started_ms: r.started_ms, ended_ms: r.ended_ms,
                                            date: r.date, prompts: r.prompts})"""),
    ("""SELECT run_id AS id, session_id, prompt_index AS ix, prompt_kind AS kind,
               epoch_ms(started_at) AS ms, left(prompt, 200) AS prompt FROM agent_runs""",
     """UNWIND $rows AS r CREATE (:Run {id: r.id, session_id: r.session_id, index: r.ix, kind: r.kind,
                                        ms: r.ms, prompt: r.prompt})"""),
    ("""SELECT rel_path AS path FROM file_touches WHERE rel_path IS NOT NULL
        UNION SELECT file FROM commit_files
        UNION SELECT file FROM errors WHERE file IS NOT NULL""",
     "UNWIND $rows AS r CREATE (:File {path: r.path})"),
    ("SELECT hash, short, epoch_ms(committed_at) AS ms, subject FROM commits",
     "UNWIND $rows AS r CREATE (:Commit {hash: r.hash, short: r.short, ms: r.ms, subject: r.subject})"),
    ("""SELECT error_id AS id, epoch_ms(occurred_at) AS ms, exc_type AS type, message,
               git_sha AS sha, dirty, source_line FROM errors""",
     """UNWIND $rows AS r CREATE (:Error {id: r.id, ms: r.ms, type: r.type, message: r.message,
                                          sha: r.sha, dirty: r.dirty, source_line: r.source_line})"""),
    ("SELECT meeting_id AS id, title, epoch_ms(started_at) AS ms FROM meetings",
     "UNWIND $rows AS r CREATE (:Meeting {id: r.id, title: r.title, ms: r.ms})"),
    ("SELECT segment_id AS id, idx, speaker, start_s, text FROM segments",
     """UNWIND $rows AS r CREATE (:Segment {id: r.id, idx: r.idx, speaker: r.speaker, start_s: r.start_s,
                                            text: r.text})"""),
    ("SELECT task_id AS id, title, epoch_ms(created_at) AS ms FROM tasks",
     "UNWIND $rows AS r CREATE (:Task {id: r.id, title: r.title, ms: r.ms})"),
    ("SELECT session_id AS sid, run_id AS rid FROM agent_runs",
     """UNWIND $rows AS r MATCH (s:Session {id: r.sid}), (u:Run {id: r.rid})
        CREATE (s)-[:HAS_RUN]->(u)"""),
    ("""SELECT run_id AS rid, rel_path AS path, count(*) AS n,
               epoch_ms(min(started_at)) AS first_ms, epoch_ms(max(started_at)) AS last_ms,
               list(tool_call_id ORDER BY started_at, tool_call_id) AS tool_calls
        FROM file_touches WHERE rel_path IS NOT NULL AND kind = 'read' AND success IS NOT FALSE GROUP BY ALL""",
     """UNWIND $rows AS r MATCH (u:Run {id: r.rid}), (f:File {path: r.path})
        CREATE (u)-[:READ {n: r.n, first_ms: r.first_ms, last_ms: r.last_ms, tool_calls: r.tool_calls}]->(f)"""),
    ("""SELECT run_id AS rid, rel_path AS path, count(*) AS n,
               epoch_ms(min(started_at)) AS first_ms, epoch_ms(max(started_at)) AS last_ms,
               list(tool_call_id ORDER BY started_at, tool_call_id) AS tool_calls
        FROM file_touches WHERE rel_path IS NOT NULL AND kind IN ('edit', 'write') AND success IS NOT FALSE
        GROUP BY ALL""",
     """UNWIND $rows AS r MATCH (u:Run {id: r.rid}), (f:File {path: r.path})
        CREATE (u)-[:EDITED {n: r.n, first_ms: r.first_ms, last_ms: r.last_ms, tool_calls: r.tool_calls}]->(f)"""),
    ("SELECT hash, file AS path, status FROM commit_files",
     """UNWIND $rows AS r MATCH (c:Commit {hash: r.hash}), (f:File {path: r.path})
        CREATE (c)-[:CHANGED {status: r.status}]->(f)"""),
    ("SELECT hash, session_id AS sid, rule, run_id, tool_call_id FROM commit_sessions",
     """UNWIND $rows AS r MATCH (s:Session {id: r.sid}), (c:Commit {hash: r.hash})
        CREATE (s)-[:MADE {rule: r.rule, run_id: r.run_id, tool_call_id: r.tool_call_id}]->(c)"""),
    ("SELECT session_id AS sid, earlier_session_id AS eid, via_commit AS via FROM session_continues",
     """UNWIND $rows AS r MATCH (s:Session {id: r.sid}), (e:Session {id: r.eid})
        CREATE (s)-[:CONTINUES {via: r.via}]->(e)"""),
    ("SELECT error_id AS id, file AS path, line, function FROM errors WHERE file IS NOT NULL",
     """UNWIND $rows AS r MATCH (e:Error {id: r.id}), (f:File {path: r.path})
        CREATE (e)-[:AT {line: r.line, function: r.function}]->(f)"""),
    ("SELECT error_id AS id, blame_commit AS hash FROM errors WHERE blame_commit IS NOT NULL",
     """UNWIND $rows AS r MATCH (e:Error {id: r.id}), (c:Commit {hash: r.hash})
        CREATE (e)-[:BLAMES]->(c)"""),
    ("SELECT meeting_id AS mid, segment_id AS sid FROM segments",
     """UNWIND $rows AS r MATCH (m:Meeting {id: r.mid}), (s:Segment {id: r.sid})
        CREATE (m)-[:SAID]->(s)"""),
    ("SELECT task_id AS tid, segment_id AS sid FROM tasks",
     """UNWIND $rows AS r MATCH (t:Task {id: r.tid}), (s:Segment {id: r.sid})
        CREATE (t)-[:FROM]->(s)"""),
    ("SELECT task_id AS tid, ref AS rid FROM task_refs WHERE kind = 'run'",
     """UNWIND $rows AS r MATCH (u:Run {id: r.rid}), (t:Task {id: r.tid})
        CREATE (u)-[:CITES]->(t)"""),
    ("SELECT task_id AS tid, ref AS hash FROM task_refs WHERE kind = 'commit'",
     """UNWIND $rows AS r MATCH (c:Commit {hash: r.hash}), (t:Task {id: r.tid})
        CREATE (c)-[:FOR]->(t)"""),
]

TABLES = ["sessions", "agent_runs", "file_touches", "commits", "commit_files",
          "commit_sessions", "session_continues", "errors", "meetings", "segments", "tasks", "task_refs"]


def relate_cli() -> str | None:
    """The relate command line, if it is on PATH and matches the Python package's version."""
    exe = shutil.which("relate")
    if exe is None:
        return None
    out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
    want = importlib.metadata.version("relate-db")
    return exe if out.split() and out.split()[1].lstrip("v") == want else None


def counts(g) -> tuple[dict[str, int], dict[str, int]]:
    nodes = {r["l"]: r["c"] for r in g.execute("MATCH (n) UNWIND labels(n) AS l RETURN l, count(*) AS c")}
    rels = {r["t"]: r["c"] for r in g.execute("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c")}
    return dict(sorted(nodes.items())), dict(sorted(rels.items()))


def write(tables_dir: Path, path: Path) -> None:
    con = duckdb.connect()
    for t in TABLES:
        parquet = store.literal(str(tables_dir / f"{t}.parquet"))
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet({parquet})")
    g = relate.connect(str(path))
    try:
        for stmt in CONSTRAINTS:
            g.execute(stmt)
        g.autocommit = False
        for sql, cypher in STEPS:
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if rows:
                g.execute(cypher, {"rows": rows})
        g.commit()
    finally:
        g.close()
        con.close()


def build(tables_dir: Path, out_path: Path) -> tuple[dict[str, int], dict[str, int], bool]:
    """Write a new Relate single file at out_path from the Parquet files in tables_dir.

    out_path must not exist yet; ingest renames it into place after. Returns the node
    counts by label, the relationship counts by type, and whether the file was compacted.
    """
    exe = relate_cli()
    if exe is None:
        write(tables_dir, out_path)
    else:
        # Relate cannot checkpoint from Python, so the file as written keeps its whole
        # WAL; a clone to the Parquet snapshot codec is several times smaller.
        raw = out_path.with_name(out_path.stem + ".raw.rl")
        raw.unlink(missing_ok=True)
        write(tables_dir, raw)
        subprocess.run([exe, "clone", "--to-snapshot-format", "parquet", str(raw), str(out_path)],
                       check=True, capture_output=True)
        raw.unlink()
    g = relate.connect(str(out_path), read_only=True)
    try:
        nodes, rels = counts(g)
    finally:
        g.close()
    return nodes, rels, exe is not None
