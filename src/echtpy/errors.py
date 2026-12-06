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


def text(v, required: bool = False) -> str | None:
    if v is None and not required:
        return None
    if not isinstance(v, str):
        raise ValueError(f"not a string: {v!r}")
    # str() of an exception can hold a lone surrogate (from undecodable bytes), which Parquet's
    # UTF-8 cannot store; it is kept visible as its escape.
    return v.encode("utf-8", "backslashreplace").decode()


def line(v) -> int:
    # bool is an int to Python, and the column is a 32-bit INTEGER.
    if isinstance(v, bool) or not isinstance(v, int) or not -2**31 <= v < 2**31:
        raise ValueError(f"not a line number: {v!r}")
    return v


def integer(v, bits: int) -> int | None:
    """An optional whole number that fits a signed column of this many bits."""
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not -2**(bits - 1) <= v < 2**(bits - 1)):
        raise ValueError(f"not a {bits}-bit integer: {v!r}")
    return v


def parse(raw: str, lineno: int) -> dict:
    """One log line to a row without blame. Raises ValueError, KeyError or TypeError on
    anything malformed, so a bad line is skipped and never stops the ingest."""
    r = json.loads(raw)
    if not isinstance(r, dict):
        raise ValueError("not an object")
    if not isinstance(r.get("dirty"), bool):
        raise ValueError(f"dirty is not true or false: {r.get('dirty')!r}")
    raw_frames = r.get("frames") or []
    if not isinstance(raw_frames, list) or not all(isinstance(f, dict) for f in raw_frames):
        raise ValueError("frames is not a list of objects")
    # A frame keeps the keys it was logged with: "text" is there whenever the hook wrote it.
    frames = [{"file": text(f["file"], required=True), "line": line(f["line"]), "function": text(f.get("function")),
               **({"text": text(f["text"])} if "text" in f else {})} for f in raw_frames]
    inner = frames[-1] if frames else {}
    # The id is checked here, as why reads it, so an id stored is one why takes as an error id.
    if not isinstance(r["id"], str) or not re.fullmatch(r"err_[0-9a-f]{1,16}", r["id"]):
        raise ValueError(f"not err_ and 1 to 16 lowercase hex digits: {r['id']!r}")
    return {
        "error_id": r["id"], "occurred_at": utc(text(r["ts"], required=True)),
        "exc_type": text(r.get("type")), "message": text(r.get("message")),
        "file": inner.get("file"), "line": inner.get("line"), "function": inner.get("function"),
        "text": inner.get("text"),  # not a column: only blame reads it
        "git_sha": text(r.get("sha")), "dirty": r["dirty"],
        # Absent from a line an older hook wrote.
        "launch_id": text(r.get("launch")), "pid": integer(r.get("pid"), 32), "seq": integer(r.get("seq"), 64),
        "frames": json.dumps(frames, ensure_ascii=False), "source_line": lineno,
    }


BAD_LINE = (ValueError, KeyError, TypeError, OverflowError)
# How every line starts: "id" first, with any JSON spacing, so compact JSON from an app in
# another language is recovered too. Inside a string value the quotes are escaped and never match.
ID_START = r'\{\s*"id"\s*:\s*"'
ENTRY_START = re.compile(ID_START + "err_")


def last_entry(raw: str, entry_start: re.Pattern) -> str | None:
    """The entry appended last to a line cut off mid-write, from the last entry start after the
    line's first character, or None if there is none."""
    starts = [m.start() for m in entry_start.finditer(raw, 1)]
    return raw[starts[-1]:] if starts else None


def read(path, parse, entry_start: re.Pattern, report: bool = True):
    """Each row of a log the hook appends, in file order. A bad line is skipped, and the count of
    them is reported on stderr once the file is read, unless report is False."""
    skipped = 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for lineno, raw in enumerate(f, 1):
            if not raw.strip():
                continue
            try:
                row = parse(raw, lineno)
            except BAD_LINE:
                skipped += 1
                # An app killed in mid-write leaves a cut-off line with no newline, and the next
                # entry is appended to it. That next entry is whole: recover it.
                entry = last_entry(raw, entry_start)
                if entry is None:
                    continue
                try:
                    row = parse(entry, lineno)
                except BAD_LINE:
                    continue
            yield row
    if skipped and report:
        print(f"echtpy: skipped {skipped} malformed line(s) in {path.name}", file=sys.stderr)


def blame_rows(repo, rows, asked: dict[tuple, tuple[str, str] | None]) -> None:
    """Set each row's blame_commit from its git_sha, file, line, dirty and text. asked holds git's
    answer, or None, for every (sha, file, line) asked before, so a line is asked once however many
    rows or batches name it; the lines still unknown go to git in one call per (sha, file)."""
    new: dict[tuple, set[int]] = {}
    for row in rows:
        if (row["git_sha"], row["file"], row["line"]) not in asked:
            new.setdefault((row["git_sha"], row["file"]), set()).add(row["line"])
    for (sha, file), lines in new.items():
        found = blame_lines(repo, sha, file, lines)
        asked.update(((sha, file, n), found.get(n)) for n in lines)
    for row in rows:
        row["blame_commit"] = blamed(asked[(row["git_sha"], row["file"], row["line"])], row["dirty"], row["text"])


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill errors from project.errors_log, if it exists, with git blame of the
    innermost in-repo frame at the version that ran."""
    if not project.errors_log.is_file():
        return
    # Errors are few: read whole, so a repeated id keeps its last line.
    rows = {r["error_id"]: r for r in read(project.errors_log, parse, ENTRY_START)}
    blame_rows(project.repo, rows.values(), {})
    store.upsert(con, "errors", rows.values())
