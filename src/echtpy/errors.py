"""The app's error log into the errors table."""
import json
import re
import subprocess
import sys
from datetime import UTC, datetime

import duckdb

from echtpy import store
from echtpy.project import Project


def utc(iso: str) -> datetime:
    t = datetime.fromisoformat(iso)
    return t.astimezone(UTC).replace(tzinfo=None) if t.tzinfo else t


def blame(repo, sha: str | None, file: str | None, line: int | None) -> str | None:
    """The commit that wrote file:line at sha, or None when git cannot say."""
    # The sha is checked so a log line can never pass an option to git.
    if not (sha and re.fullmatch(r"[0-9a-f]{4,64}", sha) and file and line and line > 0):
        return None
    out = subprocess.run(
        ["git", "-C", str(repo), "blame", "--porcelain", "-L", f"{line},{line}", sha, "--", file],
        capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout:
        return None
    return out.stdout.split(maxsplit=1)[0]


def parse(text: str, lineno: int) -> dict:
    """One log line to a row without blame. Raises on anything malformed."""
    r = json.loads(text)
    frames = [{"file": f["file"], "line": int(f["line"]), "function": f.get("function")}
              for f in r.get("frames") or []]
    inner = frames[-1] if frames else {}
    return {
        "error_id": str(r["id"]), "occurred_at": utc(r["ts"]),
        "exc_type": r.get("type"), "message": r.get("message"),
        "file": inner.get("file"), "line": inner.get("line"), "function": inner.get("function"),
        "git_sha": r.get("sha"), "dirty": r.get("dirty"),
        "frames": json.dumps(frames, ensure_ascii=False), "source_line": lineno,
    }


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill errors from project.errors_log, if it exists, with git blame of the
    innermost in-repo frame at the version that ran."""
    path = project.errors_log
    if not path.is_file():
        return
    rows: dict[str, dict] = {}
    skipped = 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for lineno, text in enumerate(f, 1):
            if not text.strip():
                continue
            try:
                row = parse(text, lineno)
            except (ValueError, KeyError, TypeError, AttributeError):
                skipped += 1
                continue
            rows[row["error_id"]] = row  # a repeated id keeps its last line
    cache: dict[tuple, str | None] = {}
    for row in rows.values():
        k = (row["git_sha"], row["file"], row["line"])
        if k not in cache:
            cache[k] = blame(project.repo, *k)
        row["blame_commit"] = cache[k]
    store.upsert(con, "errors", rows.values())
    if skipped:
        print(f"echtpy: skipped {skipped} malformed line(s) in {path.name}", file=sys.stderr)
