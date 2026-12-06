"""The app's log records into the logs table."""
import json
import re

import duckdb

from echtpy import errors, store
from echtpy.errors import integer, line, text, utc
from echtpy.project import Project

ENTRY_START = re.compile(errors.ID_START + "log_")  # see errors.ID_START
# Logs are many, so they are read, blamed and written this many at a time, never held whole.
FLUSH_ROWS = 20_000


def parse(raw: str, lineno: int) -> dict:
    """One log line to a row without blame. Raises what errors.BAD_LINE holds on anything
    malformed, so a bad line is skipped and never stops the ingest."""
    r = json.loads(raw)
    if not isinstance(r, dict):
        raise ValueError("not an object")
    if not isinstance(r.get("dirty"), bool):
        raise ValueError(f"dirty is not true or false: {r.get('dirty')!r}")
    # The hook writes every key on every line. Without its place in a launch a record has no order.
    if r["pid"] is None or r["seq"] is None:
        raise ValueError("no pid or no seq")
    # A record made outside the repo names no file, and then no line either; one inside names both.
    file = text(r["file"])
    if file == "" or (file is None) != (r["line"] is None):
        raise ValueError("a file without a line, or a line without a file")
    # The id is checked here, as why reads it, so an id stored is one why takes as a log id.
    if not isinstance(r["id"], str) or not re.fullmatch(r"log_[0-9a-f]{1,16}", r["id"]):
        raise ValueError(f"not log_ and 1 to 16 lowercase hex digits: {r['id']!r}")
    return {
        "log_id": r["id"], "logged_at": utc(text(r["ts"], required=True)),
        "level": text(r.get("level")), "logger": text(r.get("logger")),
        "message": text(r["message"], required=True), "exc": text(r["exc"]),
        "file": file, "line": None if file is None else line(r["line"]),
        "function": text(r.get("function")), "text": text(r.get("text")),
        "git_sha": text(r.get("sha")), "dirty": r["dirty"], "launch_id": text(r["launch"], required=True),
        "pid": integer(r["pid"], 32), "seq": integer(r["seq"], 64), "source_line": lineno,
    }


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill logs from project.logs_log, if it exists, with git blame of the line that made each
    record at the version that ran."""
    if not project.logs_log.is_file():
        return
    asked: dict = {}
    batch: dict[str, dict] = {}

    def flush():
        errors.blame_rows(project.repo, batch.values(), asked)
        store.upsert(con, "logs", batch.values())
        batch.clear()

    for row in errors.read(project.logs_log, parse, ENTRY_START):
        # Keyed by id, so no batch holds an id twice; a later batch replaces an earlier one's row,
        # so a repeated id keeps its last line.
        batch[row["log_id"]] = row
        if len(batch) >= FLUSH_ROWS:
            flush()
    flush()
