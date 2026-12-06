"""The staging database a build fills, and the publish step that swaps it in.

A build lives aside in <store>/.build-<pid>/ and is renamed into place file by
file, so readers of the old Parquet files and links file are never blocked and
a crash before publish leaves the old store whole.
"""
import os
import shlex
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path

import duckdb
import pyarrow as pa

from echtpy import schema

BUILD_PREFIX = ".build-"
BUILD_MARKER = ".echtpy-build"


def remove_stale_builds(store: Path) -> None:
    """Remove build directories left by an ingest that did not finish; the caller holds the store's lock."""
    if not store.is_dir():
        return
    for d in store.glob(BUILD_PREFIX + "*"):
        # Only remove directories marked as echtpy builds: a shared custom store may hold other .build-* entries.
        if d.is_dir() and not d.is_symlink() and (d / BUILD_MARKER).is_file():
            shutil.rmtree(d, ignore_errors=True)


def new_build(store: Path) -> Path:
    """Make an empty build directory for this process, with tables/ inside."""
    store.mkdir(parents=True, exist_ok=True)
    build = Path(tempfile.mkdtemp(prefix=f"{BUILD_PREFIX}{os.getpid()}-", dir=store))
    (build / BUILD_MARKER).write_text("echtpy\n", encoding="utf-8")
    (build / "tables").mkdir()
    return build


def open_staging(build: Path) -> duckdb.DuckDBPyConnection:
    """Open the staging database in the build directory with every table created empty."""
    # Many small inserts are Python-bound, so extra threads bought no speed, only memory:
    # on a 6 GB history one thread cut the peak from 1.30 GB to 1.03 GB at the same time.
    # A memory_limit is not set: DuckDB fails with it rather than spill these inserts.
    con = duckdb.connect(str(build / "staging.duckdb"), config={"threads": 1})
    for t in schema.TABLE_NAMES:
        con.execute(schema.ddl(t))
    return con


def upsert(con: duckdb.DuckDBPyConnection, table: str, rows: Iterable[dict]) -> int:
    """Insert or replace rows (dicts keyed by column name) through Arrow. Returns rows sent."""
    cols = schema.columns(table)
    batch = [{c: r.get(c) for c in cols} for r in rows]
    if not batch:
        return 0
    name = f"_upsert_{table}"
    con.register(name, pa.Table.from_pylist(batch))
    try:
        quoted = ", ".join(f'"{c}"' for c in cols)
        con.execute(f"INSERT OR REPLACE INTO {table} ({quoted}) SELECT {quoted} FROM {name}")
    finally:
        con.unregister(name)
    return len(batch)


def literal(s: str) -> str:
    """s as a SQL string literal, so a path with an apostrophe in it still parses."""
    return "'" + s.replace("'", "''") + "'"


def write_tables(con: duckdb.DuckDBPyConnection, build: Path) -> dict[str, int]:
    """Write one Parquet file per table, sorted by primary key, and return row counts."""
    counts = {}
    for t in schema.TABLE_NAMES:
        order = ", ".join(f'"{c}"' for c in schema.key(t))
        path = literal(str(build / "tables" / f"{t}.parquet"))
        con.execute(f"COPY (SELECT * FROM {t} ORDER BY {order}) TO {path} "
                    "(FORMAT parquet, COMPRESSION zstd)")
        counts[t] = con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
    return counts


def _shell_quoted(sql: str) -> str:
    """SQL for shlex.quote of the string sql evaluates to: always single quotes."""
    return f"'''' || replace({sql}, '''', '''\"''\"''') || ''''"


def replay_sql(store: Path) -> str:
    """One row per sql or cypher call of echtpy ask, with the command that runs its query again
    from the store's parent directory, in the form why.render_queries prints. A call that did
    not succeed has no command: the fences may have refused it, and the duckdb command line
    runs without them."""
    # The query goes unchanged: squeezing it to one line would change its string literals and
    # end a -- comment early, and a single-quoted shell string holds newlines anyway.
    query = "tool_input->>'query'"
    duckdb_cmd = literal(f"duckdb -init {shlex.quote(f'{store.name}/views.sql')} -c ")
    relate_cmd = literal(f"relate query --database {shlex.quote(f'{store.name}/links.rl')} --read-only ")
    return f"""SELECT run_id, iteration, tool_call_id, tool_name, success, tool_input->>'query' AS query,
  CASE WHEN success THEN CASE tool_name WHEN 'sql' THEN {duckdb_cmd} ELSE {relate_cmd} END
    || {_shell_quoted(query)} END AS command
FROM ask_tool_calls WHERE tool_name IN ('sql', 'cypher')"""


def views_sql(store: Path) -> str:
    """One view per table plus file_choices and replay, with paths relative to the store's parent
    directory."""
    lines = []
    for t in schema.TABLE_NAMES:
        path = literal(f"{store.name}/tables/{t}.parquet")
        lines.append(f"CREATE OR REPLACE VIEW {t} AS SELECT * FROM {path};")
    lines.append(f"CREATE OR REPLACE VIEW file_choices AS {schema.FILE_CHOICES_SQL.strip()};")
    lines.append(f"CREATE OR REPLACE VIEW replay AS {replay_sql(store)};")
    return "\n".join(lines) + "\n"


def publish(build: Path, store: Path) -> None:
    """Rename the build's Parquet files and links file over the store's, then drop the build."""
    tables = store / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    for t in schema.TABLE_NAMES:
        os.replace(build / "tables" / f"{t}.parquet", tables / f"{t}.parquet")
    os.replace(build / "links.rl", store / "links.rl")
    tmp = build / "views.sql"
    tmp.write_text(views_sql(store))
    os.replace(tmp, store / "views.sql")
    shutil.rmtree(build)
