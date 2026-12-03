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


# One header per blamed line: "<commit> <line in that commit> <line at sha> [<lines in group>]".
BLAME_HEADER = re.compile(r"([0-9a-f]{40,64}) \d+ (\d+)(?: \d+)?")
BLAME_LINES_PER_CALL = 500  # keeps the command line far below the system limit


def _git_blame(repo, sha: str, file: str, lines: list[int]) -> dict[int, tuple[str, str]] | None:
    """{line: (commit, text)} from one git process, or None when git refuses the request."""
    ranges = [arg for n in lines for arg in ("-L", f"{n},{n}")]
    out = subprocess.run(["git", "-C", str(repo), "blame", "--porcelain", *ranges, sha, "--", file],
                         capture_output=True, text=True, errors="replace")
    if out.returncode != 0:
        return None
    found, commit, line = {}, None, None
    for x in out.stdout.splitlines():
        if x.startswith("\t"):
            found[line] = (commit, x[1:])
        elif m := BLAME_HEADER.fullmatch(x):
            commit, line = m.group(1), int(m.group(2))
    return found


def blame_lines(repo, sha: str | None, file: str | None, lines) -> dict[int, tuple[str, str]]:
    """The commit and text of each of file's lines at sha that git can blame.

    All lines of one file go to git together: one process per error line made an ingest of
    10,000 errors on distinct lines take 112 s, 99.6% of it in blame.
    """
    # The sha is checked so a log line can never pass an option to git.
    if not (sha and re.fullmatch(r"[0-9a-f]{4,64}", sha) and file):
        return {}
    wanted = sorted({n for n in lines if n and n > 0})
    found: dict[int, tuple[str, str]] = {}
    for i in range(0, len(wanted), BLAME_LINES_PER_CALL):
        chunk = wanted[i:i + BLAME_LINES_PER_CALL]
        got = _git_blame(repo, sha, file, chunk)
        if got is None and len(chunk) > 1:
            # One line past the end of the file fails the whole call: ask for each alone.
            got = {}
            for n in chunk:
                got.update(_git_blame(repo, sha, file, [n]) or {})
        found.update(got or {})
    return found


def blamed(hit: tuple[str, str] | None, dirty: bool, ran: str | None) -> str | None:
    """The commit to blame for a line, given git's answer for its number at the sha that ran.
    ran is the text of the line that ran, as the hook logged it."""
    if hit is None:
        return None
    commit, text = hit[0], hit[1].strip()
    # Uncommitted changes can move lines, so the number alone can name another line at sha: blame
    # only the line that ran. Any change to that line breaks the match, so a match is never stale.
    if ran is not None and text != ran.strip():
        return None
    # Without the text, a traceback still only ever points at code: with uncommitted changes, a
    # blank or comment line at that number cannot be the failing line.
    if ran is None and dirty and (not text or text.startswith("#")):
        return None
    return commit


def blame(repo, sha: str | None, file: str | None, line: int | None, dirty: bool = False,
          ran: str | None = None) -> str | None:
    """The commit that wrote file:line at sha, or None when git cannot say."""
    return blamed(blame_lines(repo, sha, file, [line]).get(line), dirty, ran)


def _text(v, required: bool = False) -> str | None:
    if v is None and not required:
        return None
    if not isinstance(v, str):
        raise ValueError(f"not a string: {v!r}")
    # str() of an exception can hold a lone surrogate (from undecodable bytes), which Parquet's
    # UTF-8 cannot store; it is kept visible as its escape.
    return v.encode("utf-8", "backslashreplace").decode()


def _line(v) -> int:
    # bool is an int to Python, and the column is a 32-bit INTEGER.
    if isinstance(v, bool) or not isinstance(v, int) or not -2**31 <= v < 2**31:
        raise ValueError(f"not a line number: {v!r}")
    return v


def parse(text: str, lineno: int) -> dict:
    """One log line to a row without blame. Raises ValueError, KeyError or TypeError on
    anything malformed, so a bad line is skipped and never stops the ingest."""
    r = json.loads(text)
    if not isinstance(r, dict):
        raise ValueError("not an object")
    if not isinstance(r.get("dirty"), bool):
        raise ValueError(f"dirty is not true or false: {r.get('dirty')!r}")
    raw_frames = r.get("frames") or []
    if not isinstance(raw_frames, list) or not all(isinstance(f, dict) for f in raw_frames):
        raise ValueError("frames is not a list of objects")
    # A frame keeps the keys it was logged with: "text" is there whenever the hook wrote it.
    frames = [{"file": _text(f["file"], required=True), "line": _line(f["line"]), "function": _text(f.get("function")),
               **({"text": _text(f["text"])} if "text" in f else {})} for f in raw_frames]
    inner = frames[-1] if frames else {}
    return {
        "error_id": _text(r["id"], required=True), "occurred_at": utc(_text(r["ts"], required=True)),
        "exc_type": _text(r.get("type")), "message": _text(r.get("message")),
        "file": inner.get("file"), "line": inner.get("line"), "function": inner.get("function"),
        "text": inner.get("text"),  # not a column: only blame reads it
        "git_sha": _text(r.get("sha")), "dirty": r["dirty"],
        "frames": json.dumps(frames, ensure_ascii=False), "source_line": lineno,
    }


BAD_LINE = (ValueError, KeyError, TypeError, OverflowError)
ENTRY_START = '{"id": "err_'  # how the hook starts every line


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
            except BAD_LINE:
                skipped += 1
                # An app killed in mid-write leaves a cut-off line with no newline, and the next
                # error is appended to it. That next error is whole: recover it.
                try:
                    row = parse(text[text.rindex(ENTRY_START, 1):], lineno)
                except BAD_LINE:
                    continue
            rows[row["error_id"]] = row  # a repeated id keeps its last line
    by_file: dict[tuple, set[int]] = {}
    for row in rows.values():
        by_file.setdefault((row["git_sha"], row["file"]), set()).add(row["line"])
    at = {k: blame_lines(project.repo, *k, lines) for k, lines in by_file.items()}
    for row in rows.values():
        hit = at[(row["git_sha"], row["file"])].get(row["line"])
        row["blame_commit"] = blamed(hit, row["dirty"], row["text"])
    store.upsert(con, "errors", rows.values())
    if skipped:
        print(f"echtpy: skipped {skipped} malformed line(s) in {path.name}", file=sys.stderr)
