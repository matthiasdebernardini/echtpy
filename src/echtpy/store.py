"""The staging database a build fills, and the publish step that swaps it in.

A build lives aside in <store>/.build-<pid>/ and is renamed into place file by
file, so readers of the old Parquet files and links file are never blocked and
a crash before publish leaves the old store whole.
"""
import os
import shutil
from collections.abc import Iterable
from pathlib import Path

import duckdb
import pyarrow as pa

from echtpy import schema

BUILD_PREFIX = ".build-"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def remove_stale_builds(store: Path) -> None:
    """Remove build directories whose process is gone; a live one may be another ingest."""
    if not store.is_dir():
        return
    for d in store.glob(BUILD_PREFIX + "*"):
        pid = d.name[len(BUILD_PREFIX):]
        if not pid.isdigit() or int(pid) == os.getpid() or not _alive(int(pid)):
            shutil.rmtree(d, ignore_errors=True)


def new_build(store: Path) -> Path:
    """Make an empty build directory for this process, with tables/ inside."""
    build = store / f"{BUILD_PREFIX}{os.getpid()}"
    (build / "tables").mkdir(parents=True)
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


def views_sql(store: Path) -> str:
    """One view per table plus file_choices, with paths relative to the store's parent directory."""
    lines = []
    for t in schema.TABLE_NAMES:
        path = literal(f"{store.name}/tables/{t}.parquet")
        lines.append(f"CREATE OR REPLACE VIEW {t} AS SELECT * FROM {path};")
    lines.append(f"CREATE OR REPLACE VIEW file_choices AS {schema.FILE_CHOICES_SQL.strip()};")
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
