"""Ties commits to sessions, and sessions to the earlier sessions they continue."""
import duckdb

from echtpy.project import Project

# Every (commit, tool call) pair a rule allows; rank orders the rules.
CANDIDATES = """
SELECT 'hash_in_output' AS rule, 1 AS rank, c.hash, t.id AS tool_call_id, t.run_id, t.session_id
FROM commits c
JOIN (SELECT *, unnest(commit_hashes) AS printed FROM tool_calls
      WHERE is_git_commit AND commit_hashes IS NOT NULL) t ON starts_with(c.hash, t.printed)
UNION ALL
SELECT CASE WHEN t.is_git_commit THEN 'commit_call_window' ELSE 'shell_call_window' END,
       CASE WHEN t.is_git_commit THEN 2 ELSE 3 END,
       c.hash, t.id, t.run_id, t.session_id
FROM commits c JOIN tool_calls t
  ON t.tool_name = 'Bash' AND t.started_at IS NOT NULL AND t.ended_at IS NOT NULL
 AND c.committed_at BETWEEN t.started_at - INTERVAL 1 SECOND AND t.ended_at + INTERVAL 1 SECOND
 AND c.authored_at BETWEEN t.started_at - INTERVAL 1 SECOND AND t.ended_at + INTERVAL 1 SECOND
 AND (t.is_git_commit OR t.in_repo)
"""

# The two window rules need the commit to be written in the call, not only rewritten in it: a
# rebase, an amend or a cherry-pick gives an older commit a new commit time, and would hand
# another session's work to the session that ran it. Git keeps the author time through those.
# Only the first rule that matches a commit counts. A git commit call is also a
# Bash call, but rule 3 is reached only when no git commit call matched.
# A plain shell call is the weakest evidence, so it must have run inside the repo:
# a session that also worked elsewhere must not pick up a commit by coincidence.
# Rule 3 also needs the commit's author to be someone whose commits rule 1 or 2 tied here. On a
# real project 34 of its 65 ties were another person's commits, made elsewhere and fetched later,
# whose times fell inside some long shell call. Rule 1 and 2 ties alone name the authors: a rule 3
# tie, or a candidate shared by two sessions, is the kind of coincidence this guards against.
COMMIT_SESSIONS = f"""
INSERT OR REPLACE INTO commit_sessions
WITH cand AS ({CANDIDATES}),
first_rule AS (SELECT hash, min(rank) AS rank FROM cand GROUP BY hash),
ranked AS (SELECT * FROM cand JOIN first_rule USING (hash, rank)),
single AS (SELECT hash FROM ranked GROUP BY hash HAVING count(DISTINCT session_id) = 1),
authors AS (SELECT DISTINCT lower(c.author_email) AS email
            FROM ranked r JOIN single USING (hash) JOIN commits c USING (hash)
            WHERE r.rank < 3 AND c.author_email <> '')
SELECT e.hash, any_value(e.session_id), any_value(e.rule),
       CASE WHEN count(DISTINCT e.tool_call_id) = 1 THEN any_value(e.tool_call_id) END,
       CASE WHEN count(DISTINCT e.tool_call_id) = 1 THEN any_value(e.run_id) END
FROM ranked e JOIN single USING (hash) JOIN commits c USING (hash)
WHERE e.rank < 3 OR lower(c.author_email) IN (SELECT email FROM authors)
GROUP BY e.hash
"""

# The trailer names the claude.ai session as session_<X>; the transcript records
# the same session as the bridge id cse_<X>.
SESSION_CONTINUES = """
INSERT OR REPLACE INTO session_continues
SELECT cs.session_id, b.session_id, arg_min(c.hash, c.committed_at)
FROM commit_sessions cs
JOIN commits c USING (hash)
JOIN session_bridges b
  ON regexp_extract(c.claude_session, 'session_([A-Za-z0-9]+)', 1)
   = regexp_extract(b.bridge_id, 'cse_([A-Za-z0-9]+)', 1)
JOIN sessions s ON s.session_id = b.session_id
WHERE c.claude_session IS NOT NULL
  AND regexp_extract(c.claude_session, 'session_([A-Za-z0-9]+)', 1) <> ''
  AND b.session_id <> cs.session_id
GROUP BY cs.session_id, b.session_id
"""


def link(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill commit_sessions and session_continues from the staging tables already loaded."""
    con.execute(COMMIT_SESSIONS)
    con.execute(SESSION_CONTINUES)
