"""One full rebuild of a project's tables and links from its raw sources."""
import fcntl
import os
import time

from echtpy import asks, errors, gittables, linker, links, logs, meetings, store, transcripts
from echtpy.project import Project

# Numbers that span many rows are computed here, once everything is loaded, so
# the loaders only write what one raw record says.
FINISH = """
UPDATE agent_traces t SET iteration = x.it FROM (
  SELECT id, row_number() OVER (PARTITION BY run_id ORDER BY timestamp, id) AS it FROM agent_traces) x
  WHERE t.id = x.id;
UPDATE api_calls a SET iteration = t.iteration FROM agent_traces t WHERE a.id = t.id;
UPDATE tool_calls c SET iteration = t.iteration FROM agent_traces t WHERE c.message_id = t.id;
UPDATE agent_runs r SET
  total_iterations = s.n, api_calls = s.calls, input_tokens = s.i, cache_creation_input_tokens = s.cc,
  cache_read_input_tokens = s.cr, output_tokens = s.o, estimated_cost_usd = s.usd, ended_at = s.last,
  duration_ms = datediff('millisecond', r.started_at, s.last), model = s.model
FROM (SELECT t.run_id, count(*) n, count(a.id) calls, sum(a.input_tokens) i,
        sum(a.cache_creation_input_tokens) cc, sum(a.cache_read_input_tokens) cr, sum(a.output_tokens) o,
        sum(a.estimated_cost_usd) usd, max(t.timestamp) last, mode(a.model) model
      FROM agent_traces t LEFT JOIN api_calls a ON a.id = t.id GROUP BY t.run_id) s
WHERE r.run_id = s.run_id;
UPDATE agent_runs r SET tool_call_count = s.n FROM (SELECT run_id, count(*) n FROM tool_calls GROUP BY 1) s
  WHERE r.run_id = s.run_id;
UPDATE agent_runs r SET subagent_count = s.n FROM (SELECT run_id, count(*) n FROM agents GROUP BY 1) s
  WHERE r.run_id = s.run_id;
UPDATE agent_runs r SET final_response = s.resp, stop_reason = s.stop FROM (
  SELECT t.run_id, arg_max(t.claude_response, t.timestamp) resp, arg_max(a.stop_reason, t.timestamp) stop
  FROM agent_traces t LEFT JOIN api_calls a ON a.id = t.id WHERE t.agent_id IS NULL GROUP BY 1) s
  WHERE r.run_id = s.run_id;
UPDATE agent_runs SET status = CASE
  WHEN coalesce(api_calls, 0) = 0 THEN 'no_model_call'
  WHEN stop_reason = 'end_turn' THEN 'completed'
  WHEN stop_reason = 'tool_use' THEN 'interrupted'
  ELSE coalesce(stop_reason, 'unknown') END;
UPDATE agent_runs r SET parent_run_id = x.prev FROM (
  SELECT run_id, lag(run_id) OVER (PARTITION BY session_id ORDER BY started_at, run_id) AS prev
  FROM agent_runs) x
  WHERE r.run_id = x.run_id;
UPDATE agent_runs r SET prompt_index = x.ix FROM (
  SELECT run_id, row_number() OVER (PARTITION BY session_id ORDER BY started_at, run_id) AS ix
  FROM agent_runs WHERE prompt_kind <> 'preamble') x
  WHERE r.run_id = x.run_id;
UPDATE sessions s SET n_runs = x.runs, n_prompts = x.prompts FROM (
  SELECT session_id, count(*) AS runs, count(*) FILTER (WHERE prompt_kind <> 'preamble') AS prompts
  FROM agent_runs GROUP BY 1) x
  WHERE s.session_id = x.session_id;
UPDATE sessions SET n_runs = coalesce(n_runs, 0), n_prompts = coalesce(n_prompts, 0);
"""


def run(project: Project) -> dict:
    """Rebuild tables and links for project and publish them. Returns the summary ingest prints."""
    seconds = {}
    t_start = last = time.perf_counter()

    def lap(name):
        nonlocal last
        now = time.perf_counter()
        seconds[name] = round(now - last, 3)
        last = now

    if project.store == project.repo:
        raise SystemExit(f"echtpy: the store cannot be the repo root {project.store}; give it a folder of its own")
    project.store.mkdir(parents=True, exist_ok=True)
    # One ingest at a time per store; the lock is on the directory itself, so the store gains no file.
    lock = os.open(project.store, os.O_RDONLY)
    try:
        # Inside the try, so Ctrl-C while waiting for another ingest still closes the descriptor.
        fcntl.flock(lock, fcntl.LOCK_EX)
        store.remove_stale_builds(project.store)
        build = store.new_build(project.store)
        con = store.open_staging(build)
        try:
            transcripts.load(con, project)
            lap("transcripts")
            gittables.load(con, project)
            lap("git")
            errors.load(con, project)
            lap("errors")
            logs.load(con, project)
            lap("logs")
            asks.load(con, project)
            lap("asks")
            meetings.load(con, project)
            lap("meetings")
            linker.link(con, project)
            lap("link")
            con.execute(FINISH)
            lap("finish")
            tables = store.write_tables(con, build)
            lap("tables")
        finally:
            con.close()
        nodes, rels, _ = links.build(build / "tables", build / "links.rl")
        lap("links")
        store.publish(build, project.store)
        lap("publish")
        seconds["total"] = round(time.perf_counter() - t_start, 3)
    finally:
        os.close(lock)
    return {"tables": tables, "nodes": nodes, "relationships": rels, "seconds": seconds}
