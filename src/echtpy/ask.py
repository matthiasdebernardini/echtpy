"""echtpy ask: a small agent loop that answers a question about the project's history with
read-only tools over the store.

Every step is appended to <log>/asks/<run_id>.jsonl as it happens, so a killed run still
leaves what it did; ingest folds those files into the ask_* tables. The tools never see
those tables, so one evaluation run cannot read the answers of another.
"""
import json
import os
import pickle
import secrets
import select as io_select
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime

import duckdb
import relate

from echtpy import schema, store
from echtpy.project import Project

MODEL = "claude-opus-5-5"
MAX_TOKENS = 16_000  # adaptive thinking counts toward it
MAX_STEPS = 8
MAX_ROWS = 50
MAX_CHARS = 4_000
TIMEOUT_S = 10
MEMORY_LIMIT = "1GB"
# The resident memory a query tool's process may hold. DuckDB's own limit stops what it counts
# with its own error and keeps the process; the sql process is about 1,040 MB then, so its cap
# sits above that and catches what DuckDB does not count, such as the result's Python values.
GRAPH_MEMORY = 2**30
SQL_MEMORY = 3 * 2**29
POLL_S = 0.1
WORKER = ["-I", "-m", "echtpy.worker"]
ATTEMPTS = 3
BACKOFF_S = 1.0
RETRY_STATUS = {408, 409, 429}
LAST_STEP = "Last step: call submit_answer now with what you have."
TOOLSETS = {"graph-first": ("describe", "cypher", "sql", "submit_answer"),
            "log-only": ("describe", "sql", "submit_answer")}
VISIBLE_TABLES = [t for t in schema.TABLE_NAMES if not t.startswith("ask_")]

QUERY = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
TOOL_SPECS = {
    "describe": ("The tables you can query with sql, and the graph's labels, relationships and properties "
                 "when you have cypher, with their columns and types.", {"type": "object", "properties": {}}),
    "sql": ("Run one read-only DuckDB SELECT over the tables. Returns at most 50 rows and 4,000 characters, "
            "one JSON object per row.", QUERY),
    "cypher": ("Run one read-only openCypher query over the graph. Returns at most 50 rows and 4,000 "
               "characters, one JSON object per row.", QUERY),
    "submit_answer": ("Finish the run. answer: a short answer that names, in full, each id or number the "
                      "question asks for. evidence: the full ids the answer rests on.", {
        "type": "object",
        "properties": {"answer": {"type": "string"}, "evidence": {"type": "array", "items": {"type": "string"}}},
        "required": ["answer", "evidence"]}),
}


def system_prompt(toolset: str) -> str:
    # Without this steer a model with both tools answered every question in SQL alone, and the
    # two toolsets measured the same thing.
    graph = (" The same facts are linked in a graph you can query with Cypher: sessions, runs, files, "
             "commits and errors are nodes, as are meetings, segments and tasks where the project has "
             "them, and how they connect are relationships. Start with the graph: "
             "a question that crosses several of them, such as an error to the commit it blames, to the "
             "session that made the commit and the prompt behind it, is one path there. Use sql for what "
             "the graph does not hold, such as tool calls, token counts and the text of messages."
             ) if "cypher" in TOOLSETS[toolset] else ""
    return (
        "You answer questions about how a software project was built, from echtpy's store of its history. "
        "The store holds the project's Claude Code sessions, where each human prompt is a run with the "
        "model's messages, its tool calls and the files they read or edited; the project's git commits and "
        "the files each one changed; and the errors the app logged, with the commit each error blames. "
        "A project that keeps its client meetings also has them here, each as segments (one speaker's "
        "turn), with the tasks made from single segments and the prompts and commits that name each task."
        f"{graph}\n\n"
        "Call describe first to see what you can query. Use only what the tools return: when they do not "
        "show something, say so rather than guess. When several queries do not depend on each other, make "
        "them in the same turn. Results are capped, so select the columns you need and narrow the rows.\n\n"
        "Quote every id in full, exactly as it is stored: run ids, session ids, commit hashes, error ids, "
        "task ids, segment ids and file paths. Finish by calling submit_answer. The answer must stand on its own: name in it, in "
        "full, each id or number the question asks for, and nothing the question did not ask for. As "
        "evidence, list the full ids the answer rests on.")


class Refused(Exception):
    """A call a fence turned away; the message goes back to the model."""


def _value(v):
    return v.to_dict() if hasattr(v, "to_dict") else str(v)


def _result(rows: list[dict]) -> tuple[str, int, bool]:
    """Rows as JSON lines within MAX_ROWS and MAX_CHARS: (text, rows shown, truncated)."""
    lines, size = [], 0
    truncated = len(rows) > MAX_ROWS
    for r in rows[:MAX_ROWS]:
        line = json.dumps(r, default=_value, ensure_ascii=False)
        if size + len(line) + 1 > MAX_CHARS:
            truncated = True
            break
        lines.append(line)
        size += len(line) + 1
    text = "\n".join(lines) if lines else "(no rows)"
    if truncated:
        text += (f"\n[truncated after {len(lines)} rows: a result holds at most {MAX_ROWS} rows and "
                 f"{MAX_CHARS:,} characters. Narrow the query: fewer columns, a WHERE, or a LIMIT.]")
    return text, len(lines), truncated


def connect(project: Project, tables: list[str]) -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB that can read only the given tables' files, with views over them and
    file_choices, its configuration locked so no query can widen that: no other file, no glob,
    no network, no extension, no setting."""
    # A view over a table file that is not there fails with DuckDB's own error, so say which.
    missing = next((t for t in tables if not (project.tables / f"{t}.parquet").is_file()), None)
    if missing:
        raise SystemExit(f"echtpy: the store at {project.store} was built by an older echtpy and has no {missing} "
                         "table; run echtpy ingest")
    con = duckdb.connect()
    files = {t: store.literal(str(project.tables / f"{t}.parquet")) for t in tables}
    # DuckDB adds temp_directory (.tmp under the working directory) to the readable paths, so
    # none is kept; with nothing to spill to, the memory limit holds the whole query.
    con.execute("SET temp_directory = ''")
    con.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")
    con.execute(f"SET allowed_paths = [{', '.join(files.values())}]")
    for t, f in files.items():
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet({f})")
    con.execute(f"CREATE VIEW file_choices AS {schema.FILE_CHOICES_SQL}")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


def select(con: duckdb.DuckDBPyConnection, query: str, limit: int | None = None,
           timeout: float | None = None) -> tuple[list[str], list[tuple]]:
    """Run query, which must be exactly one SELECT, within timeout (TIMEOUT_S): (columns, rows)."""
    timeout = TIMEOUT_S if timeout is None else timeout
    statements = duckdb.extract_statements(query)
    if len(statements) != 1:
        raise Refused(f"give exactly one statement, not {len(statements)}")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise Refused(f"only a SELECT may run, and this is {statements[0].type.name}")
    timer = threading.Timer(timeout, con.interrupt)
    timer.start()
    try:
        cur = con.execute(query)
        cols = [d[0] for d in cur.description]
        return cols, cur.fetchall() if limit is None else cur.fetchmany(limit)
    except duckdb.InterruptException:
        raise TimeoutError(f"the query was stopped after {timeout} s; narrow it") from None
    finally:
        timer.cancel()


def _rss(pid: int) -> int:
    """The memory process pid holds now, in bytes; 0 once it has ended."""
    if sys.platform == "linux":
        # Not getrusage: on Linux a child's peak there starts at the peak of its parent, so a
        # parent that once held a lot would end every query at once.
        try:
            with open(f"/proc/{pid}/statm") as f:
                return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except OSError:
            return 0
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout
    return int(out) * 1024 if out.strip() else 0


class Worker:
    """One query tool's engine in its own process, echtpy.worker: kind "sql" over a project's
    tables or "cypher" over links.rl. Started at the first query and again after one was
    stopped. While it waits for a reply the parent watches the process and kills it when it is
    late or holds more than memory bytes, since neither engine can be trusted to stop itself.
    A query that ends any other way, an exception while it waits included, ends the process too,
    so no reply is left unread for the next query."""

    def __init__(self, kind: str, target, memory: int):
        self.kind, self.target, self.memory = kind, target, memory
        self.proc = None

    def query(self, query: str, limit: int | None = None) -> list[dict]:
        new = self.proc is None
        if new:
            self.proc = subprocess.Popen([sys.executable, *WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            if new:  # inside the guard: a worker whose setup write failed would read the query as its setup
                pickle.dump((self.kind, self.target, TIMEOUT_S), self.proc.stdin)
            try:
                pickle.dump((query, limit), self.proc.stdin)
                self.proc.stdin.flush()
            except BrokenPipeError:
                pass  # it has ended; the read below finds out why
            # A second past the engine's own timeout, which answers in time whenever it can.
            deadline = time.monotonic() + TIMEOUT_S + 1
            next_rss = time.monotonic() + POLL_S
            kind = value = None
            fd = self.proc.stdout.fileno()
            buf, need = bytearray(), None
            while kind is None:
                now = time.monotonic()
                left = deadline - now
                if left <= 0:
                    kind = "late"
                    break
                if now >= next_rss:
                    next_rss = now + POLL_S
                    if _rss(self.proc.pid) > self.memory:
                        kind = "memory"
                        break
                if io_select.select([fd], [], [], max(0, min(POLL_S, left)))[0]:
                    want = (8 - len(buf)) if need is None else min(65536, need - len(buf))
                    chunk = os.read(fd, want)
                    if not chunk:
                        kind = "died"
                    else:
                        buf += chunk
                        if need is None and len(buf) == 8:
                            need = int.from_bytes(buf, "big")
                            buf.clear()
                            if need > self.memory:
                                kind = "memory"
                        if kind is None and need is not None and len(buf) == need:
                            try:
                                kind, value = pickle.loads(bytes(buf))
                            except (EOFError, pickle.UnpicklingError, ValueError):
                                kind = "died"
        except BaseException:
            # Stopped before its reply was read: end the process so no later query reads that reply.
            self.proc.kill()
            self.close()
            raise
        if kind == "ok":
            return value
        if kind == "error":
            raise value
        if kind in ("late", "memory"):
            self.proc.kill()
        code = self.close()
        if kind == "fatal":
            raise value
        if kind == "memory":
            raise MemoryError(f"the query used more than {self.memory // 2**20:,} MB and was stopped; narrow it")
        if kind == "late":
            raise TimeoutError(f"the query was stopped after {TIMEOUT_S} s; narrow it")
        raise RuntimeError(f"the {self.kind} process ended with code {code}")

    def close(self) -> int | None:
        """Stop the worker: its exit code."""
        if self.proc is None:
            return None
        proc, self.proc = self.proc, None
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            proc.wait(0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        return proc.returncode


class Tools:
    """The fenced tools of one toolset over project's store. call() needs no model, so a
    recorded query can be run again."""

    def __init__(self, project: Project, toolset: str):
        if toolset not in TOOLSETS:
            raise ValueError(f"no toolset {toolset!r}; choose one of {', '.join(TOOLSETS)}")
        self.names = TOOLSETS[toolset]
        self.con = connect(project, VISIBLE_TABLES)  # describe's fixed query alone
        self.db = Worker("sql", project, SQL_MEMORY)
        self.g = Worker("cypher", str(project.links), GRAPH_MEMORY) if "cypher" in self.names else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self.con.close()
        self.db.close()
        if self.g is not None:
            self.g.close()

    def specs(self) -> list[dict]:
        return [{"name": n, "description": TOOL_SPECS[n][0], "input_schema": TOOL_SPECS[n][1]} for n in self.names]

    def call(self, name: str, input: dict) -> tuple[str, int, bool]:
        """Run one tool: (text for the model, rows shown, truncated). Raises on refusal or error."""
        if name not in self.names or name == "submit_answer":
            tools = ", ".join(n for n in self.names if n != "submit_answer")
            raise Refused(f"there is no tool {name!r} here; the query tools are {tools}")
        if name == "describe":
            return self.describe()
        query = input.get("query") if isinstance(input, dict) else None
        if not isinstance(query, str) or not query.strip():
            raise Refused("give the query as a string in 'query'")
        return self.sql(query) if name == "sql" else self.cypher(query)

    def describe(self) -> tuple[str, int, bool]:
        # The whole schema fits in one result only with VARCHAR, the commonest type, left unsaid.
        rows = self.con.execute(
            "SELECT table_name, string_agg(column_name || if(data_type = 'VARCHAR', '', ' ' || data_type), ', ' "
            "ORDER BY column_index) FROM duckdb_columns() WHERE NOT internal GROUP BY 1 ORDER BY 1").fetchall()
        tables = ["Tables (sql; a column with no type is VARCHAR):"] + [f"{t}({cols})" for t, cols in rows]
        lines = []
        if self.g is not None:
            props: dict[str, list[str]] = {}
            for r in self.g.query("CALL db.schema.nodeTypeProperties()"):
                props.setdefault(r["nodeType"], []).append(r["propertyName"])
            lines += ["Nodes (cypher):"] + [f"{t} {{{', '.join(sorted(p))}}}" for t, p in sorted(props.items())]
            rel_props: dict[str, list[str]] = {}
            for r in self.g.query("CALL db.schema.relTypeProperties()"):
                rel_props.setdefault(r["relType"][2:-1], []).extend([r["propertyName"]] if r["propertyName"] else [])
            pats = self.g.query("MATCH (a)-[r]->(b) RETURN DISTINCT labels(a)[0] AS a, type(r) AS t, "
                                "labels(b)[0] AS b ORDER BY t, a, b")
            lines += ["", "Relationships (cypher):"]
            for p in pats:
                names = sorted(rel_props.get(p["t"], []))
                lines.append(f"(:{p['a']})-[:{p['t']}{' {' + ', '.join(names) + '}' if names else ''}]->(:{p['b']})")
            lines.append("")
        lines += tables  # the graph comes first where there is one
        # Never cut, unlike a query's rows: the schema is as long as it is, and a cut would hide a table.
        return "\n".join(lines), len(lines), False

    def sql(self, query: str) -> tuple[str, int, bool]:
        return _result(self.db.query(query, MAX_ROWS + 1))

    def cypher(self, query: str) -> tuple[str, int, bool]:
        try:
            rows = self.g.query(query, MAX_ROWS + 1)
        except relate.OperationalError as e:
            if "WriteOnReadOnly" in str(e):
                raise Refused("the graph is read-only: CREATE, MERGE, SET, REMOVE and DELETE cannot run") from None
            raise
        return _result(rows)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _plain(block) -> dict:
    """A content block as plain JSON, without signatures or encrypted data."""
    d = block.model_dump(mode="json") if hasattr(block, "model_dump") else dict(block)
    drop = {"signature"} | ({"data"} if d.get("type") == "redacted_thinking" else set())
    return {k: v for k, v in d.items() if k not in drop and "encrypted" not in k}


def _retryable(e: Exception) -> bool:
    import anthropic
    if isinstance(e, anthropic.APIConnectionError):
        return True
    return isinstance(e, anthropic.APIStatusError) and (e.status_code in RETRY_STATUS or e.status_code >= 500)


def _create(client, write, run_id: str, iteration: int, sleep, **request):
    """The model's response for one step, retrying what may pass, or None when it failed."""
    for attempt in range(1, ATTEMPTS + 1):
        line = {"type": "api_call", "run_id": run_id, "iteration": iteration, "attempt": attempt,
                "started_at": _now()}
        t = time.perf_counter()
        try:
            response = client.messages.create(**request)
        except Exception as e:
            write(line | {"latency_ms": round((time.perf_counter() - t) * 1000),
                          "request_id": getattr(e, "request_id", None), "stop_reason": None, "usage": None,
                          "content": [], "error": f"{type(e).__name__}: {e}"})
            if attempt == ATTEMPTS or not _retryable(e):
                return None
            sleep(BACKOFF_S * 2 ** (attempt - 1))
            continue
        u = response.usage
        write(line | {"latency_ms": round((time.perf_counter() - t) * 1000),
                      "request_id": getattr(response, "_request_id", None), "stop_reason": response.stop_reason,
                      "usage": {k: getattr(u, k, None) for k in ("input_tokens", "output_tokens",
                                                                "cache_creation_input_tokens",
                                                                "cache_read_input_tokens")},
                      "content": [_plain(b) for b in response.content], "error": None})
        return response
    return None


def run(project: Project, question: str, client, toolset: str = "graph-first", model: str = MODEL,
        max_steps: int = MAX_STEPS, question_id: str | None = None, sleep=time.sleep) -> dict:
    """Answer question with the toolset's tools, recording every step. Returns run_id, status,
    answer, evidence, steps, tool_calls, seconds and record (the raw record's path)."""
    run_id = secrets.token_hex(6)
    path = project.log / "asks" / f"{run_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    status, answer, evidence, steps, n_tools = "loop_cap", None, [], 0, 0
    with Tools(project, toolset) as tools, path.open("a", encoding="utf-8") as log:
        def write(record: dict) -> None:
            log.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            log.flush()

        write({"type": "run", "run_id": run_id, "question": question, "model": model, "toolset": toolset,
               "max_steps": max_steps, "started_at": _now()}
              | ({"question_id": question_id} if question_id is not None else {}))
        request = dict(model=model, max_tokens=MAX_TOKENS, system=system_prompt(toolset), tools=tools.specs(),
                       messages=[{"role": "user", "content": question}], cache_control={"type": "ephemeral"})
        for iteration in range(1, max_steps + 1):
            steps = iteration
            response = _create(client, write, run_id, iteration, sleep, **request)
            if response is None:
                status = "api_error"
                break
            # Sent back as it came, thinking blocks and their signatures included.
            request["messages"].append({"role": "assistant", "content": response.content})
            if response.stop_reason == "end_turn":
                status = "answered_text"
                answer = "\n".join(b.text for b in response.content if b.type == "text")
                break
            uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not uses:
                status = f"stopped_{response.stop_reason}"
                break
            results, submitted = [], None
            for b in uses:
                started, t = _now(), time.perf_counter()
                text, rows, truncated, error = "", 0, False, None
                try:
                    if b.name == "submit_answer":
                        a, ev = b.input.get("answer"), b.input.get("evidence")
                        if not isinstance(a, str) or not isinstance(ev, list) or not all(isinstance(x, str) for x in ev):
                            raise Refused("submit_answer needs answer, a string, and evidence, a list of strings")
                        submitted, text = (a, ev), "Answer recorded."
                    else:
                        text, rows, truncated = tools.call(b.name, b.input)
                except Exception as e:
                    error, text = e, f"{type(e).__name__}: {e}"
                if iteration == max_steps - 1 and b is uses[-1]:
                    text += "\n\n" + LAST_STEP
                write({"type": "tool_call", "run_id": run_id, "iteration": iteration, "tool_use_id": b.id,
                       "name": b.name, "input": b.input, "output": text, "rows": rows, "truncated": truncated,
                       "success": error is None, "error_type": type(error).__name__ if error else None,
                       "error": str(error) if error else None, "started_at": started,
                       "duration_ms": round((time.perf_counter() - t) * 1000)})
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": text,
                                **({"is_error": True} if error else {})})
            n_tools += len(uses)
            if submitted:
                status, (answer, evidence) = "answered", submitted
                break
            request["messages"].append({"role": "user", "content": results})
        seconds = time.perf_counter() - t0
        write({"type": "end", "run_id": run_id, "status": status, "answer": answer, "evidence": evidence,
               "ended_at": _now(), "duration_ms": round(seconds * 1000)})
    return {"run_id": run_id, "status": status, "answer": answer, "evidence": evidence, "steps": steps,
            "tool_calls": n_tools, "seconds": round(seconds, 3), "record": str(path)}


def client():
    """The real SDK client, with its own retries off so every attempt is recorded here."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("echtpy: echtpy ask needs a model key; set ANTHROPIC_API_KEY")
    import anthropic
    return anthropic.Anthropic(max_retries=0)
