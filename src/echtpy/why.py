"""echtpy why: from a line, a commit, an app error, an app log record or a phrase back to the
commit, the session, its prompts, and the tasks and meeting sentences the work was for; or from a
task to its prompts and commits. A phrase is searched in prompts, commit messages, errors, meeting
sentences and task titles, and apart from those in log records.

No model: git blame and queries only. An engine supplies the facts about one commit, one
prompt, one error, one task or one meeting sentence (cypher_* over the links file, sql_* over
the tables alone); blame, the text
search, the log records, the exact edit, the answer's shape and its rendering are shared, so
both engines give the same answer.
"""
import codecs
import json
import mmap
import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

import duckdb
import relate

from echtpy import errors, logs, meetings, schema, store
from echtpy.project import Project

MIN_MATCH = 4    # non-space characters a line needs before matching it against edits means anything
# A fragment of a line an edit wrote (its first or last line, or all of a one-line text) claims
# the line only with this many non-space characters and at least half of the line's.
MIN_FRAGMENT = 12
MAX_EDITS = 5
MAX_FILES = 5
MAX_BODY_LINES = 12  # lines of an untied commit's message body shown below the subject
MAX_HITS = 5
MAX_LOG_HITS = 2 # call sites whose log records a text target matched
MAX_LOGS = 5     # log records shown before an error
MAX_COMMITS = 5  # commits shown under a prompt hit
SHOWN = 100      # characters of a prompt shown on one line
TAIL_READ = 1 << 16  # bytes of logs.jsonl read at a time, from its end, to find its last record
MAX_TASKS = 3    # tasks shown under one commit
MAX_HISTORY = 25 # versions of a line why --history follows
SIMILAR = 0.5    # how alike (difflib ratio) a replaced line must be to count as an earlier version,
                 # unless a change swapped one line for one line

# A run's start at or before the commit c, which covers its whole second (meetings.by_commit).
RUN_BY_COMMIT = meetings.by_commit("r.ms", "c.ms")

# One commit, the session that made it, that session's human prompts up to the commit,
# the sessions it continues, the files the commit changed, and the session's edits to $path.
# With no MADE relationship s is null and every subquery on s is empty.
COMMIT_FACTS = f"""\
MATCH (c:Commit {{hash: $hash}})
OPTIONAL MATCH (s:Session)-[m:MADE]->(c)
RETURN c.hash AS hash, c.short AS short, c.ms AS ms, c.subject AS subject,
  s.id AS session, s.date AS date, s.prompts AS prompts,
  m.rule AS rule, m.run_id AS run_id, m.tool_call_id AS tool_call_id,
  COLLECT {{ MATCH (c)-[:CHANGED]->(f:File) RETURN f.path ORDER BY f.path }} AS changed,
  COLLECT {{ MATCH (s)-[:HAS_RUN]->(r:Run) WHERE r.index IS NOT NULL AND {RUN_BY_COMMIT}
            RETURN r {{.id, .index, .ms}} ORDER BY r.index }} AS runs,
  COLLECT {{ MATCH (s)-[k:CONTINUES]->(e:Session) RETURN {{id: e.id, via: k.via}} ORDER BY e.id }} AS continues,
  COLLECT {{ MATCH (s)-[:HAS_RUN]->(r:Run)-[e:EDITED]->(:File {{path: $path}})
            RETURN {{run_id: r.id, index: r.index, n: e.n, first_ms: e.first_ms, last_ms: e.last_ms,
                    tool_calls: e.tool_calls}} ORDER BY e.first_ms, r.id }} AS edited"""

# The runs that edited a file, newest first: the answer for a line not committed yet.
FILE_EDITS = """\
MATCH (s:Session)-[:HAS_RUN]->(r:Run)-[e:EDITED]->(:File {path: $path})
RETURN s.id AS session, r.id AS run_id, r.index AS index, e.n AS n,
  e.first_ms AS first_ms, e.last_ms AS last_ms, e.tool_calls AS tool_calls
ORDER BY e.last_ms DESC, r.id LIMIT $max_rows"""

# A prompt's session, and the commits that session made from the prompt's start on.
RUN_FACTS = f"""\
MATCH (s:Session)-[:HAS_RUN]->(r:Run {{id: $run}})
RETURN s.id AS session, s.date AS date, s.prompts AS prompts, r.index AS index, r.ms AS ms,
  COLLECT {{ MATCH (s)-[:MADE]->(c:Commit) WHERE {RUN_BY_COMMIT}
            RETURN c {{.hash, .short, .ms, .subject}} ORDER BY c.ms, c.hash LIMIT $max_rows }} AS commits"""

# The newest error whose id starts with $prefix ("" for any), where it failed, the commit it
# blames, and how many errors the prefix matches. The count comes first, once: as a COUNT
# subquery in RETURN it ran for every matching error, and "why error" grew with the square
# of the log. Errors in the same millisecond go to the later line of errors.jsonl, as log records
# do (LOG_FACTS_SQL), and as _newest_raw_error picks. Not seq: it counts within one launch and
# pid only, and lines from older hooks have none. source_line is unique, so no other tie-break.
ERROR_FACTS = """\
MATCH (x:Error) WHERE x.id STARTS WITH $prefix
WITH count(x) AS prefix_matches, sum(CASE WHEN x.id = $prefix THEN 1 ELSE 0 END) AS exact_matches
MATCH (e:Error) WHERE (exact_matches > 0 AND e.id = $prefix) OR (exact_matches = 0 AND e.id STARTS WITH $prefix)
OPTIONAL MATCH (e)-[a:AT]->(f:File)
OPTIONAL MATCH (e)-[:BLAMES]->(c:Commit)
RETURN e.id AS id, e.ms AS ms, e.type AS type, e.message AS message, e.sha AS sha, e.dirty AS dirty,
  f.path AS file, a.line AS line, a.function AS function, c.hash AS blamed,
  CASE WHEN exact_matches > 0 THEN 1 ELSE prefix_matches END AS matches,
  e.source_line AS source_line
ORDER BY ms DESC, source_line DESC LIMIT 1"""

# The tasks a commit was for: the commit is FOR the task, or a run of the session that MADE it
# CITES the task and started at or before the commit. A task is often named in one prompt and
# committed by a later "commit it", so the run on the MADE link alone is too narrow.
COMMIT_TASKS = f"""\
MATCH (t:Task)
WHERE EXISTS {{ MATCH (:Commit {{hash: $hash}})-[:FOR]->(t) }}
   OR EXISTS {{ MATCH (t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit {{hash: $hash}})
               WHERE {RUN_BY_COMMIT} }}
OPTIONAL MATCH (t)-[:FROM]->(s:Segment)
OPTIONAL MATCH (m:Meeting)-[:SAID]->(s)
RETURN t.id AS id, t.title AS title, t.ms AS ms, s.id AS segment, s.speaker AS speaker, s.start_s AS start_s,
  s.text AS text, m.id AS meeting, m.title AS meeting_title, m.ms AS meeting_ms,
  EXISTS {{ MATCH (:Commit {{hash: $hash}})-[:FOR]->(t) }} AS by_commit,
  EXISTS {{ MATCH (t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit {{hash: $hash}})
           WHERE {RUN_BY_COMMIT} }} AS by_prompt"""

# One task, its sentence and meeting, the runs that CITE it, the commits FOR it, and the
# commits MADE by the session of a run that cites it, at or after that run's start.
TASK_FACTS = f"""\
MATCH (t:Task {{id: $task}})
OPTIONAL MATCH (t)-[:FROM]->(s:Segment)
OPTIONAL MATCH (m:Meeting)-[:SAID]->(s)
RETURN t.id AS id, t.title AS title, t.ms AS ms, s.id AS segment, s.speaker AS speaker, s.start_s AS start_s,
  s.text AS text, m.id AS meeting, m.title AS meeting_title, m.ms AS meeting_ms,
  COLLECT {{ MATCH (r:Run)-[:CITES]->(t) RETURN r {{.id, .ms}} }} AS runs,
  COLLECT {{ MATCH (c:Commit)-[:FOR]->(t) RETURN c {{.hash, .ms}} }} AS for_commits,
  COLLECT {{ MATCH (t)<-[:CITES]-(r:Run)<-[:HAS_RUN]-(:Session)-[:MADE]->(c:Commit) WHERE {RUN_BY_COMMIT}
            RETURN c {{.hash, .ms}} }} AS made_commits"""

# One sentence of a stored meeting, and the tasks made FROM it.
SEGMENT_FACTS = """\
MATCH (m:Meeting)-[:SAID]->(s:Segment {id: $segment})
RETURN s.id AS id, s.speaker AS speaker, s.start_s AS start_s, s.text AS text,
  m.id AS meeting, m.title AS meeting_title, m.ms AS meeting_ms,
  COLLECT { MATCH (t:Task)-[:FROM]->(s) RETURN t {.id, .title, .ms} } AS tasks"""

# The SQL engine reads what the links file was built from (links.STEPS), so every join
# below mirrors a node MATCH there: a row whose node is missing has no relationship either.

# Every run's edits to $path, as EDITED holds them.
EDITS_SQL = """\
SELECT r.session_id, f.run_id, r.prompt_index AS "index", count(*) AS n,
    epoch_ms(min(f.started_at)) AS first_ms, epoch_ms(max(f.started_at)) AS last_ms,
    list(f.tool_call_id ORDER BY f.started_at, f.tool_call_id) AS tool_calls
  FROM file_touches f
  JOIN agent_runs r ON r.run_id = f.run_id
  JOIN sessions s ON s.session_id = r.session_id
  WHERE f.rel_path = $path AND f.kind IN ('edit', 'write') AND f.success IS NOT FALSE
  GROUP BY r.session_id, f.run_id, r.prompt_index"""

COMMIT_FACTS_SQL = f"""\
SELECT c.hash, c.short, epoch_ms(c.committed_at) AS ms, c.subject,
  s.session_id AS session, strftime(s.started_at, '%Y-%m-%d') AS date, s.n_prompts AS prompts,
  m.rule, m.run_id, m.tool_call_id,
  coalesce((SELECT list(f.file ORDER BY f.file) FROM commit_files f WHERE f.hash = c.hash), []) AS changed,
  coalesce((SELECT list({{'id': r.run_id, 'index': r.prompt_index, 'ms': epoch_ms(r.started_at)}}
                        ORDER BY r.prompt_index)
            FROM agent_runs r
            WHERE r.session_id = s.session_id AND r.prompt_index IS NOT NULL
              AND {meetings.by_commit("epoch_ms(r.started_at)", "epoch_ms(c.committed_at)")}), []) AS runs,
  coalesce((SELECT list({{'id': k.earlier_session_id, 'via': k.via_commit}} ORDER BY k.earlier_session_id)
            FROM session_continues k JOIN sessions e ON e.session_id = k.earlier_session_id
            WHERE k.session_id = s.session_id), []) AS continues,
  coalesce((SELECT list({{'run_id': e.run_id, 'index': e.index, 'n': e.n, 'first_ms': e.first_ms,
                          'last_ms': e.last_ms, 'tool_calls': e.tool_calls}} ORDER BY e.first_ms, e.run_id)
            FROM ({EDITS_SQL}) e WHERE e.session_id = s.session_id), []) AS edited
FROM commits c
LEFT JOIN commit_sessions m ON m.hash = c.hash
LEFT JOIN sessions s ON s.session_id = m.session_id
WHERE c.hash = $hash"""

FILE_EDITS_SQL = f"""\
SELECT session_id AS session, run_id, "index", n, first_ms, last_ms, tool_calls
FROM ({EDITS_SQL})
ORDER BY last_ms DESC, run_id LIMIT $max_rows"""

RUN_FACTS_SQL = f"""\
SELECT s.session_id AS session, strftime(s.started_at, '%Y-%m-%d') AS date, s.n_prompts AS prompts,
  r.prompt_index AS "index", epoch_ms(r.started_at) AS ms,
  coalesce((SELECT list_slice(list({{'hash': c.hash, 'short': c.short, 'ms': epoch_ms(c.committed_at),
                                    'subject': c.subject}} ORDER BY epoch_ms(c.committed_at), c.hash), 1, $max_rows)
            FROM commit_sessions m JOIN commits c ON c.hash = m.hash
            WHERE m.session_id = s.session_id
              AND {meetings.by_commit("epoch_ms(r.started_at)", "epoch_ms(c.committed_at)")}), []) AS commits
FROM agent_runs r JOIN sessions s ON s.session_id = r.session_id
WHERE r.run_id = $run"""

ERROR_FACTS_SQL = """\
WITH m AS (
  SELECT count(*) AS prefix_matches, count(*) FILTER (WHERE error_id = $prefix) AS exact_matches
  FROM errors WHERE starts_with(error_id, $prefix))
SELECT e.error_id AS id, epoch_ms(e.occurred_at) AS ms, e.exc_type AS type, e.message, e.git_sha AS sha,
  e.dirty, e.file, e.line, e.function, c.hash AS blamed,
  CASE WHEN m.exact_matches > 0 THEN 1 ELSE m.prefix_matches END AS matches
FROM errors e
CROSS JOIN m
LEFT JOIN commits c ON c.hash = e.blame_commit
WHERE (m.exact_matches > 0 AND e.error_id = $prefix) OR (m.exact_matches = 0 AND starts_with(e.error_id, $prefix))
ORDER BY ms DESC, e.source_line DESC LIMIT 1"""

# A task's sentence and meeting, as FROM and SAID hold them.
TASK_SENTENCE_SQL = """\
SELECT t.task_id AS id, t.title, epoch_ms(t.created_at) AS ms, s.segment_id AS segment, s.speaker, s.start_s,
  s.text, m.meeting_id AS meeting, m.title AS meeting_title, epoch_ms(m.started_at) AS meeting_ms"""
TASK_SENTENCE_JOINS = """\
LEFT JOIN segments s ON s.segment_id = t.segment_id
LEFT JOIN meetings m ON m.meeting_id = s.meeting_id"""

COMMIT_TASKS_SQL = f"""\
{TASK_SENTENCE_SQL}, r.by_commit, r.by_prompt
FROM (SELECT task_id, bool_or(by_commit) AS by_commit, bool_or(by_prompt) AS by_prompt
      FROM (SELECT task_id, true AS by_commit, false AS by_prompt
              FROM task_refs WHERE kind = 'commit' AND ref = $hash
            UNION ALL
            SELECT x.task_id, false, true
            {meetings.CITED_MADE_SQL} AND c.hash = $hash)
      GROUP BY task_id) r
JOIN tasks t ON t.task_id = r.task_id
{TASK_SENTENCE_JOINS}"""

TASK_FACTS_SQL = f"""\
{TASK_SENTENCE_SQL},
  coalesce((SELECT list({{'id': u.run_id, 'ms': epoch_ms(u.started_at)}})
            FROM task_refs x JOIN agent_runs u ON u.run_id = x.ref
            WHERE x.task_id = t.task_id AND x.kind = 'run'), []) AS runs,
  coalesce((SELECT list({{'hash': c.hash, 'ms': epoch_ms(c.committed_at)}})
            FROM task_refs x JOIN commits c ON c.hash = x.ref
            WHERE x.task_id = t.task_id AND x.kind = 'commit'), []) AS for_commits,
  coalesce((SELECT list({{'hash': c.hash, 'ms': epoch_ms(c.committed_at)}})
            {meetings.CITED_MADE_SQL} AND x.task_id = t.task_id), []) AS made_commits
FROM tasks t
{TASK_SENTENCE_JOINS}
WHERE t.task_id = $task"""

SEGMENT_FACTS_SQL = """\
SELECT s.segment_id AS id, s.speaker, s.start_s, s.text,
  m.meeting_id AS meeting, m.title AS meeting_title, epoch_ms(m.started_at) AS meeting_ms,
  coalesce((SELECT list({'id': t.task_id, 'title': t.title, 'ms': epoch_ms(t.created_at)})
            FROM tasks t WHERE t.segment_id = s.segment_id), []) AS tasks
FROM segments s JOIN meetings m ON m.meeting_id = s.meeting_id
WHERE s.segment_id = $segment"""

# The text search over human prompts, commit messages, errors, meeting sentences and task
# titles, the same for both engines: it is a question about the tables. Each word is a
# parameter and is matched with contains(), so quotes, % and _ in the target are plain text.
# A sentence's time is when it was said: its meeting's start plus its offset.
TEXT_HITS = """\
WITH hay AS (
  SELECT 'prompt' AS kind, run_id AS id, epoch_ms(started_at) AS ms, prompt AS text,
         NULL::VARCHAR AS type, NULL::VARCHAR AS file, NULL::INTEGER AS line
    FROM agent_runs WHERE prompt_index IS NOT NULL
  UNION ALL
  SELECT 'commit', hash, epoch_ms(committed_at), concat_ws(chr(10), subject, body), NULL, NULL, NULL
    FROM commits
  UNION ALL
  SELECT 'error', error_id, epoch_ms(occurred_at), message, exc_type, file, line
    FROM errors
  UNION ALL
  SELECT 'segment', s.segment_id, epoch_ms(m.started_at) + CAST(round(s.start_s * 1000) AS BIGINT), s.text,
         NULL, NULL, NULL
    FROM segments s JOIN meetings m ON m.meeting_id = s.meeting_id
  UNION ALL
  SELECT 'task', task_id, epoch_ms(created_at), title, NULL, NULL, NULL
    FROM tasks)
SELECT kind, id, ms, text, type, file, line FROM hay
WHERE list_bool_and(list_transform($words, lambda w: contains(lower(text), lower(w))))
ORDER BY ms DESC NULLS LAST, kind, id
LIMIT $max_rows"""

# Log records are tables only, in both engines: they are not in the links file, since 100,000 of
# them cost 7 s of graph build (tool calls stay out for the same reason). So every fact about a
# record below is SQL for Cypher too; from the commit its line blames on, the engine walks as before.

# The newest log record when $prefix is "", or the exact resolved id when $prefix names one.
LOG_FACTS_SQL = """\
SELECT l.log_id AS id, epoch_ms(l.logged_at) AS ms, l.level, l.logger, l.message, l.exc, l.git_sha AS sha,
  l.dirty, l.file, l.line, l.function, l.text, l.launch_id AS launch, l.pid, l.seq, l.blame_commit,
  c.hash AS blamed
FROM logs l
LEFT JOIN commits c ON c.hash = l.blame_commit
WHERE $prefix = '' OR l.log_id = $prefix
ORDER BY l.logged_at DESC, l.source_line DESC, l.log_id DESC LIMIT 1"""

# What the same process of the same launch logged before an error: its seq is one counter shared
# by errors and logs, so a smaller seq is exactly "before". The count is taken before the LIMIT.
LOGGED_BEFORE_SQL = """\
SELECT count(*) OVER () AS n, log_id AS id, epoch_ms(logged_at) AS ms, level, logger, message, exc, file, line
FROM logs
WHERE launch_id = $launch AND pid = $pid AND seq < $seq
ORDER BY seq DESC, log_id DESC LIMIT $max_rows"""

# Log records a text target matches, in message or exc, with TEXT_HITS's matching; then one hit
# per call site, so "invoice 101" and "invoice 102" from one line are one hit. A record a library
# made names no line: there, and only there, its level, logger and message stand in for the site. Kept apart from
# TEXT_HITS: records are always newer than the prompts and commits that built the code, and would
# take all of its places.
LOG_HITS = """\
WITH hit AS (
  SELECT log_id, logged_at, source_line, level, logger, message, exc, file, line,
    count(*) OVER site AS n,
    row_number() OVER (site ORDER BY logged_at DESC, source_line DESC, log_id DESC) AS r
  FROM logs
  WHERE list_bool_and(list_transform($words, lambda w: contains(lower(concat_ws(chr(10), message, exc)), lower(w))))
  WINDOW site AS (PARTITION BY file, line, CASE WHEN file IS NULL THEN [level, logger, message] END))
SELECT log_id AS id, epoch_ms(logged_at) AS ms, level, logger, message, exc, file, line, n AS count
FROM hit WHERE r = 1
ORDER BY logged_at DESC, source_line DESC, log_id DESC
LIMIT $max_rows"""


class UserError(Exception):
    """A mistake the user can fix; the command line prints it as one line and exits 2."""


@dataclass
class Sources:
    """What one answer reads: the tables always, the links file for the Cypher engine."""
    project: Project
    engine: str
    con: duckdb.DuckDBPyConnection
    g: relate.Connection | None
    queries: list[dict] = field(default_factory=list)
    query_ms: float = 0.0

    def cypher(self, query: str, params: dict) -> list[dict]:
        t = time.perf_counter()
        rows = [dict(r) for r in self.g.execute(query, params)]
        self.query_ms += (time.perf_counter() - t) * 1000
        self.queries.append({"engine": "cypher", "query": query, "params": params})
        return rows

    def sql(self, query: str, params: dict) -> list[dict]:
        t = time.perf_counter()
        cur = self.con.execute(query, params)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        self.query_ms += (time.perf_counter() - t) * 1000
        self.queries.append({"engine": "sql", "query": query, "params": params})
        return rows


# ---- the engines ------------------------------------------------------------------
#
# facts(src, commit_hash, path) returns, for a commit (commit_hash given):
#   {"commit": {"hash", "short", "ms", "subject"} or None when the commit is not in the store,
#    "made": {"session": {"id", "date", "prompts"}, "rule", "run_id", "tool_call_id"} or None,
#    "runs": [{"id", "index", "ms"}]   the session's human prompts (index not null) at or before
#                                      the commit (meetings.by_commit), by index; [] without a session,
#    "continues": [{"id", "via"}]      sessions the session CONTINUES, by id,
#    "changed": [path]                 files the commit CHANGED, sorted,
#    "edited": [{"run_id", "index", "n", "first_ms", "last_ms", "tool_calls": [id]}]
#                                      the session's EDITED relationships to path, by first_ms then
#                                      run id; [] when path is None or there is no session}
# and for a line not committed yet (commit_hash None):
#   {"file_edits": [{"session", "run_id", "index", "n", "first_ms", "last_ms", "tool_calls": [id]}]}
#                                      every run's EDITED relationship to path, newest last_ms
#                                      first, then run id; at most MAX_EDITS.
# run_facts(src, run_id) returns, for one run:
#   {"session": {"id", "date", "prompts"} or None when the run has no session,
#    "index", "ms",
#    "commits": [{"hash", "short", "ms", "subject"}]   commits the session MADE at or after the
#                                                      run's start (meetings.by_commit), oldest first;
#                                                      at most MAX_COMMITS}
# error_facts(src, prefix) returns, for the newest error whose id starts with prefix ("" for any),
#   {"id", "ms", "type", "message", "sha", "dirty",
#    "file", "line", "function"   the innermost frame inside the repo, as AT holds it, or None,
#    "blamed"                     the commit it BLAMES, or None,
#    "matches"}                   how many errors the prefix matches
#   or None when no error matches.
# commit_tasks(src, commit_hash) returns the tasks the commit is FOR or that a run CITES whose
#   session MADE the commit and which started at or before it:
#   [{"id", "title", "ms", "segment", "speaker", "start_s", "text"   the segment's, None when it is
#                                                                    in no stored meeting,
#     "meeting", "meeting_title", "meeting_ms", "via": "commit" | "prompt" | "both"}]
#   oldest task first, then by id.
# task_facts(src, task_id) returns that task's fields as above without "via", and
#   "runs": [{"id", "ms"}]       the runs that CITE it, newest first, then by id,
#   "commits": [{"hash", "ms", "via"}]   the commits FOR it or MADE by the session of a run that
#                                        cites it, at or after the run's start; newest first, then
#                                        by hash,
#   or None when there is no such task.
# segment_facts(src, segment_id) returns, for one sentence of a stored meeting,
#   {"id", "speaker", "start_s", "text", "meeting", "meeting_title", "meeting_ms",
#    "tasks": [{"id", "title", "ms"}]   the tasks made FROM it, oldest first, then by id}
#   or None when no stored meeting SAID it.
# A log record has no engine function: its facts are SQL in both (LOG_FACTS_SQL), and from the
# commit its line blames on, facts above take over.
# Times are epoch milliseconds, UTC. Engines record their queries through src.cypher or src.sql.

def _commit_facts(rows: list[dict]) -> dict:
    """The facts for a commit from the one row either engine's query returns."""
    if not rows:
        return {"commit": None, "made": None, "runs": [], "continues": [], "changed": [], "edited": []}
    r = rows[0]
    made = None
    if r["session"] is not None:
        made = {"session": {"id": r["session"], "date": r["date"], "prompts": r["prompts"]},
                "rule": r["rule"], "run_id": r["run_id"], "tool_call_id": r["tool_call_id"]}
    return {
        "commit": {"hash": r["hash"], "short": r["short"], "ms": r["ms"], "subject": r["subject"]},
        "made": made,
        "runs": [{"id": x["id"], "index": x["index"], "ms": x["ms"]} for x in r["runs"]],
        "continues": [{"id": x["id"], "via": x["via"]} for x in r["continues"]],
        "changed": list(r["changed"]),
        "edited": [{k: x[k] for k in ("run_id", "index", "n", "first_ms", "last_ms")}
                   | {"tool_calls": list(x["tool_calls"])} for x in r["edited"]],
    }


def _file_edits(rows: list[dict]) -> dict:
    return {"file_edits": [{k: x[k] for k in ("session", "run_id", "index", "n", "first_ms", "last_ms")}
                           | {"tool_calls": list(x["tool_calls"])} for x in rows]}


def _run_facts(rows: list[dict]) -> dict:
    if not rows:
        return {"session": None, "index": None, "ms": None, "commits": []}
    r = rows[0]
    return {"session": {"id": r["session"], "date": r["date"], "prompts": r["prompts"]},
            "index": r["index"], "ms": r["ms"],
            "commits": [{k: c[k] for k in ("hash", "short", "ms", "subject")} for c in r["commits"]]}


def cypher_facts(src: Sources, commit_hash: str | None, path: str | None) -> dict:
    if commit_hash is None:
        return _file_edits(src.cypher(FILE_EDITS, {"path": path, "max_rows": MAX_EDITS}))
    return _commit_facts(src.cypher(COMMIT_FACTS, {"hash": commit_hash, "path": path}))


def sql_facts(src: Sources, commit_hash: str | None, path: str | None) -> dict:
    """The same facts as cypher_facts, from the Parquet views in src.con alone."""
    if commit_hash is None:
        return _file_edits(src.sql(FILE_EDITS_SQL, {"path": path, "max_rows": MAX_EDITS}))
    return _commit_facts(src.sql(COMMIT_FACTS_SQL, {"hash": commit_hash, "path": path}))


def cypher_run_facts(src: Sources, run_id: str) -> dict:
    return _run_facts(src.cypher(RUN_FACTS, {"run": run_id, "max_rows": MAX_COMMITS}))


def sql_run_facts(src: Sources, run_id: str) -> dict:
    return _run_facts(src.sql(RUN_FACTS_SQL, {"run": run_id, "max_rows": MAX_COMMITS}))


def _error_facts(rows: list[dict]) -> dict | None:
    return {k: rows[0][k] for k in ("id", "ms", "type", "message", "sha", "dirty", "file", "line",
                                    "function", "blamed", "matches")} if rows else None


def cypher_error_facts(src: Sources, prefix: str) -> dict | None:
    return _error_facts(src.cypher(ERROR_FACTS, {"prefix": prefix}))


def sql_error_facts(src: Sources, prefix: str) -> dict | None:
    return _error_facts(src.sql(ERROR_FACTS_SQL, {"prefix": prefix}))


TASK_FIELDS = ("id", "title", "ms", "segment", "speaker", "start_s", "text", "meeting", "meeting_title",
               "meeting_ms")


def _via(by_commit: bool, by_prompt: bool) -> str:
    return "both" if by_commit and by_prompt else "commit" if by_commit else "prompt"


def _commit_tasks(rows: list[dict]) -> list[dict]:
    # The tasks the commit's own message names come first, so a session that cited older tasks
    # in its prompts cannot push them out of the MAX_TASKS shown.
    rows = sorted(rows, key=lambda r: (not r["by_commit"], r["ms"], r["id"]))
    return [{k: r[k] for k in TASK_FIELDS} | {"via": _via(r["by_commit"], r["by_prompt"])} for r in rows]


def _task_facts(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    r = rows[0]
    commits: dict[str, dict] = {}
    for kind, found in (("commit", r["for_commits"]), ("prompt", r["made_commits"])):
        for c in found:
            have = commits.setdefault(c["hash"], {"hash": c["hash"], "ms": c["ms"], "via": kind})
            if have["via"] != kind:
                have["via"] = "both"
    runs = {x["id"]: {"id": x["id"], "ms": x["ms"]} for x in r["runs"]}
    return ({k: r[k] for k in TASK_FIELDS}
            | {"runs": sorted(runs.values(), key=lambda x: (-x["ms"], x["id"])),
               "commits": sorted(commits.values(), key=lambda x: (-x["ms"], x["hash"]))})


def cypher_commit_tasks(src: Sources, commit_hash: str) -> list[dict]:
    return _commit_tasks(src.cypher(COMMIT_TASKS, {"hash": commit_hash}))


def sql_commit_tasks(src: Sources, commit_hash: str) -> list[dict]:
    return _commit_tasks(src.sql(COMMIT_TASKS_SQL, {"hash": commit_hash}))


def cypher_task_facts(src: Sources, task_id: str) -> dict | None:
    return _task_facts(src.cypher(TASK_FACTS, {"task": task_id}))


def sql_task_facts(src: Sources, task_id: str) -> dict | None:
    return _task_facts(src.sql(TASK_FACTS_SQL, {"task": task_id}))


def _segment_facts(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    r = rows[0]
    return ({k: r[k] for k in ("id", "speaker", "start_s", "text", "meeting", "meeting_title", "meeting_ms")}
            | {"tasks": sorted(({"id": t["id"], "title": t["title"], "ms": t["ms"]} for t in r["tasks"]),
                               key=lambda t: (t["ms"], t["id"]))})


def cypher_segment_facts(src: Sources, segment_id: str) -> dict | None:
    return _segment_facts(src.cypher(SEGMENT_FACTS, {"segment": segment_id}))


def sql_segment_facts(src: Sources, segment_id: str) -> dict | None:
    return _segment_facts(src.sql(SEGMENT_FACTS_SQL, {"segment": segment_id}))


FACTS = {"cypher": cypher_facts, "sql": sql_facts}
RUN_FACTS_BY_ENGINE = {"cypher": cypher_run_facts, "sql": sql_run_facts}
ERROR_FACTS_BY_ENGINE = {"cypher": cypher_error_facts, "sql": sql_error_facts}
COMMIT_TASKS_BY_ENGINE = {"cypher": cypher_commit_tasks, "sql": sql_commit_tasks}
TASK_FACTS_BY_ENGINE = {"cypher": cypher_task_facts, "sql": sql_task_facts}
SEGMENT_FACTS_BY_ENGINE = {"cypher": cypher_segment_facts, "sql": sql_segment_facts}


# ---- deciding what the target is ------------------------------------------------------

def _git(project: Project, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(project.repo), *args], capture_output=True,
                          text=True, errors="replace")


def _unquote(s: str) -> str:
    """A path as git prints it in blame and diff headers: C-quoted when it has non-ASCII bytes
    (unless core.quotePath=false), a quote, a backslash or a control character."""
    return codecs.escape_decode(s[1:-1].encode())[0].decode("utf-8", "replace") if s.startswith('"') else s


def _tracked(project: Project, raw: str) -> tuple[str | None, str | None]:
    """raw as a path relative to the repo root, and what it is there.

    ("rel", "tracked") for a file git tracks; (None, "untracked") for a file that exists but git
    does not track; ("rel", "gone") for a path in the repo's history that is not in the working
    tree; (None, None) when raw names nothing, so the target is text.
    """
    repo = os.path.realpath(project.repo)
    found = None
    outside = False
    gone = None
    # The current directory first: a path copied from an editor or a shell in a subdirectory.
    for base in (os.getcwd(), repo):
        full = os.path.normpath(os.path.join(base, raw))
        rel = os.path.relpath(os.path.realpath(os.path.dirname(full)), repo)
        if rel == ".." or rel.startswith(".." + os.sep):
            outside = outside or os.path.isfile(full)
            continue
        rel = os.path.normpath(Path(rel, os.path.basename(full))).replace(os.sep, "/")
        if os.path.isfile(full):
            out = _git(project, "-c", "core.quotePath=false", "ls-files", "-z", "--", f":(literal){rel}")
            if rel in out.stdout.split("\0"):
                return rel, "tracked"
            found = "untracked"
        elif gone is None and not os.path.isdir(full):
            out = _git(project, "log", "-1", "--format=%H", "--", f":(literal){rel}")
            if out.returncode == 0 and out.stdout.strip():
                gone = rel
    if found:
        return None, found
    if gone:
        return gone, "gone"
    # Last: a file of that name outside the repo says nothing against the repo's own history.
    return (None, "untracked") if outside else (None, None)


def _commit_matches(project: Project, prefix: str) -> list[str]:
    parquet = store.literal(str(project.tables / "commits.parquet"))
    rows = duckdb.execute(f"SELECT hash FROM read_parquet({parquet}) WHERE starts_with(hash, ?) ORDER BY hash",
                          [prefix.lower()]).fetchall()
    return [r[0] for r in rows]


def _task_matches(project: Project, prefix: str) -> list[str]:
    parquet = store.literal(str(project.tables / "tasks.parquet"))
    rows = duckdb.execute(f"SELECT task_id FROM read_parquet({parquet}) WHERE starts_with(task_id, ?) "
                          "ORDER BY task_id", [prefix]).fetchall()
    return [r[0] for r in rows]


def _log_matches(project: Project, prefix: str) -> tuple[int, str | None]:
    """How many log records the prefix matches, and the first id; an exact id wins over longer
    ids that start with it."""
    parquet = store.literal(str(project.tables / "logs.parquet"))
    if duckdb.execute(f"SELECT 1 FROM read_parquet({parquet}) WHERE log_id = ? LIMIT 1", [prefix]).fetchone():
        return 1, prefix
    return duckdb.execute(f"SELECT count(*), min(log_id) FROM read_parquet({parquet}) WHERE starts_with(log_id, ?)",
                          [prefix]).fetchone()


# ---- what the raw files hold that the store does not -------------------------------------
# Read straight from the files and the tables, never through Sources, so no query is recorded.

def _stored(project: Project, table: str, column: str, id_: str) -> bool:
    parquet = store.literal(str(project.tables / f"{table}.parquet"))
    return duckdb.execute(f"SELECT count(*) FROM read_parquet({parquet}) WHERE {column} = ?",
                          [id_]).fetchone()[0] > 0


def _in_raw(path: Path, prefix: str, exact: bool = False) -> bool:
    """Whether the hook's file at path holds a record whose id starts with (or equals, when exact)
    prefix. A byte search for an entry start with any JSON spacing, so even a large logs.jsonl is
    not parsed."""
    if not path.is_file() or path.stat().st_size == 0:
        return False
    tail = '"' if exact else ""
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        return re.search((errors.ID_START + re.escape(prefix) + tail).encode(), m) is not None


def _unstored(name: str, file: str) -> str:
    return f"{name} is in {file} but not in the store; run echtpy ingest"


def _epoch_ms(t: datetime) -> int:
    """t in epoch milliseconds as DuckDB's epoch_ms gives them: rounded, half away from zero."""
    us = (t - datetime(1970, 1, 1)) // timedelta(microseconds=1)
    ms, rest = divmod(abs(us), 1000)
    return (ms + (rest >= 500)) * (1 if us >= 0 else -1)


def _newest_raw_error(project: Project) -> str | None:
    """The id of the newest error in errors.jsonl, as ingest would store it (a repeated id keeps
    its last line) and as both engines order them: by the millisecond, then the later line.
    Errors are few, so the file is read whole."""
    if not project.errors_log.is_file():
        return None
    rows = {r["error_id"]: r for r in errors.read(project.errors_log, errors.parse, errors.ENTRY_START,
                                                  report=False)}
    newest = max(rows.values(), key=lambda r: (_epoch_ms(r["occurred_at"]), r["source_line"]), default=None)
    return newest and newest["error_id"]


def _log_row(raw: str) -> dict | None:
    """One line of logs.jsonl as ingest reads it, or None for a line ingest skips."""
    try:
        return logs.parse(raw, 0)
    except errors.BAD_LINE:
        # The same recovery as ingest's: a whole record appended to a line cut off mid-write.
        entry = errors.last_entry(raw, logs.ENTRY_START)
        if entry is None:
            return None
        try:
            return logs.parse(entry, 0)
        except errors.BAD_LINE:
            return None


def _last_raw_log(project: Project) -> str | None:
    """The id of the last record in logs.jsonl that ingest would read, or None. The file is read
    from its end, TAIL_READ bytes at a time, so a large one is not read whole: an app killed
    mid-write leaves a last line that holds no record, and the one before it is the last."""
    path = project.logs_log
    if not path.is_file():
        return None
    with path.open("rb") as f:
        end, rest = f.seek(0, os.SEEK_END), b""
        while end > 0:
            start = max(0, end - TAIL_READ)
            f.seek(start)
            lines = (f.read(end - start) + rest).split(b"\n")
            # The first piece can start mid-line, unless the read starts the file: keep it for the next.
            rest = lines.pop(0) if start > 0 else b""
            for raw in reversed(lines):
                if (row := _log_row(raw.decode("utf-8", "replace"))) is not None:
                    return row["log_id"]
            end = start
    return None


def newer_logs(project: Project) -> bool:
    """Whether the last record in logs.jsonl is missing from the store, so `why log` answers an
    older one."""
    last = _last_raw_log(project)
    return last is not None and not _stored(project, "logs", "log_id", last)


def _unstored_commit(project: Project, target: str) -> str | None:
    """Why git knows the commit target names while the store does not, or None when git does not
    know it either, or knows it only as an amended-away commit named by fewer than 7 letters. A
    branch or tag made of hex letters (cafe) names some other commit: not this."""
    out = _git(project, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{target}^{{commit}}")
    h = out.stdout.strip()
    if out.returncode != 0 or not h.startswith(target.lower()):
        return None
    # Ingest stores what `git log --all` lists; a commit amended or rebased away is not listed.
    if h in _git(project, "rev-list", "--all").stdout.split():
        return f"commit {h[:7]} is in git but not in the store; run echtpy ingest"
    # Below git's 7-letter short id a hex word (beef, 2026) is likelier a search than a commit
    # nobody can see any more, and unreachable commits pile up with every amend.
    if len(target) < 7:
        return None
    return (f"commit {h[:7]} is in git but no longer in the history (amended or rebased away), "
            "so ingest does not store it")


def resolve(project: Project, target: str) -> dict:
    """What the target names: {"kind": "error" | "log" | "task" | "line" | "commit" | "text", ...}.

    A line carries "path" (relative to the repo root) and "line"; a commit carries "hash"; a
    task carries "task"; a log record carries "log", its whole id, or "" for "log", the newest.
    Anything shaped like an error, task or log record id or its prefix must name one; other text
    that starts with err_, task_ or log_ (err_code, log_level) is searched as text, and a
    file:line names a line.

    What git, errors.jsonl or tasks.jsonl holds and the store lacks is refused with "run echtpy
    ingest": a commit, the newest error, an id. Text search answers from the last ingest.
    """
    if target == "error" or re.fullmatch(r"err_[0-9a-f]{0,16}", target):
        # `why error` would explain an older error than the newest one the app wrote.
        newest = _newest_raw_error(project) if target == "error" else None
        if newest and not _stored(project, "errors", "error_id", newest):
            raise UserError(f"the newest error in {project.errors_log.name}, {newest}, is not in the store; "
                            "run echtpy ingest")
        return {"kind": "error", "target": target}
    if target == "log":
        return {"kind": "log", "target": target, "log": ""}
    if re.fullmatch(r"log_[0-9a-f]{0,16}", target):
        n, first = _log_matches(project, target)
        if (not n and _in_raw(project.logs_log, target)) or (n and first != target and _in_raw(project.logs_log, target, exact=True)):
            raise UserError(_unstored(target, project.logs_log.name))
        if not n:
            raise UserError(f"no log record {target} in the store")
        if n > 1:
            raise UserError(f"log prefix {target} is ambiguous: it matches {n} log records")
        return {"kind": "log", "target": target, "log": first}
    if re.fullmatch(r"task_[0-9a-f]{0,8}", target):
        ids = _task_matches(project, target)
        if not ids and any(r["task_id"].startswith(target) for r in meetings.read_tasks(project)[0]):
            raise UserError(_unstored(target, meetings.TASKS_FILE))
        if not ids:
            raise UserError(f"no task {target} in the store")
        if len(ids) > 1:
            raise UserError(f"task prefix {target} is ambiguous: it matches {len(ids)} tasks")
        return {"kind": "task", "target": target, "task": ids[0]}
    # A signed number, so "app.py:-1" is a line out of range and not a phrase to search for.
    m = re.fullmatch(r"(.*\S):([-+]?\d+)", target)
    if m:
        path, state = _tracked(project, m.group(1))
        if state == "tracked":
            return {"kind": "line", "target": target, "path": path, "line": int(m.group(2))}
        if state == "untracked":
            raise UserError(f"{m.group(1)} is not a file tracked by git")
        if state == "gone":
            raise UserError(f"{path} is in the git history but not in the working tree")
    if re.fullmatch(r"[0-9a-fA-F]{4,64}", target):
        hashes = _commit_matches(project, target)
        if len(hashes) == 1:
            return {"kind": "commit", "target": target, "hash": hashes[0]}
        if len(hashes) > 1:
            raise UserError(f"commit prefix {target} is ambiguous: it matches {len(hashes)} commits")
        if why_not := _unstored_commit(project, target):
            raise UserError(why_not)
    return {"kind": "text", "target": target}


# ---- the shared steps --------------------------------------------------------------------

def blame(project: Project, path: str, line: int) -> dict:
    """The commit that wrote the line in the working tree (None if not committed), the path that
    commit wrote the line under (an older name when the file was renamed since) and its text."""
    lines = (project.repo / path).read_bytes().decode(errors="replace").splitlines()
    if not 1 <= line <= len(lines):
        raise UserError(f"{path} has {len(lines)} lines; line {line} is out of range")
    return _blame_at(project, None, path, line)


def line_at(project: Project, sha: str, path: str, line: int) -> str | None:
    """The text of path:line at commit sha, or None when git does not have it."""
    out = _git(project, "show", f"{sha}:{path}")
    lines = out.stdout.splitlines()
    return lines[line - 1] if out.returncode == 0 and 1 <= line <= len(lines) else None


# ---- the history of a line --------------------------------------------------------------

def _blame_at(project: Project, rev: str | None, path: str, line: int) -> dict:
    """Who wrote path:line at rev (the working tree when None): the commit (None if not committed),
    the line's number and path in that commit's version, and its text."""
    out = _git(project, "blame", "--porcelain", "-L", f"{line},{line}", *([rev] if rev else []), "--", path)
    if out.returncode != 0:
        raise UserError(f"git blame failed on {path}:{line}: {out.stderr.strip()}")
    head, *rest = out.stdout.splitlines()
    h, number = head.split()[:2]
    found = next((_unquote(x[len("filename "):]) for x in rest if x.startswith("filename ")), path)
    text = next(x[1:] for x in rest if x.startswith("\t"))
    # Git marks an uncommitted line with zeros at the repo's hash length: 40, or 64 for SHA-256.
    return {"hash": h if h.strip("0") else None, "number": int(number), "path": found, "text": text}


def _hunks(project: Project, commit_hash: str, path: str) -> tuple[str | None, list[dict]]:
    """The path path had in the commit's parent (None when the commit added it), and the
    commit's hunks in that file: {"old", "new", "removed": [text], "added": [text]}."""
    out = _git(project, "diff-tree", "-p", "-U0", "-M", "--no-color", "--root", commit_hash)
    old, hunks, ours, header = None, [], False, False
    for x in out.stdout.splitlines():
        if x.startswith("diff --git "):
            if ours:
                break
            old, hunks, header = None, [], True
        elif header and x.startswith("--- "):
            # The tab first: a quoted name with a space ends in a quote and then a tab.
            name = _unquote(x[4:].rstrip("\t"))
            old = None if name == "/dev/null" else name[2:]  # drop "a/"
        elif header and x.startswith("+++ "):
            name = _unquote(x[4:].rstrip("\t"))
            ours = name != "/dev/null" and name[2:] == path  # drop "b/"
        elif x.startswith("@@ "):
            header = False
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", x)
            hunks.append({"old": int(m.group(1)), "new": int(m.group(2)), "removed": [], "added": []})
        elif ours and not header and x[:1] in ("-", "+"):
            hunks[-1]["removed" if x[0] == "-" else "added"].append(x[1:])
    return (old, hunks) if ours else (None, [])


def _earlier(text: str, removed: list[str], added: list[str], offset: int) -> int | None:
    """Which removed line is the earlier version of the added line at offset, or None.

    A hunk that swapped one line for one line swapped that line. Otherwise the most similar
    removed line, the same offset on a tie, if it is at least SIMILAR alike.
    """
    if len(removed) == 1 and len(added) == 1:
        return 0
    scores = [SequenceMatcher(None, text.strip(), r.strip()).ratio() for r in removed]
    best = max(scores)
    if best < SIMILAR:
        return None
    return offset if offset < len(scores) and scores[offset] == best else scores.index(best)


def walk_history(project: Project, path: str, line: int) -> tuple[list[dict], str]:
    """The versions of path:line, newest first, each {"hash", "number", "path", "text"} as in the
    commit that wrote it, and how the walk ended: "uncommitted" (no versions), "new" (the oldest
    commit replaced nothing), "unlike" (it replaced lines, none like this one), "merge" (the
    oldest is a merge commit), "lost" (the line is not in the commit's diff) or "cap"."""
    v = _blame_at(project, None, path, line)
    if v["hash"] is None:
        return [], "uncommitted"
    versions = [v]
    while True:
        parents = _git(project, "rev-list", "--parents", "-n", "1", v["hash"]).stdout.split()[1:]
        if len(parents) > 1:
            return versions, "merge"
        old, hunks = _hunks(project, v["hash"], v["path"])
        hunk = next((h for h in hunks if h["new"] <= v["number"] < h["new"] + len(h["added"])), None)
        if hunk is None:
            return versions, "lost"
        if not hunk["removed"]:
            return versions, "new"
        i = _earlier(v["text"], hunk["removed"], hunk["added"], v["number"] - hunk["new"])
        if i is None:
            return versions, "unlike"
        if len(versions) == MAX_HISTORY:
            return versions, "cap"
        v = _blame_at(project, parents[0], old, hunk["old"] + i)
        versions.append(v)


def _utc(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def _iso(ms: int | None) -> str | None:
    return None if ms is None else _utc(ms).strftime("%Y-%m-%dT%H:%M:%SZ")


def _prompt_texts(src: Sources, run_ids: list[str]) -> dict[str, str]:
    # The links file keeps only the first 200 characters of a prompt; the table has it whole.
    if not run_ids:
        return {}
    rows = src.sql("SELECT run_id, prompt FROM agent_runs WHERE list_contains($ids, run_id)", {"ids": run_ids})
    return {r["run_id"]: r["prompt"] for r in rows}


def _written(tool_input: str | None) -> list[str]:
    """Every text a file tool's input writes."""
    try:
        args = json.loads(tool_input or "")
    except ValueError:
        return []
    if not isinstance(args, dict):
        return []
    out = [args.get(k) for k in ("new_string", "content", "new_source")]
    edits = args.get("edits")
    if isinstance(edits, list):
        out += [e.get("new_string") for e in edits if isinstance(e, dict)]
    return [s for s in out if isinstance(s, str)]


def _nonspace(s: str) -> int:
    return len("".join(s.split()))


def _whole(line: str, parts: list[str]) -> bool:
    """Whether one line of a written text is the file line, leading and trailing whitespace aside."""
    needle = line.strip()
    return any(p.strip() == needle for p in parts)


def _wrote(line: str, written: str) -> bool:
    """Whether an edit-tool text wrote line, the file line as it is. The whole line counts only when
    one line of the text is that line, indentation aside, not when it sits inside a longer written
    line. An Edit replaces a span inside the file, so the line is a prefix and its text's first
    line as written, or its last line as written and a suffix, or a text of one line sits inside
    it; such a fragment counts only when it is long enough (MIN_FRAGMENT). A fragment keeps its own
    whitespace: an indented statement does not end an assignment, nor start a line without that
    indentation."""
    parts = written.split("\n")
    if _whole(line, parts):
        return True
    first, last = parts[0], parts[-1]

    def enough(fragment: str) -> bool:
        n = _nonspace(fragment)
        return n >= MIN_FRAGMENT and 2 * n >= _nonspace(line)

    if len(parts) == 1:
        return enough(first) and first in line
    return (enough(first) and line.endswith(first)) or (enough(last) and line.startswith(last))


def _by_commit(t: int, commit_ms: int) -> bool:
    """Whether the transcript time t is at or before the commit: before the end of the
    commit's whole second, as meetings.by_commit says in Cypher and SQL."""
    return t < commit_ms + 1000


def exact_edit(src: Sources, text: str, edited: list[dict], commit_ms: int) -> dict:
    """The latest edit-tool call of the session that wrote the line's text, or why there is none.
    text is the file line as it is, whitespace and all."""
    none = {"found": False, "reason": None, "run_id": None, "index": None, "tool": None, "tool_call_id": None}
    no_edit = none | {"reason": "the session made no edit-tool change to this file; "
                                "a shell command may have written it"}
    needle = text.strip()
    if len("".join(needle.split())) < MIN_MATCH:
        return none | {"reason": f"the line is too short to match: fewer than {MIN_MATCH} non-space characters"}
    before = [e for e in edited if _by_commit(e["first_ms"], commit_ms)]
    if not before:
        return no_edit
    run_of = {t: e for e in before for t in e["tool_calls"]}
    # A run that started editing before the commit can edit on after it; those calls did not
    # write the committed line. A call that failed wrote nothing; a call with no result (NULL) counts.
    rows = [r for r in src.sql(f"""SELECT id, tool_name, tool_input, success FROM tool_calls
                                   WHERE list_contains($ids, id) AND {meetings.by_commit("epoch_ms(started_at)", "$ms")}
                                   ORDER BY started_at DESC, id DESC""", {"ids": list(run_of), "ms": commit_ms})
            if r["success"] is not False]
    if not rows:
        return no_edit
    # An edit that wrote the whole line wins over a later one that only wrote a piece found in it.
    for wrote in (lambda s: _whole(text, s.split("\n")), lambda s: _wrote(text, s)):
        for r in rows:
            if any(wrote(s) for s in _written(r["tool_input"])):
                e = run_of[r["id"]]
                return {"found": True, "reason": None, "run_id": e["run_id"], "index": e["index"],
                        "tool": r["tool_name"], "tool_call_id": r["id"]}
    n = len(rows)
    return none | {"reason": f"the session edited the file {n} time{'' if n == 1 else 's'} "
                             "but none wrote this text"}


def _commit_part(src: Sources, facts: dict) -> dict:
    """The answer's fields for a commit, from the engine's facts."""
    c, made = facts["commit"], facts["made"]
    texts = _prompt_texts(src, [r["id"] for r in facts["runs"]])
    by = None
    if made:
        ids = [r["id"] for r in facts["runs"]]
        # The run named by MADE, if it is a human prompt; else the last prompt before the commit.
        by = made["run_id"] if made["run_id"] in ids else (ids[-1] if ids else None)
    prompts = [{"run_id": r["id"], "index": r["index"], "time": _iso(r["ms"]), "text": texts.get(r["id"]),
                "made_commit": r["id"] == by} for r in facts["runs"]]
    made_by = next(({"run_id": p["run_id"], "index": p["index"]} for p in prompts if p["made_commit"]), None)
    tasks = COMMIT_TASKS_BY_ENGINE[src.engine](src, c["hash"])
    # The body is read only for a commit no session is tied to, where it is the one reason the store
    # holds; "body" is null for a tied commit even when it has one, and for an empty body.
    body = None if made else next((r["body"] for r in src.sql("SELECT body FROM commits WHERE hash = $hash",
                                                              {"hash": c["hash"]})), None)
    return {
        "commit": {"hash": c["hash"], "short": c["short"], "time": _iso(c["ms"]), "subject": c["subject"],
                   "body": body},
        "session": made and made["session"],
        "made": made and {"rule": made["rule"], "run_id": made["run_id"], "tool_call_id": made["tool_call_id"]},
        "prompts": prompts,
        "made_by": made_by,
        "continues": [{"session": x["id"], "via": x["via"]} for x in facts["continues"]],
        "changed": {"count": len(facts["changed"]), "files": facts["changed"]},
        "tasks": [_task(t) | {"via": t["via"]} for t in tasks],
    }


def _meeting(t: dict) -> dict | None:
    """A meeting as the answer shows it, from the engine's meeting fields."""
    return None if t["meeting"] is None else {
        "id": t["meeting"], "title": t["meeting_title"],
        "date": None if t["meeting_ms"] is None else _utc(t["meeting_ms"]).strftime("%Y-%m-%d")}


def _task(t: dict) -> dict:
    """A task as the answer shows it, from the engine's task fields."""
    return {"id": t["id"], "title": t["title"],
            "segment": None if t["segment"] is None else
            {"id": t["segment"], "speaker": t["speaker"], "start_s": t["start_s"], "text": t["text"]},
            "meeting": _meeting(t)}


def _empty(target: dict, engine: str) -> dict:
    return {"target": target["target"], "kind": target["kind"], "engine": engine, "error": None, "log": None,
            "line": None, "commit": None, "session": None, "made": None, "prompts": [], "made_by": None,
            "continues": [], "changed": None, "tasks": [], "exact_edit": None, "edits": None, "hits": None,
            "log_hits": None}


def _prompt_hit(src: Sources, hit: dict) -> dict:
    facts = RUN_FACTS_BY_ENGINE[src.engine](src, hit["id"])
    return {"run_id": hit["id"], "index": facts["index"], "text": hit["text"], "session": facts["session"],
            "commits": [{"hash": c["hash"], "short": c["short"], "time": _iso(c["ms"]), "subject": c["subject"]}
                        for c in facts["commits"]]}


def _log_record(r: dict) -> dict:
    """A log record in short form, from a row with its fields."""
    return {"id": r["id"], "time": _iso(r["ms"]), "level": r["level"], "logger": r["logger"],
            "message": r["message"], "exc": r["exc"], "file": r["file"], "line": r["line"]}


def text_answer(src: Sources, target: str) -> dict:
    """The answer for a text target: hits over human prompts, commit messages, errors, meeting
    sentences and task titles, and apart from them log hits over log records.

    Every word of the target must appear, in any case. At most MAX_HITS, newest first; at most
    MAX_LOG_HITS call sites, each with its newest record and how many it logged that matched.
    """
    out = _empty({"kind": "text", "target": target}, src.engine)
    rows = src.sql(TEXT_HITS, {"words": target.split(), "max_rows": MAX_HITS})
    hits = []
    for h in rows:
        hit = {"kind": h["kind"], "id": h["id"], "time": _iso(h["ms"])}
        if h["kind"] == "prompt":
            hit |= _prompt_hit(src, h)
        elif h["kind"] == "commit":
            hit |= _commit_part(src, FACTS[src.engine](src, h["id"], None))
        elif h["kind"] == "segment":
            f = SEGMENT_FACTS_BY_ENGINE[src.engine](src, h["id"])
            hit |= {"segment": {k: f[k] for k in ("id", "speaker", "start_s", "text")}, "meeting": _meeting(f),
                    "tasks": [{"id": t["id"], "title": t["title"]} for t in f["tasks"]]}
        elif h["kind"] == "task":
            f = TASK_FACTS_BY_ENGINE[src.engine](src, h["id"])
            hit |= {"task": _task(f), "cited_by": len(f["runs"]), "made_for": len(f["commits"])}
        else:
            hit |= {"type": h["type"], "message": h["text"], "file": h["file"], "line": h["line"]}
        hits.append(hit)
    out["hits"] = hits
    out["log_hits"] = [_log_record(r) | {"count": r["count"]}
                       for r in src.sql(LOG_HITS, {"words": target.split(), "max_rows": MAX_LOG_HITS})]
    return out


def task_answer(src: Sources, target: dict) -> dict:
    """The answer for a task: its sentence and meeting, the prompts that cite it and the commits
    made for it, each newest first and at most MAX_HITS, as text hits are."""
    f = TASK_FACTS_BY_ENGINE[src.engine](src, target["task"])
    if f is None:
        raise UserError(f"no task {target['target']} in the store")
    out = _empty(target, src.engine)
    runs = f["runs"][:MAX_HITS]
    texts = _prompt_texts(src, [r["id"] for r in runs])
    prompts = [{"kind": "prompt", "id": r["id"], "time": _iso(r["ms"])}
               | _prompt_hit(src, {"id": r["id"], "text": texts.get(r["id"])}) for r in runs]
    commits = [{"kind": "commit", "id": c["hash"], "time": _iso(c["ms"]), "via": c["via"]}
               | _commit_part(src, FACTS[src.engine](src, c["hash"], None)) for c in f["commits"][:MAX_HITS]]
    return out | {"task": _task(f) | {"time": _iso(f["ms"])},
                  "cited_by": {"count": len(f["runs"]), "prompts": prompts},
                  "made_for": {"count": len(f["commits"]), "commits": commits}}


def error_answer(src: Sources, target: str) -> tuple[dict, float]:
    """The answer for "error" (the newest error) or an error id or prefix, and the ms git took.

    The commit is the one the error BLAMES: git blame of the innermost frame inside the repo
    at the version that ran. The exact edit looks for that line's text at that version.
    """
    e = ERROR_FACTS_BY_ENGINE[src.engine](src, "" if target == "error" else target)
    if target != "error" and ((e is None and _in_raw(src.project.errors_log, target))
                              or (e is not None and e["id"] != target and _in_raw(src.project.errors_log, target, exact=True))):
        raise UserError(_unstored(target, src.project.errors_log.name))
    if e is None:
        raise UserError("no errors in the store" if target == "error" else f"no error {target} in the store")
    if target != "error" and e["matches"] > 1:
        raise UserError(f"error prefix {target} is ambiguous: it matches {e['matches']} errors")
    (row,) = src.sql("SELECT frames, blame_commit, launch_id, pid, seq FROM errors WHERE error_id = $id",
                     {"id": e["id"]})
    out = _empty({"kind": "error", "target": target}, src.engine)
    out["error"] = {"id": e["id"], "time": _iso(e["ms"]), "type": e["type"], "message": e["message"],
                    "sha": e["sha"], "dirty": e["dirty"], "file": e["file"], "line": e["line"],
                    "function": e["function"], "frames": json.loads(row["frames"]),
                    "logged_before": _logged_before(src, row["launch_id"], row["pid"], row["seq"])}
    return out, _walk(src, out, out["error"], e["sha"], e["file"], e["line"], e["blamed"], row["blame_commit"])


def _logged_before(src: Sources, launch: str | None, pid: int | None, seq: int | None) -> dict | None:
    """How many records the error's process logged before it in that launch, and the last
    MAX_LOGS of them, oldest first; None for an error an older hook wrote, which says none of it."""
    if launch is None or pid is None or seq is None:
        return None
    rows = src.sql(LOGGED_BEFORE_SQL, {"launch": launch, "pid": pid, "seq": seq, "max_rows": MAX_LOGS})
    return {"count": rows[0]["n"] if rows else 0, "records": [_log_record(r) for r in reversed(rows)]}


def _walk(src: Sources, out: dict, head: dict, sha: str | None, file: str | None, line: int | None,
          blamed: str | None, blame_commit: str | None) -> float:
    """From the line that raised an error or logged a record (head is the answer's "error" or
    "log") on to the commit that wrote it, its session, prompts, tasks and the exact edit, filled
    into out. blamed is the commit ingest blamed if the store has it; blame_commit is the one ingest
    blamed. Returns the ms git took. The exact edit looks for that line's text at that version."""
    if blamed is None and blame_commit:
        # Ingest blamed a commit that git log no longer lists: it was amended or rebased away
        # after the line ran. The line was committed; only its commit is gone from the history.
        head["blame_gone"] = blame_commit
        return 0.0
    if blamed is None:
        # Git can know the version that ran and still blame nothing: the number points at a
        # blank line, past the end or into a file not committed there, so the failing line was
        # never committed. That happens with uncommitted changes, and on a clean tree when the
        # file was new and not yet added, which the hook does not count as a change.
        # The sha is checked so a log line can never pass an option to git.
        if not (file and re.fullmatch(r"[0-9a-f]{4,64}", sha or "")):
            return 0.0
        b0 = time.perf_counter()
        known = _git(src.project, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0
        text = line_at(src.project, sha, file, line) if known else None
        blame_ms = (time.perf_counter() - b0) * 1000
        if known:
            out["line"] = {"path": file, "number": line, "text": text, "commit": None}
        return blame_ms
    b0 = time.perf_counter()
    # The edits are looked up under the path the blamed commit wrote the line in, which a rename
    # since can have changed.
    try:
        v = _blame_at(src.project, sha, file, line)
    except UserError:  # the version that ran is gone from git since ingest
        v = {"path": file, "text": None}
    text, written = v["text"], v["path"]
    blame_ms = (time.perf_counter() - b0) * 1000
    out["line"] = {"path": file, "number": line, "text": text, "commit": blamed}
    facts = FACTS[src.engine](src, blamed, written)
    out |= _commit_part(src, facts)
    if facts["made"] and text is not None:
        out["exact_edit"] = exact_edit(src, text, facts["edited"], facts["commit"]["ms"])
    return blame_ms


def log_answer(src: Sources, target: dict) -> tuple[dict, float]:
    """The answer for "log" (the newest log record) or a log record's id or prefix, and the ms git
    took: the record, then the same walk as an error's from the line that logged it. Its commit is
    the one ingest blamed for that line at the version that ran."""
    rows = src.sql(LOG_FACTS_SQL, {"prefix": target["log"]})
    # The usual first run: ingest before the app logged anything, so newer_logs never gets to warn.
    if not rows and (last := _last_raw_log(src.project)):
        raise UserError(f"the newest record in {src.project.logs_log.name}, {last}, is not in the store; "
                        "run echtpy ingest")
    if not rows:
        raise UserError("no log records in the store")
    r = rows[0]
    out = _empty(target, src.engine)
    out["log"] = {"id": r["id"], "time": _iso(r["ms"]), "level": r["level"], "logger": r["logger"],
                  "message": r["message"], "exc": r["exc"], "sha": r["sha"], "dirty": r["dirty"], "file": r["file"],
                  "line": r["line"], "function": r["function"], "text": r["text"], "launch": r["launch"],
                  "pid": r["pid"], "seq": r["seq"]}
    return out, _walk(src, out, out["log"], r["sha"], r["file"], r["line"], r["blamed"], r["blame_commit"])


def _open(project: Project, engine: str) -> Sources:
    con = duckdb.connect()
    for t in schema.TABLE_NAMES:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet("
                    f"{store.literal(str(project.tables / f'{t}.parquet'))})")
    g = relate.connect(str(project.links), read_only=True) if engine == "cypher" else None
    return Sources(project=project, engine=engine, con=con, g=g)


def history_answer(src: Sources, path: str, line: int) -> dict:
    """The answer's "history" (every version of the line, newest first, with the commit, session
    and prompts behind it) and "history_end" (how the walk ended, as walk_history says)."""
    versions, end = walk_history(src.project, path, line)
    history = []
    for v in versions:
        facts = FACTS[src.engine](src, v["hash"], v["path"])
        if facts["commit"] is None:
            raise UserError(f"commit {v['hash'][:7]} is not in the store; run echtpy ingest")
        history.append({"path": v["path"], "number": v["number"], "text": v["text"]} | _commit_part(src, facts))
    return {"history": history, "history_end": end}


def answer(project: Project, target: str, engine: str = "cypher", history: bool = False) -> dict:
    """The whole answer for target as a plain dict; "queries" holds the engine's queries.

    With history, a line's answer also holds the line's earlier versions (history_answer).
    """
    start = time.perf_counter()
    if not (project.tables / "commits.parquet").is_file():
        raise UserError(f"no store at {project.store} yet; run echtpy ingest first")
    # A view over a table file that is not there fails with DuckDB's own error, so say which.
    missing = next((t for t in schema.TABLE_NAMES if not (project.tables / f"{t}.parquet").is_file()), None)
    if missing:
        raise UserError(f"the store at {project.store} was built by an older echtpy and has no {missing} table; "
                        "run echtpy ingest")
    if engine == "cypher" and not project.links.is_file():
        raise UserError(f"no links file at {project.links}; run echtpy ingest, or answer from the tables with --sql")
    t = resolve(project, target)
    if history and t["kind"] != "line":
        raise UserError(f"--history needs a file:line target; {target} is {'an' if t['kind'] == 'error' else 'a'} "
                        f"{t['kind']}")
    src = _open(project, engine)
    try:
        blame_ms = 0.0
        if t["kind"] == "error":
            out, blame_ms = error_answer(src, target)
        elif t["kind"] == "log":
            out, blame_ms = log_answer(src, t)
        elif t["kind"] == "text":
            out = text_answer(src, target)
        elif t["kind"] == "task":
            out = task_answer(src, t)
        else:
            out = _empty(t, engine)
            path, commit_hash = t.get("path"), t.get("hash")
            if t["kind"] == "line":
                b0 = time.perf_counter()
                b = blame(project, path, t["line"])
                blame_ms = (time.perf_counter() - b0) * 1000
                commit_hash = b["hash"]
                out["line"] = {"path": path, "number": t["line"], "text": b["text"], "commit": commit_hash}
            # A committed line's edits are under the path its commit wrote it in; uncommitted
            # edits are under today's.
            facts = FACTS[engine](src, commit_hash, b["path"] if t["kind"] == "line" and commit_hash else path)
            if commit_hash is None:
                texts = _prompt_texts(src, [e["run_id"] for e in facts["file_edits"]])
                out["edits"] = [{"session": e["session"], "run_id": e["run_id"], "index": e["index"],
                                 "time": _iso(e["last_ms"]), "edits": e["n"], "tool_calls": e["tool_calls"],
                                 "prompt": texts.get(e["run_id"])} for e in facts["file_edits"]]
            else:
                if facts["commit"] is None:
                    raise UserError(f"commit {commit_hash[:7]} is not in the store; run echtpy ingest")
                out |= _commit_part(src, facts)
                if t["kind"] == "line" and facts["made"]:
                    out["exact_edit"] = exact_edit(src, out["line"]["text"], facts["edited"], facts["commit"]["ms"])
            if history:
                out |= history_answer(src, path, t["line"])
        out["ms"] = {"blame": round(blame_ms, 3), "query": round(src.query_ms, 3),
                     "total": round((time.perf_counter() - start) * 1000, 3)}
        out["queries"] = src.queries
        return out
    finally:
        src.con.close()
        if src.g is not None:
            src.g.close()


# ---- text output ----------------------------------------------------------------------------

def _flat(text: str | None) -> str:
    return " ".join((text or "").split())


def _one_line(text: str | None) -> str:
    s = _flat(text)
    return s if len(s) <= SHOWN else s[:SHOWN - 3] + "..."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _minute(iso: str | None) -> str:
    return "time unknown" if iso is None else iso[:10] + " " + iso[11:16] + " UTC"


def _session_line(s: dict) -> str:
    return f"Session {s['id'][:8]}  {s['date']}, {_plural(s['prompts'], 'prompt')}"


def _error_head(id_: str, type_: str | None, message: str | None, time_: str | None) -> str:
    # As Python prints an exception: "Type: message", or the type alone when the message is empty.
    what = type_ or "error"
    if message:
        what += f": {_one_line(message)}"
    return f"Error {id_}  {what}  {_minute(time_)}"


def _error_at(file: str | None, line: int | None, function: str | None = None) -> str:
    if file is None:
        return "no frame is inside the repo"
    return f"at {file}:{line}" + (f" in {function}" if function else "")


def _hit_lines(h: dict) -> list[str]:
    """One text hit (an error, a prompt, a commit, a meeting sentence or a task) in short form."""
    if h["kind"] == "error":
        return [f"  {_error_head(h['id'], h['type'], h['message'], h['time'])}",
                f"    {_error_at(h['file'], h['line'])}"]
    if h["kind"] == "segment":
        s, m = h["segment"], h["meeting"]
        title = f"\"{m['title']}\"" if m["title"] else m["id"]
        out = [f"  Segment {s['id']}  [{meetings.clock(s['start_s'])}] {s['speaker']}: \"{_flat(s['text'])}\"  "
               f"{_minute(h['time'])}",
               f"    in Meeting {title}  {m['date']}"]
        out += [f"    -> Task {t['id']}  \"{_one_line(t['title'])}\"" for t in h["tasks"][:MAX_TASKS]]
        if len(h["tasks"]) > MAX_TASKS:
            out.append(f"    (and {_plural(len(h['tasks']) - MAX_TASKS, 'more task')})")
        if not h["tasks"]:
            out.append("    -> no task was made from this sentence")
        return out
    if h["kind"] == "task":
        t = h["task"]
        return [f"  Task {t['id']}  \"{_one_line(t['title'])}\"  {_minute(h['time'])}",
                f"  {_meeting_line(t)}",
                f"    -> cited by {_plural(h['cited_by'], 'prompt')}, {_plural(h['made_for'], 'commit')} made for it; "
                f"see echtpy why {t['id']}"]
    if h["kind"] == "prompt":
        s = h["session"]
        of = f" of {s['prompts']}" if s else ""
        out = [f"  Prompt {h['index']}{of}  \"{_one_line(h['text'])}\"  {_minute(h['time'])}",
               f"    in {_session_line(s)}" if s else "    in no session"]
        out += [f"    -> Commit {c['short']}  \"{c['subject']}\"  {_minute(c['time'])}" for c in h["commits"]]
        if s and not h["commits"]:
            out.append("    -> no commit by this session after this prompt")
        return out
    c, s = h["commit"], h["session"]
    out = [f"  Commit {c['short']}  \"{c['subject']}\"  {_minute(c['time'])}"]
    if s is None:
        return out + ["    no session in the store is tied to this commit"]
    out.append(f"    <- {_session_line(s)}  (rule: {h['made']['rule']})")
    by = next((p for p in h["prompts"] if p["made_commit"]), None)
    if by:
        out.append(f"    <- Prompt {by['index']} of {s['prompts']}  \"{_one_line(by['text'])}\"")
    return out


def _render_text(a: dict) -> str:
    hits, log_hits = a["hits"], a["log_hits"]
    if not hits and not log_hits:
        return (f"Text \"{a['target']}\": nothing matched in prompts, commit messages, errors, log records, "
                "meetings or tasks")
    if hits:
        out = [f"Text \"{a['target']}\": {_plural(len(hits), 'hit')}, newest first"]
    else:
        out = [f"Text \"{a['target']}\": nothing matched in prompts, commit messages, errors, meetings or tasks"]
    for h in hits:
        out += _hit_lines(h)
    if log_hits:
        out.append(f"Log records: {_plural(len(log_hits), 'hit')}, one per place that logged them, newest first")
    for h in log_hits:
        n = _plural(h["count"], "record")
        out += [f"  {_log_head(h)}", f"    at {h['file']}:{h['line']}, {n}" if h["file"] else f"    {n}"]
    return "\n".join(out)


def _meeting_line(t: dict) -> str:
    m, s = t["meeting"], t["segment"]
    if m is None:
        return "  <- Meeting: the sentence is in no meeting in the store"
    title = f"\"{m['title']}\"" if m["title"] else m["id"]
    # The client's sentence is never clipped: an exception at its end is often the requirement.
    return (f"  <- Meeting {title}  {m['date']}  [{meetings.clock(s['start_s'])}] {s['speaker']}: "
            f"\"{_flat(s['text'])}\"")


def _task_lines(tasks: list[dict]) -> list[str]:
    """The tasks under a commit's walk: a task line and its meeting line each, at most MAX_TASKS."""
    out = []
    for t in tasks[:MAX_TASKS]:
        cited = "  (cited in a prompt)" if t["via"] == "prompt" else ""
        out += [f"  <- Task {t['id']}  \"{_one_line(t['title'])}\"{cited}", _meeting_line(t)]
    if len(tasks) > MAX_TASKS:
        out.append(f"  (and {_plural(len(tasks) - MAX_TASKS, 'more task')})")
    return out


def _render_task(a: dict) -> str:
    t = a["task"]
    out = [f"Task {t['id']}  \"{_one_line(t['title'])}\"  {_minute(t['time'])}", _meeting_line(t)]
    for head, part, items in (("Prompts that cite it", a["cited_by"], "prompts"),
                              ("Commits made for it", a["made_for"], "commits")):
        shown = part[items]
        if not shown:
            out.append(f"{head}: none")
            continue
        out.append(f"{head}: {part['count']}, newest first")
        for h in shown:
            out += _hit_lines(h)
        if part["count"] > len(shown):
            out.append(f"  ... and {part['count'] - len(shown)} more")
    ids = f"ids: task={t['id']}"
    if t["segment"]:
        ids += f" segment={t['segment']['id']}"
    if t["meeting"]:
        ids += f" meeting={t['meeting']['id']}"
    out.append(ids)
    return "\n".join(out)


def _commit_lines(a: dict, arrow: str) -> tuple[list[str], list[str], str]:
    """A commit answer in three parts: the walk from the commit to its prompt, the prompts and
    files below it, and the ids for the last line."""
    c, s = a["commit"], a["session"]
    walk = [f"{arrow}Commit {c['short']}  \"{c['subject']}\"  {_minute(c['time'])}"]
    tail = []
    ids = f"commit={c['hash']}"
    if s is None:
        walk.append("     no session in the store is tied to this commit")
        walk += _task_lines(a["tasks"])
        # In the tail, not the walk, so the commit stays next to its tasks and --history shows none of it.
        lines = [line for line in (c["body"] or "").splitlines() if line.strip()]
        if lines:
            tail.append("Commit message below the subject:")
            tail += ["  " + line.rstrip() for line in lines[:MAX_BODY_LINES]]
            if len(lines) > MAX_BODY_LINES:
                tail.append(f"  ... and {len(lines) - MAX_BODY_LINES} more lines")
    else:
        walk.append(f"  <- Session {s['id'][:8]}  {s['date']}, {_plural(s['prompts'], 'prompt')}  "
                    f"(rule: {a['made']['rule']})")
        by = a["made_by"]
        if by:
            text = next(p["text"] for p in a["prompts"] if p["made_commit"])
            walk.append(f"  <- Prompt {by['index']} of {s['prompts']}  \"{_one_line(text)}\"")
        else:
            walk.append(f"  <- Prompt ? of {s['prompts']}  (no prompt started before the commit)")
        walk += _task_lines(a["tasks"])
        e = a["exact_edit"]
        if e and e["found"]:
            walk.append(f"     exact edit: found ({e['tool']}, tool call {e['tool_call_id']}, prompt {e['index']})")
        elif e:
            walk.append(f"     exact edit: not found: {e['reason']}")
        for k in a["continues"]:
            walk.append(f"     continues session {k['session'][:8]} (via commit {k['via'][:7]})")
        tail.append("Prompts in this session up to the commit:")
        for p in a["prompts"]:
            tail.append(f"  {'*' if p['made_commit'] else ' '}{p['index']:>3}. {_one_line(p['text'])}")
        ids += f" session={s['id']} run={by['run_id'] if by else '-'}"
    ids += "".join(f" task={t['id']}" for t in a["tasks"][:MAX_TASKS])
    files = a["changed"]["files"]
    tail.append(f"Files the commit changed: {len(files)}")
    tail += [f"  {f}" for f in files[:MAX_FILES]]
    if len(files) > MAX_FILES:
        tail.append(f"  ... and {len(files) - MAX_FILES} more")
    return walk, tail, ids


def _walk_lines(a: dict, head: dict, logged_text: bool, line_name: str, event: str) -> tuple[list[str], list[str], str]:
    """The lines from an error's or a log record's "at" line on: the at line with its version and
    the walk to the commit, then the tail and the ids, as _commit_lines gives them. head is the
    answer's "error" or "log"; logged_text, whether the hook logged the line's text; line_name
    ("the failing line") and event ("the error") name them in the sentences."""
    if head["sha"] is None:
        version = "no version recorded"
    elif head["dirty"]:
        version = f"version {head['sha'][:7]}, uncommitted changes when it ran"
        if a["commit"]:
            version += ", so the commit is the last committed version of that line"
    else:
        version = f"version {head['sha'][:7]}, clean tree"
    out = [f"  {_error_at(head['file'], head['line'], head['function'])}  ({version})"]
    walk, tail, ids = _commit_lines(a, "  <- ") if a["commit"] else ([], [], "")
    if head.get("blame_gone"):
        walk = [f"  the line was committed in {head['blame_gone'][:7]}, which is no longer in the history (amended "
                f"or rebased since {event}), so no session can be named"]
    elif a["line"] and not a["commit"]:
        where = f"line {head['line']} of {head['file']} at {head['sha'][:7]}"
        exists = "does not exist" if a["line"]["text"] is None else None
        if not head["dirty"]:
            walk = [f"  the code that ran was not committed yet: {where} " + (exists or "is not the line that ran")
                    + " (a new file that was never added does not count as an uncommitted change), "
                    "so no commit is blamed"]
        elif logged_text:
            # The logged text did not match: uncommitted changes may have moved the line, so
            # it may well have been committed at another number.
            walk = [f"  {line_name} cannot be placed at the committed version: {where} "
                    + (exists or "is not the line that ran") + ", so no commit is blamed"]
        else:
            walk = [f"  {line_name} was not committed: {where} " + (exists or "is not code")
                    + ", so no commit wrote it"]
    out += walk or ["  the version that ran is not known, so the line cannot be blamed"]
    return out, tail, ids


def _clock(iso: str | None) -> str:
    return "time unknown" if iso is None else iso[11:19] + " UTC"


def _log_what(r: dict) -> str:
    # "LEVEL logger: message", and the exception logger.exception carried, in brackets.
    what = " ".join(x for x in (r["level"], r["logger"]) if x) + f": {_one_line(r['message'])}"
    return what + (f"  ({_one_line(r['exc'])})" if r["exc"] else "")


def _log_head(r: dict) -> str:
    return f"Log {r['id']}  {_log_what(r)}  {_minute(r['time'])}"


def _logged_before_lines(before: dict | None) -> list[str]:
    """What the error's run logged before it, when it logged anything."""
    if not before or not before["count"]:
        return []
    out = [f"Log records the same run of the app wrote before the error: the last {len(before['records'])} "
           f"of {before['count']}, oldest first"]
    for r in before["records"]:
        at = f"  at {r['file']}:{r['line']}" if r["file"] else ""
        out.append(f"  {_clock(r['time'])}  {_log_what(r)}{at}  {r['id']}")
    return out


def _render_error(a: dict) -> str:
    e = a["error"]
    out = [_error_head(e["id"], e["type"], e["message"], e["time"])]
    if e["file"] is None:
        out.append(f"  {_error_at(e['file'], e['line'], e['function'])}")
        out += _logged_before_lines(e["logged_before"])  # with no line to blame, all there is to go on
        out.append(f"ids: error={e['id']}")
        return "\n".join(out)
    walk, tail, ids = _walk_lines(a, e, e["frames"][-1].get("text") is not None, "the failing line", "the error")
    out += walk
    out.append("Frames inside the repo, outermost first:")
    out += [f"  {f['file']}:{f['line']}" + (f" in {f['function']}" if f["function"] else "") for f in e["frames"]]
    out += _logged_before_lines(e["logged_before"])
    out += tail
    out.append(f"ids: error={e['id']}" + (f" {ids}" if ids else ""))
    return "\n".join(out)


def _render_log(a: dict) -> str:
    r = a["log"]
    out = [_log_head(r)]
    if r["file"] is None:
        out.append("  made by code with no file in the repo (a library), so it names no line to blame")
        out.append(f"ids: log={r['id']}")
        return "\n".join(out)
    walk, tail, ids = _walk_lines(a, r, r["text"] is not None, "the logging line", "the record")
    out += walk + tail
    out.append(f"ids: log={r['id']}" + (f" {ids}" if ids else ""))
    return "\n".join(out)


def _render_history(a: dict) -> str:
    line, versions = a["line"], a["history"]
    head = f"Line {line['number']} of {line['path']}"
    if not versions:
        return f"{head}: not committed yet, so it has no earlier version"
    n = len(versions) - 1
    out = [f"{head}: {n or 'no'} earlier version{'' if n == 1 else 's'}"]
    ids = []
    for i, v in enumerate(versions):
        moved = f"  (in {v['path']})" if v["path"] != line["path"] else ""
        out.append(f"  {'was' if i else 'now'}  {_one_line(v['text'])}{moved}")
        walk, _, v_ids = _commit_lines(v | {"exact_edit": None}, "  <- ")
        out += walk
        ids.append(v_ids)
    short = versions[-1]["commit"]["short"]
    out.append("  " + {
        "new": f"new in {short}: it replaced nothing",
        "unlike": f"new in {short}: none of the lines it replaced is like it",
        "merge": f"{short} is a merge commit: the history stops here",
        "lost": f"the line is not in {short}'s changes: the history stops here",
        "cap": f"stopped after {len(versions)} versions; older versions are not followed",
    }[a["history_end"]])
    out.append("ids: " + "; ".join(ids))
    return "\n".join(out)


def render(a: dict) -> str:
    """The answer as the lines a person reads."""
    if "history" in a:
        return _render_history(a)
    if a["kind"] == "text":
        return _render_text(a)
    if a["kind"] == "task":
        return _render_task(a)
    if a["kind"] == "error":
        return _render_error(a)
    if a["kind"] == "log":
        return _render_log(a)
    out = []
    arrow = "  <- " if a["line"] else ""
    if a["line"]:
        out.append(f"Line {a['line']['number']} of {a['line']['path']}")
        if a["line"]["commit"] is None:
            out.append("  <- not committed yet")
            out.append(f"Runs that edited {a['line']['path']}, newest first:")
            for e in a["edits"]:
                prompt = f"prompt {e['index']}" if e["index"] is not None else "no prompt"
                out.append(f"  {_minute(e['time'])}  session {e['session'][:8]}  {prompt}  "
                           f"\"{_one_line(e['prompt'])}\"")
            if not a["edits"]:
                out.append("  none: no run in the history edited this file")
            return "\n".join(out)
    walk, tail, ids = _commit_lines(a, arrow)
    out += walk + tail + [f"ids: {ids}"]
    return "\n".join(out)


def _sql_value(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return store.literal(v)
    if isinstance(v, list):
        return "[" + ", ".join(_sql_value(x) for x in v) + "]"
    return str(v)


def render_queries(project: Project, queries: list[dict]) -> str:
    """Each query with its parameters, ready to paste into relate or duckdb."""
    out = []
    for q in queries:
        out += [f"query ({q['engine']}):", q["query"], f"params: {json.dumps(q['params'])}"]
        # One line, so it pastes into a shell whole; no string literal in a query holds a run of spaces.
        one_line = " ".join(q["query"].split())
        if q["engine"] == "cypher":
            params = " ".join(f"--param {shlex.quote(f'{k}={json.dumps(v)}')}" for k, v in q["params"].items())
            out.append(f"paste: relate query --database {shlex.quote(str(project.links))} --read-only {params} "
                       f"{shlex.quote(one_line)}")
        else:
            # views.sql names the tables relative to the store's parent directory.
            args = ", ".join(f"{k} := {_sql_value(v)}" for k, v in q["params"].items())
            sql = f"PREPARE q AS {one_line}; EXECUTE q({args});"
            out.append(f"paste: cd {shlex.quote(str(project.store.parent))} && "
                       f"duckdb -init {shlex.quote(f'{project.store.name}/views.sql')} -c {shlex.quote(sql)}")
    return "\n".join(out)
