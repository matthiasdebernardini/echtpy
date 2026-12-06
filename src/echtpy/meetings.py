"""Meeting transcripts and the tasks made from their sentences.

`meetings add` keeps a transcript in <log>/meetings/<id>.json with only an allowlist of its
fields; `tasks add` appends to <log>/tasks.jsonl. Both are exact, logged acts: nothing here is
extracted by a model. Ingest reads both into the meetings, segments, tasks and task_refs tables.
"""
import contextlib
import fcntl
import json
import os
import re
import secrets
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from echtpy import store
from echtpy.asks import _int, _str
from echtpy.errors import utc
from echtpy.project import Project

MEETINGS_DIR = "meetings"
TASKS_FILE = "tasks.jsonl"
PLAIN_ID = re.compile(r"[A-Za-z0-9_-]+")
TASK_ID = re.compile(r"task_[0-9a-f]{8}")
PREFIX = 8  # characters of the meeting id in a segment id
BAD = (ValueError, KeyError, TypeError, AttributeError)
# A task id as a whole token: no letter, digit or underscore just before or after it.
TOKEN = "'(^|[^A-Za-z0-9_])' || t.task_id || '([^A-Za-z0-9_]|$)'"
TASK_REFS_SQL = f"""
INSERT OR REPLACE INTO task_refs
SELECT t.task_id, 'run', r.run_id FROM tasks t JOIN agent_runs r ON regexp_matches(r.prompt, {TOKEN})
UNION ALL
SELECT t.task_id, 'commit', c.hash FROM tasks t JOIN commits c
  ON regexp_matches(coalesce(c.subject, '') || chr(10) || coalesce(c.body, ''), {TOKEN})
"""


# Its inputs are Claude Code transcript times, exact to the millisecond, so epoch_ms (which
# rounds .9995 up) never moves them across a second.
def by_commit(t: str, commit: str) -> str:
    """The Cypher or SQL condition that the transcript time t is at or before the commit time
    commit, both in epoch ms. Git stamps a commit in whole seconds (gittables reads %cI) and a
    transcript in milliseconds, so a commit covers its whole second: t counts when it is before
    the end of that second."""
    return f"{t} < {commit} + 1000"


# The runs that cite a task joined to the commits their session made, as CITES, HAS_RUN and
# MADE hold them.
CITED_MADE_SQL = f"""\
FROM task_refs x JOIN agent_runs u ON u.run_id = x.ref
            JOIN sessions e ON e.session_id = u.session_id
            JOIN commit_sessions k ON k.session_id = e.session_id
            JOIN commits c ON c.hash = k.hash
            WHERE x.kind = 'run' AND {by_commit("epoch_ms(u.started_at)", "epoch_ms(c.committed_at)")}"""


MAX_OFFSET_S = 7 * 86_400  # a turn's offset into its recording, in seconds: at most one week


def _offset(v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"not a number: {v!r}")
    # Compared before float(): a 400-digit int would raise OverflowError there. The comparison is
    # also False for NaN and infinity, which would otherwise break the BIGINT cast in why.
    if not 0 <= v <= MAX_OFFSET_S:
        raise ValueError(f"not an offset from 0 to {MAX_OFFSET_S} seconds: {v!r}")
    return float(v)


def _plain(v) -> str:
    if not isinstance(v, str) or not PLAIN_ID.fullmatch(v):
        raise ValueError(f"not a plain id (letters, digits, - and _ only): {v!r}")
    return v


def segment_id(meeting_id: str, idx: int) -> str:
    return f"seg_{meeting_id[:PREFIX]}_{idx}"


def turns(raw: dict) -> list[dict]:
    """Consecutive segments by the same speaker, joined into turns. A segment without a speaker
    becomes its own turn labelled "Unknown speaker": two in a row may be different people."""
    speakers = raw.get("speakers") or []
    if not isinstance(speakers, list) or not all(isinstance(s, dict) for s in speakers):
        raise ValueError("speakers is not a list of objects")
    names = {_int(s["number"]): _str(s.get("name")) for s in speakers
             if "number" in s and s["number"] is not None}
    segments = raw["segments"]
    if not isinstance(segments, list) or not all(isinstance(s, dict) for s in segments):
        raise ValueError("segments is not a list of objects")
    out: list[dict] = []
    last = None
    for s in segments:
        number, text = _int(s.get("speaker")), _str(s["text"])
        start, end = _offset(s["start"]), _offset(s["end"])
        if text is None:
            raise ValueError("a segment needs its text")
        # last starts as None, so a segment with no speaker must not match it.
        if number is not None and number == last:
            out[-1]["text"] = f"{out[-1]['text']} {text.strip()}"
            out[-1]["end"] = end
            continue
        speaker = "Unknown speaker" if number is None else (names.get(number) or f"Speaker {number}")
        out.append({"idx": len(out) + 1, "speaker": speaker, "start": start, "end": end, "text": text.strip()})
        last = number
    return out


def kept(raw) -> dict:
    """The allowlist of a Superwhisper transcript that is written: id, title, datetime and the
    turns. Raises ValueError, KeyError or TypeError on anything not in that shape."""
    if not isinstance(raw, dict):
        raise ValueError("not an object")
    when = _str(raw["datetime"])
    utc(when)  # refuses a time that is not ISO
    return {"id": _plain(raw["id"]), "title": _str(raw.get("title")), "datetime": when, "turns": turns(raw)}


@contextlib.contextmanager
def _log_lock(log: Path):
    """Serialize meeting re-adds and task additions on the log directory itself, adding no file."""
    log.mkdir(parents=True, exist_ok=True)
    fd = os.open(log, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def add(project: Project, path: Path) -> tuple[dict, Path]:
    """Write the kept part of the transcript at path to <log>/meetings/<id>.json."""
    try:
        meeting = kept(json.loads(Path(path).read_text(encoding="utf-8")))
        payload = (json.dumps(meeting, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    except OSError as e:
        raise SystemExit(f"echtpy: cannot read {path}: {e.strerror}")
    except (UnicodeEncodeError, *BAD) as e:
        raise SystemExit(f"echtpy: {path} is not a Superwhisper meeting transcript: {e}")
    with _log_lock(project.log):
        folder = project.log / MEETINGS_DIR
        for other in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            if other.stem != meeting["id"] and other.stem[:PREFIX] == meeting["id"][:PREFIX]:
                raise SystemExit(f"echtpy: meeting {meeting['id']} shares its first {PREFIX} characters with "
                                 f"meeting {other.stem}, so their segment ids would be the same; not added")
        out = folder / f"{meeting['id']}.json"
        # Segment ids are positions, so a re-add that changes or drops the text of a turn a task was
        # made from would point that task at other words. Speaker and times may change.
        cited: dict[str, list[str]] = {}
        for t in read_tasks(project)[0]:
            cited.setdefault(t["segment_id"], []).append(t["task_id"])
        own = f"seg_{meeting['id'][:PREFIX]}"
        own_ids = sorted(i for s, ts in cited.items() if s.rpartition("_")[0] == own for i in ts)
        if not out.is_file():
            # The kept file is gone, so its turns are unknown: refuse while tasks cite this meeting.
            if own_ids:
                raise SystemExit(f"echtpy: the kept {out} is missing, and {', '.join(own_ids)} were made from "
                                 "its sentences; restore it or remove those tasks first; not added")
            old = None
        else:
            try:
                old = read(out)
            except (OSError, *BAD) as e:
                # Its turns are unknown, so a task citing any segment of this meeting could be moved to
                # other words; the prefix check above means such a segment id is this meeting's alone.
                if own_ids:
                    raise SystemExit(f"echtpy: cannot read the kept {out} ({e}), and {', '.join(own_ids)} were made "
                                     "from its sentences; fix or remove that file first; not added")
                old = None
        if old:
            new = {t["idx"]: t["text"] for t in meeting["turns"]}
            changed = [segment_id(old["id"], t["idx"]) for t in old["turns"]
                       if segment_id(old["id"], t["idx"]) in cited and new.get(t["idx"]) != t["text"]]
            if changed:
                ids = ", ".join(sorted(i for s in changed for i in cited[s]))
                raise SystemExit(f"echtpy: meeting {meeting['id']} is already added, and this file changes or removes "
                                 f"{', '.join(changed)}, which {ids} were made from; not added")
        folder.mkdir(parents=True, exist_ok=True)
        # Write aside and rename, so a failed write can never lose an earlier copy.
        # Fixed short prefix keeps the temporary name within filesystem limits for long meeting ids,
        # and .tmp avoids matching stored()'s *.json glob while the file is being written.
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp_name, out)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
    return meeting, out


def read(path: Path) -> dict:
    """One stored meeting file, checked. Raises on anything malformed."""
    m = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(m, dict) or not isinstance(m["turns"], list):
        raise ValueError("not a stored meeting")
    for i, t in enumerate(m["turns"], 1):
        if not isinstance(t, dict) or _int(t["idx"], 32) != i:
            raise ValueError(f"turn {i} is out of order")
        _offset(t["start"]), _offset(t["end"])
        if _str(t["speaker"]) is None or _str(t["text"]) is None:
            raise ValueError(f"turn {i} has no speaker or text")
    return {"id": _plain(m["id"]), "title": _str(m.get("title")), "started_at": utc(_str(m["datetime"])),
            "turns": m["turns"]}


def stored(project: Project, warn: bool = False) -> list[tuple[Path, dict]]:
    """Every readable meeting file, skipping a malformed one and one whose segment ids would be
    another's."""
    folder = project.log / MEETINGS_DIR
    out, prefixes = [], {}
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            m = read(path)
        except BAD as e:
            if warn:
                print(f"echtpy: skipped {MEETINGS_DIR}/{path.name}: {e}", file=sys.stderr)
            continue
        other = prefixes.setdefault(m["id"][:PREFIX], m["id"])
        if other != m["id"]:
            if warn:
                print(f"echtpy: skipped {MEETINGS_DIR}/{path.name}: its segment ids would be meeting "
                      f"{other}'s", file=sys.stderr)
            continue
        out.append((path, m))
    return out


def read_tasks(project: Project) -> tuple[list[dict], int]:
    """The rows of tasks.jsonl and how many lines were malformed; a repeated id keeps its last line."""
    path = project.log / TASKS_FILE
    if not path.is_file():
        return [], 0
    rows: dict[str, dict] = {}
    bad = 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for n, text in enumerate(f, 1):
            if not text.strip():
                continue
            try:
                r = json.loads(text)
                task_id = _str(r["id"])
                if not task_id or not TASK_ID.fullmatch(task_id) or not _str(r["segment_id"]):
                    raise ValueError("a task needs a task id and a segment id")
                rows[task_id] = {"task_id": task_id, "title": _str(r.get("title")),
                                 "segment_id": r["segment_id"], "created_at": utc(_str(r["ts"])),
                                 "source_line": n}
            except BAD:
                bad += 1
    return list(rows.values()), bad


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill meetings, segments and tasks from the log, then task_refs from the prompts and
    commits already loaded."""
    # If hand-edited duplicate files share a meeting id, keep only the last-sorted one so extra
    # turns from an earlier, longer duplicate do not survive in segments.
    by_id = {m["id"]: (path, m) for path, m in stored(project, warn=True)}
    for path, m in by_id.values():
        store.upsert(con, "meetings", [{"meeting_id": m["id"], "title": m["title"], "started_at": m["started_at"],
                                        "turns": len(m["turns"]), "source_file": f"{MEETINGS_DIR}/{path.name}"}])
        store.upsert(con, "segments", [
            {"segment_id": segment_id(m["id"], t["idx"]), "meeting_id": m["id"], "idx": t["idx"],
             "speaker": t["speaker"], "start_s": t["start"], "end_s": t["end"], "text": t["text"]}
            for t in m["turns"]])
    rows, bad = read_tasks(project)
    store.upsert(con, "tasks", rows)
    if bad:
        print(f"echtpy: skipped {bad} malformed line(s) in {TASKS_FILE}", file=sys.stderr)
    con.execute(TASK_REFS_SQL)


def add_task(project: Project, seg: str, title: str) -> str:
    """Append a task made from segment seg to tasks.jsonl and return its id."""
    if not title.strip():
        raise SystemExit("echtpy: give the task a title")
    with _log_lock(project.log):
        # Match load()'s duplicate-meeting rule (last-sorted file wins per id), so a task cannot cite
        # a turn that only exists in an earlier losing duplicate and would vanish on ingest.
        by_id = {m["id"]: m for _, m in stored(project)}
        known = {segment_id(m["id"], t["idx"]) for m in by_id.values() for t in m["turns"]}
        if seg not in known:
            raise SystemExit(f"echtpy: no segment {seg} in any meeting under {project.log / MEETINGS_DIR}; "
                             "see echtpy meetings show")
        task_id = f"task_{secrets.token_hex(4)}"
        line = {"id": task_id, "ts": datetime.now(UTC).isoformat(timespec="seconds"), "title": title,
                "segment_id": seg}
        with (project.log / TASKS_FILE).open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return task_id


# Reading the kept files for meetings, and the store for tasks.

def _connect(project: Project, tables: list[str]) -> duckdb.DuckDBPyConnection:
    files = {t: project.tables / f"{t}.parquet" for t in tables}
    if not all(f.is_file() for f in files.values()):
        raise SystemExit(f"echtpy: the store at {project.store} has no meeting tables; run echtpy ingest first")
    con = duckdb.connect()
    for t, f in files.items():
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet({store.literal(str(f))})")
    return con


def _rows(con, sql: str, params=()) -> list[dict]:
    cur = con.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def listing(project: Project) -> dict:
    """The kept meeting files, read directly, so a meeting shows right after meetings add."""
    ms = sorted((m for _, m in stored(project)), key=lambda m: (m["started_at"], m["id"]))
    return {"meetings": [{"id": m["id"], "title": m["title"], "started_at": m["started_at"].isoformat(),
                          "turns": len(m["turns"])} for m in ms]}


def render_listing(got: dict) -> str:
    if not got["meetings"]:
        return "no meetings in this project"
    return "\n".join(f"{m['id']}  {m['started_at'][:16].replace('T', ' ')}  {m['turns']:>4} turns  {m['title'] or ''}"
                     for m in got["meetings"])


def show(project: Project, ref: str) -> dict:
    """One kept meeting file, named by its id or a prefix of it."""
    ms = [m for _, m in stored(project)]
    exact = [m for m in ms if m["id"] == ref]
    found = exact or sorted((m for m in ms if m["id"].startswith(ref)), key=lambda m: m["id"])
    if not found:
        raise SystemExit(f"echtpy: no meeting {ref}; see echtpy meetings")
    if len(found) > 1:
        raise SystemExit(f"echtpy: {ref} names {len(found)} meetings: {', '.join(m['id'] for m in found)}")
    m = found[0]
    # float() as the store's DOUBLE columns give: a file written by hand may hold an integer time.
    return {"id": m["id"], "title": m["title"], "started_at": m["started_at"].isoformat(),
            "turns": [{"segment_id": segment_id(m["id"], t["idx"]), "idx": t["idx"], "speaker": t["speaker"],
                       "start_s": float(t["start"]), "end_s": float(t["end"]), "text": t["text"]}
                      for t in m["turns"]]}


def render_show(m: dict) -> str:
    lines = [f"Meeting {m['id']}  {m['started_at'][:16].replace('T', ' ')}  {m['title'] or ''}"]
    lines += [f"{t['segment_id']}  [{clock(t['start_s'])}] {t['speaker']}: {t['text']}" for t in m["turns"]]
    return "\n".join(lines)


def tasks(project: Project) -> dict:
    con = _connect(project, ["tasks", "task_refs", "segments", "meetings", "commits", "agent_runs", "sessions",
                             "commit_sessions"])
    try:
        rows = _rows(con, """
            SELECT t.task_id AS id, t.title, t.created_at, t.segment_id, s.meeting_id, m.title AS meeting_title,
                   s.speaker, s.start_s, s.text
            FROM tasks t LEFT JOIN segments s USING (segment_id) LEFT JOIN meetings m USING (meeting_id)
            ORDER BY t.created_at, t.task_id""")
        runs = _rows(con, "SELECT task_id, ref FROM task_refs WHERE kind = 'run' ORDER BY task_id, ref")
        # The commits for a task are the ones that name it and the ones made after a prompt that
        # cites it, the same rule echtpy why task_<id> follows.
        made = _rows(con, f"""
            SELECT f.task_id, c.hash, c.short,
                   CASE WHEN bool_or(f.by_commit) AND bool_or(f.by_prompt) THEN 'both'
                        WHEN bool_or(f.by_commit) THEN 'commit' ELSE 'prompt' END AS via
            FROM (SELECT task_id, ref AS hash, true AS by_commit, false AS by_prompt
                    FROM task_refs WHERE kind = 'commit'
                  UNION ALL
                  SELECT x.task_id, c.hash, false, true
                  {CITED_MADE_SQL}) f
            JOIN commits c USING (hash)
            GROUP BY f.task_id, c.hash, c.short, c.committed_at
            ORDER BY f.task_id, c.committed_at, c.hash""")
    finally:
        con.close()
    out = []
    for r in rows:
        sentence = None if r["meeting_id"] is None else {
            "segment_id": r["segment_id"], "meeting_id": r["meeting_id"], "meeting_title": r["meeting_title"],
            "speaker": r["speaker"], "start_s": r["start_s"], "text": r["text"]}
        out.append({"id": r["id"], "title": r["title"], "created_at": _iso(r["created_at"]),
                    "segment_id": r["segment_id"], "sentence": sentence,
                    "runs": [x["ref"] for x in runs if x["task_id"] == r["id"]],
                    "commits": [{"hash": x["hash"], "short": x["short"], "via": x["via"]}
                                for x in made if x["task_id"] == r["id"]]})
    return {"tasks": out}


def render_tasks(got: dict) -> str:
    if not got["tasks"]:
        return "no tasks in this project"
    lines = []
    for t in got["tasks"]:
        s = t["sentence"]
        lines.append(f"{t['id']}  {t['title']}")
        lines.append(f"  from {t['segment_id']}  " + (
            f"[{clock(s['start_s'])}] {s['speaker']}: {s['text']}  ({s['meeting_title'] or s['meeting_id']})"
            if s else "(in no meeting in the store)"))
        lines.append("  prompts: " + (", ".join(t["runs"]) or "none"))
        lines.append("  commits: " + (", ".join(c["short"] + (" (after a prompt)" if c["via"] == "prompt" else "")
                                                for c in t["commits"]) or "none"))
    return "\n".join(lines)
