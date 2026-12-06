CREATE OR REPLACE VIEW sessions AS SELECT * FROM '.echtpy/tables/sessions.parquet';
CREATE OR REPLACE VIEW session_bridges AS SELECT * FROM '.echtpy/tables/session_bridges.parquet';
CREATE OR REPLACE VIEW agent_runs AS SELECT * FROM '.echtpy/tables/agent_runs.parquet';
CREATE OR REPLACE VIEW agents AS SELECT * FROM '.echtpy/tables/agents.parquet';
CREATE OR REPLACE VIEW agent_traces AS SELECT * FROM '.echtpy/tables/agent_traces.parquet';
CREATE OR REPLACE VIEW api_calls AS SELECT * FROM '.echtpy/tables/api_calls.parquet';
CREATE OR REPLACE VIEW tool_calls AS SELECT * FROM '.echtpy/tables/tool_calls.parquet';
CREATE OR REPLACE VIEW file_touches AS SELECT * FROM '.echtpy/tables/file_touches.parquet';
CREATE OR REPLACE VIEW commits AS SELECT * FROM '.echtpy/tables/commits.parquet';
CREATE OR REPLACE VIEW commit_files AS SELECT * FROM '.echtpy/tables/commit_files.parquet';
CREATE OR REPLACE VIEW commit_sessions AS SELECT * FROM '.echtpy/tables/commit_sessions.parquet';
CREATE OR REPLACE VIEW session_continues AS SELECT * FROM '.echtpy/tables/session_continues.parquet';
CREATE OR REPLACE VIEW errors AS SELECT * FROM '.echtpy/tables/errors.parquet';
CREATE OR REPLACE VIEW logs AS SELECT * FROM '.echtpy/tables/logs.parquet';
CREATE OR REPLACE VIEW meetings AS SELECT * FROM '.echtpy/tables/meetings.parquet';
CREATE OR REPLACE VIEW segments AS SELECT * FROM '.echtpy/tables/segments.parquet';
CREATE OR REPLACE VIEW tasks AS SELECT * FROM '.echtpy/tables/tasks.parquet';
CREATE OR REPLACE VIEW task_refs AS SELECT * FROM '.echtpy/tables/task_refs.parquet';
CREATE OR REPLACE VIEW ask_runs AS SELECT * FROM '.echtpy/tables/ask_runs.parquet';
CREATE OR REPLACE VIEW ask_traces AS SELECT * FROM '.echtpy/tables/ask_traces.parquet';
CREATE OR REPLACE VIEW ask_api_calls AS SELECT * FROM '.echtpy/tables/ask_api_calls.parquet';
CREATE OR REPLACE VIEW ask_tool_calls AS SELECT * FROM '.echtpy/tables/ask_tool_calls.parquet';
CREATE OR REPLACE VIEW file_choices AS SELECT f.run_id, f.rel_path,
  bool_or(f.kind = 'read' AND f.success IS NOT FALSE) AS read,
  bool_or(f.kind = 'edit' AND f.success IS NOT FALSE) AS edited,
  bool_or(f.kind = 'write' AND f.success IS NOT FALSE) AS written, count(*) AS touches,
  min(t.iteration) AS first_iteration
FROM file_touches f JOIN tool_calls t ON t.id = f.tool_call_id
GROUP BY ALL;
CREATE OR REPLACE VIEW replay AS SELECT run_id, iteration, tool_call_id, tool_name, success, tool_input->>'query' AS query,
  CASE WHEN success THEN CASE tool_name WHEN 'sql' THEN 'duckdb -init .echtpy/views.sql -c ' ELSE 'relate query --database .echtpy/links.rl --read-only ' END
    || '''' || replace(tool_input->>'query', '''', '''"''"''') || '''' END AS command
FROM ask_tool_calls WHERE tool_name IN ('sql', 'cypher');
