"""Every table echtpy writes: columns, DuckDB types and primary key.

The four trace tables (agent_runs, agent_traces, api_calls, tool_calls) follow
Hoyt Emerson's duckdb-analytics-agent (MIT). Every timestamp is UTC, stored as
TIMESTAMP without zone. Cost columns are estimates, hence estimated_cost_usd.
"""

TABLES: dict[str, dict] = {
    "sessions": {
        "columns": [
            ("session_id", "VARCHAR"), ("started_at", "TIMESTAMP"), ("ended_at", "TIMESTAMP"),
            ("cwd", "VARCHAR"), ("git_branch", "VARCHAR"), ("cc_version", "VARCHAR"),
            ("entrypoint", "VARCHAR"), ("n_runs", "INTEGER"), ("n_prompts", "INTEGER"),
            ("source_file", "VARCHAR"),
        ],
        "key": ("session_id",),
    },
    "session_bridges": {
        "columns": [("session_id", "VARCHAR"), ("bridge_id", "VARCHAR")],
        "key": ("session_id", "bridge_id"),
    },
    "agent_runs": {
        "columns": [
            ("run_id", "VARCHAR"), ("session_id", "VARCHAR"), ("parent_run_id", "VARCHAR"),
            ("prompt_index", "INTEGER"), ("prompt", "VARCHAR"), ("prompt_kind", "VARCHAR"),
            ("prompt_uuid", "VARCHAR"), ("final_response", "VARCHAR"), ("total_iterations", "INTEGER"),
            ("status", "VARCHAR"), ("stop_reason", "VARCHAR"), ("model", "VARCHAR"),
            ("started_at", "TIMESTAMP"), ("ended_at", "TIMESTAMP"), ("duration_ms", "BIGINT"),
            ("api_calls", "INTEGER"), ("input_tokens", "BIGINT"), ("cache_creation_input_tokens", "BIGINT"),
            ("cache_read_input_tokens", "BIGINT"), ("output_tokens", "BIGINT"),
            ("estimated_cost_usd", "DOUBLE"), ("tool_call_count", "INTEGER"), ("subagent_count", "INTEGER"),
            ("cwd", "VARCHAR"), ("git_branch", "VARCHAR"), ("cc_version", "VARCHAR"),
            ("entrypoint", "VARCHAR"), ("source", "VARCHAR"), ("source_file", "VARCHAR"),
            ("source_line", "INTEGER"),
        ],
        "key": ("run_id",),
    },
    "agents": {
        "columns": [
            ("agent_id", "VARCHAR"), ("session_id", "VARCHAR"), ("run_id", "VARCHAR"),
            ("agent_type", "VARCHAR"), ("spawn_depth", "INTEGER"), ("parent_agent_id", "VARCHAR"),
            ("spawn_tool_use_id", "VARCHAR"), ("workflow_dir", "VARCHAR"), ("model", "VARCHAR"),
            ("attach_method", "VARCHAR"), ("first_at", "TIMESTAMP"),
        ],
        "key": ("agent_id",),
    },
    "agent_traces": {
        "columns": [
            ("id", "VARCHAR"), ("run_id", "VARCHAR"), ("iteration", "INTEGER"), ("timestamp", "TIMESTAMP"),
            ("action", "VARCHAR"), ("tool_input", "VARCHAR"), ("query_result", "VARCHAR"),
            ("claude_response", "VARCHAR"), ("tool_calls", "VARCHAR"), ("tool_name", "VARCHAR"),
            ("thinking", "VARCHAR"), ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"),
            ("is_sidechain", "BOOLEAN"), ("uuid", "VARCHAR"), ("parent_uuid", "VARCHAR"),
            ("cwd", "VARCHAR"), ("git_branch", "VARCHAR"), ("source_file", "VARCHAR"),
            ("source_line", "INTEGER"),
        ],
        "key": ("id",),
    },
    "api_calls": {
        "columns": [
            ("id", "VARCHAR"), ("run_id", "VARCHAR"), ("iteration", "INTEGER"), ("started_at", "TIMESTAMP"),
            ("latency_ms", "BIGINT"), ("model", "VARCHAR"), ("request_id", "VARCHAR"),
            ("stop_reason", "VARCHAR"), ("input_tokens", "BIGINT"), ("cache_creation_input_tokens", "BIGINT"),
            ("cache_creation_1h_tokens", "BIGINT"), ("cache_read_input_tokens", "BIGINT"),
            ("output_tokens", "BIGINT"), ("estimated_cost_usd", "DOUBLE"), ("price_source", "VARCHAR"),
            ("error", "VARCHAR"), ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("records", "INTEGER"),
        ],
        "key": ("id",),
    },
    "tool_calls": {
        "columns": [
            ("id", "VARCHAR"), ("run_id", "VARCHAR"), ("iteration", "INTEGER"), ("tool_name", "VARCHAR"),
            ("tool_call_id", "VARCHAR"), ("tool_input", "VARCHAR"), ("output_rows", "INTEGER"),
            ("output_summary", "VARCHAR"), ("started_at", "TIMESTAMP"), ("ended_at", "TIMESTAMP"),
            ("duration_ms", "BIGINT"), ("success", "BOOLEAN"), ("truncated", "BOOLEAN"),
            ("result_chars", "BIGINT"), ("error_type", "VARCHAR"), ("error", "VARCHAR"),
            ("message_id", "VARCHAR"), ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"),
            ("has_result", "BOOLEAN"), ("cwd", "VARCHAR"), ("in_repo", "BOOLEAN"), ("is_git_commit", "BOOLEAN"),
            ("commit_hashes", "VARCHAR[]"), ("source_file", "VARCHAR"), ("source_line", "INTEGER"),
        ],
        "key": ("id",),
    },
    "file_touches": {
        "columns": [
            ("tool_call_id", "VARCHAR"), ("file_path", "VARCHAR"), ("rel_path", "VARCHAR"),
            ("kind", "VARCHAR"), ("write_type", "VARCHAR"), ("run_id", "VARCHAR"),
            ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("started_at", "TIMESTAMP"),
            ("success", "BOOLEAN"),
        ],
        "key": ("tool_call_id", "file_path"),
    },
    "commits": {
        "columns": [
            ("hash", "VARCHAR"), ("short", "VARCHAR"), ("author_name", "VARCHAR"),
            ("author_email", "VARCHAR"), ("authored_at", "TIMESTAMP"), ("committed_at", "TIMESTAMP"),
            ("subject", "VARCHAR"), ("body", "VARCHAR"), ("claude_session", "VARCHAR"),
            ("has_coauthor", "BOOLEAN"), ("parents", "VARCHAR[]"), ("is_merge", "BOOLEAN"),
        ],
        "key": ("hash",),
    },
    "commit_files": {
        "columns": [
            ("hash", "VARCHAR"), ("file", "VARCHAR"), ("status", "VARCHAR"),
            ("additions", "INTEGER"), ("deletions", "INTEGER"),
        ],
        "key": ("hash", "file"),
    },
    "commit_sessions": {
        "columns": [
            ("hash", "VARCHAR"), ("session_id", "VARCHAR"), ("rule", "VARCHAR"),
            ("tool_call_id", "VARCHAR"), ("run_id", "VARCHAR"),
        ],
        "key": ("hash",),
    },
    "session_continues": {
        "columns": [("session_id", "VARCHAR"), ("earlier_session_id", "VARCHAR"), ("via_commit", "VARCHAR")],
        "key": ("session_id", "earlier_session_id"),
    },
    "errors": {
        "columns": [
            ("error_id", "VARCHAR"), ("occurred_at", "TIMESTAMP"), ("exc_type", "VARCHAR"),
            ("message", "VARCHAR"), ("file", "VARCHAR"), ("line", "INTEGER"), ("function", "VARCHAR"),
            ("git_sha", "VARCHAR"), ("dirty", "BOOLEAN"), ("launch_id", "VARCHAR"), ("pid", "INTEGER"),
            ("seq", "BIGINT"), ("frames", "VARCHAR"), ("blame_commit", "VARCHAR"), ("source_line", "INTEGER"),
        ],
        "key": ("error_id",),
    },
    # Log records from <log>/logs.jsonl. The same launch_id and pid with a smaller seq is before an error.
    "logs": {
        "columns": [
            ("log_id", "VARCHAR"), ("logged_at", "TIMESTAMP"), ("level", "VARCHAR"), ("logger", "VARCHAR"),
            ("message", "VARCHAR"), ("exc", "VARCHAR"), ("file", "VARCHAR"), ("line", "INTEGER"),
            ("function", "VARCHAR"), ("text", "VARCHAR"), ("git_sha", "VARCHAR"), ("dirty", "BOOLEAN"),
            ("launch_id", "VARCHAR"), ("pid", "INTEGER"), ("seq", "BIGINT"), ("blame_commit", "VARCHAR"),
            ("source_line", "INTEGER"),
        ],
        "key": ("log_id",),
    },
    # Meeting transcripts from <log>/meetings/*.json: one segment is one turn of one speaker.
    "meetings": {
        "columns": [
            ("meeting_id", "VARCHAR"), ("title", "VARCHAR"), ("started_at", "TIMESTAMP"),
            ("turns", "INTEGER"), ("source_file", "VARCHAR"),
        ],
        "key": ("meeting_id",),
    },
    "segments": {
        "columns": [
            ("segment_id", "VARCHAR"), ("meeting_id", "VARCHAR"), ("idx", "INTEGER"), ("speaker", "VARCHAR"),
            ("start_s", "DOUBLE"), ("end_s", "DOUBLE"), ("text", "VARCHAR"),
        ],
        "key": ("segment_id",),
    },
    # Tasks from <log>/tasks.jsonl, each made from one segment, and the prompts and commits naming them.
    "tasks": {
        "columns": [
            ("task_id", "VARCHAR"), ("title", "VARCHAR"), ("segment_id", "VARCHAR"),
            ("created_at", "TIMESTAMP"), ("source_line", "INTEGER"),
        ],
        "key": ("task_id",),
    },
    "task_refs": {
        "columns": [("task_id", "VARCHAR"), ("kind", "VARCHAR"), ("ref", "VARCHAR")],
        "key": ("task_id", "kind", "ref"),
    },
    # echtpy ask's own runs, from <log>/asks/*.jsonl: the trace tables' shape with only the
    # columns the loop fills. Kept apart from agent_runs so the loop never reads its own answers.
    "ask_runs": {
        "columns": [
            ("run_id", "VARCHAR"), ("question_id", "VARCHAR"), ("prompt", "VARCHAR"),
            ("final_response", "VARCHAR"), ("evidence", "VARCHAR[]"), ("total_iterations", "INTEGER"),
            ("status", "VARCHAR"), ("stop_reason", "VARCHAR"), ("model", "VARCHAR"), ("toolset", "VARCHAR"),
            ("started_at", "TIMESTAMP"), ("ended_at", "TIMESTAMP"), ("duration_ms", "BIGINT"),
            ("api_calls", "INTEGER"), ("input_tokens", "BIGINT"), ("cache_creation_input_tokens", "BIGINT"),
            ("cache_read_input_tokens", "BIGINT"), ("output_tokens", "BIGINT"),
            ("estimated_cost_usd", "DOUBLE"), ("tool_call_count", "INTEGER"),
            ("source_file", "VARCHAR"), ("source_line", "INTEGER"),
        ],
        "key": ("run_id",),
    },
    "ask_traces": {
        "columns": [
            ("id", "VARCHAR"), ("run_id", "VARCHAR"), ("iteration", "INTEGER"), ("timestamp", "TIMESTAMP"),
            ("action", "VARCHAR"), ("tool_input", "VARCHAR"), ("query_result", "VARCHAR"),
            ("claude_response", "VARCHAR"), ("tool_calls", "VARCHAR"), ("tool_name", "VARCHAR"),
            ("thinking", "VARCHAR"),
        ],
        "key": ("id",),
    },
    "ask_api_calls": {
        "columns": [
            ("id", "VARCHAR"), ("run_id", "VARCHAR"), ("iteration", "INTEGER"), ("attempt", "INTEGER"),
            ("started_at", "TIMESTAMP"), ("latency_ms", "BIGINT"), ("model", "VARCHAR"),
            ("request_id", "VARCHAR"), ("stop_reason", "VARCHAR"), ("input_tokens", "BIGINT"),
            ("cache_creation_input_tokens", "BIGINT"), ("cache_read_input_tokens", "BIGINT"),
            ("output_tokens", "BIGINT"), ("estimated_cost_usd", "DOUBLE"), ("price_source", "VARCHAR"),
            ("error", "VARCHAR"),
        ],
        "key": ("id",),
    },
    "ask_tool_calls": {
        "columns": [
            ("id", "VARCHAR"), ("run_id", "VARCHAR"), ("iteration", "INTEGER"), ("tool_name", "VARCHAR"),
            ("tool_call_id", "VARCHAR"), ("tool_input", "VARCHAR"), ("output", "VARCHAR"),
            ("output_rows", "INTEGER"), ("output_summary", "VARCHAR"), ("started_at", "TIMESTAMP"),
            ("duration_ms", "BIGINT"), ("success", "BOOLEAN"), ("truncated", "BOOLEAN"),
            ("result_chars", "BIGINT"), ("error_type", "VARCHAR"), ("error", "VARCHAR"),
        ],
        "key": ("id",),
    },
}

TABLE_NAMES: list[str] = list(TABLES)


def columns(table: str) -> list[str]:
    return [name for name, _ in TABLES[table]["columns"]]


def key(table: str) -> tuple[str, ...]:
    return TABLES[table]["key"]


def ddl(table: str) -> str:
    cols = ", ".join(f'"{name}" {typ}' for name, typ in TABLES[table]["columns"])
    pk = ", ".join(f'"{c}"' for c in key(table))
    return f"CREATE TABLE {table} ({cols}, PRIMARY KEY ({pk}))"


# One row per run and file, over the views of file_touches and tool_calls. A call that failed
# counts as a touch but read or changed nothing, by the same rule as the READ and EDITED links.
FILE_CHOICES_SQL = """
SELECT f.run_id, f.rel_path,
  bool_or(f.kind = 'read' AND f.success IS NOT FALSE) AS read,
  bool_or(f.kind = 'edit' AND f.success IS NOT FALSE) AS edited,
  bool_or(f.kind = 'write' AND f.success IS NOT FALSE) AS written, count(*) AS touches,
  min(t.iteration) AS first_iteration
FROM file_touches f JOIN tool_calls t ON t.id = f.tool_call_id
GROUP BY ALL
"""
