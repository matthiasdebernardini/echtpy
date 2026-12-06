"""echtpy ask: the loop, its raw record and its fences, driven by a scripted client. No model key
is used or needed."""
import copy
import dataclasses
import json
import os
import re
import threading
import time

import anthropic
import duckdb
import httpx2
import pytest

import fixture
from echtpy import ask, cli, project

# A name that starts with ask_: the tables of echtpy's own runs, which the tools must not see.
# task_id and task_refs hold the same letters and are not hidden.
HIDDEN = re.compile(r"\bask_")

RUN_FIELDS = {"type", "run_id", "question", "model", "toolset", "max_steps", "started_at"}
API_FIELDS = {"type", "run_id", "iteration", "attempt", "started_at", "latency_ms", "request_id", "stop_reason",
              "usage", "content", "error"}
TOOL_FIELDS = {"type", "run_id", "iteration", "tool_use_id", "name", "input", "output", "rows", "truncated",
               "success", "error_type", "error", "started_at", "duration_ms"}
END_FIELDS = {"type", "run_id", "status", "answer", "evidence", "ended_at", "duration_ms"}


# ---- a stand-in for the SDK -----------------------------------------------------------------

class Block:
    def model_dump(self, mode=None):
        return dataclasses.asdict(self)


@dataclasses.dataclass
class Text(Block):
    text: str
    type: str = "text"


@dataclasses.dataclass
class Thinking(Block):
    thinking: str
    signature: str = "c2lnbmF0dXJl"
    type: str = "thinking"


@dataclasses.dataclass
class ToolUse(Block):
    id: str
    name: str
    input: dict
    type: str = "tool_use"


@dataclasses.dataclass
class Usage:
    input_tokens: int = 100
    output_tokens: int = 20
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclasses.dataclass
class Response:
    content: list
    stop_reason: str = "tool_use"
    usage: Usage = dataclasses.field(default_factory=Usage)
    _request_id: str = "req_test"


class Script:
    """A client whose messages.create returns (or raises) the prepared steps in turn, and keeps
    a copy of every request."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []
        self.messages = self

    def create(self, **request):
        self.requests.append(copy.deepcopy(request))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def tools(*calls, thinking=None) -> Response:
    """One turn that calls the tools given as (id, name, input)."""
    return Response(([Thinking(thinking)] if thinking else []) + [ToolUse(*c) for c in calls])


def submit(id_="tu_submit", answer="C2 added store.py", evidence=("c2",)) -> Response:
    return tools((id_, "submit_answer", {"answer": answer, "evidence": list(evidence)}))


REQUEST = httpx2.Request("POST", "https://api.invalid/v1/messages")


def status_error(cls, code: int):
    return cls("refused", response=httpx2.Response(code, request=REQUEST, headers={"request-id": "req_err"}),
               body=None)


def records(result) -> list[dict]:
    with open(result["record"]) as f:
        return [json.loads(line) for line in f]


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    """The invented project, ingested. No real history and no model key are in reach."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fx = fixture.build(tmp_path)
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return fx


@pytest.fixture
def proj(fx):
    return project.resolve(repo=fx.repo, store=fx.store, log=fx.log, transcripts=fx.transcripts,
                           recorded_root=fx.recorded_root)


# ---- the loop -------------------------------------------------------------------------------

def test_describe_query_submit(fx, proj):
    c2 = fx.commits["C2"]
    script = Script(
        tools(("tu_1", "describe", {}), thinking="Look at the schema first."),
        tools(("tu_2", "sql", {"query": "SELECT hash FROM commits WHERE subject = 'add store'"})),
        submit(answer="add store", evidence=[c2]))
    result = ask.run(proj, "which commit added the store?", script)
    assert re.fullmatch(r"[0-9a-f]{12}", result["run_id"])
    assert result | {"seconds": 0} == {
        "run_id": result["run_id"], "status": "answered", "answer": "add store", "evidence": [c2], "steps": 3,
        "tool_calls": 3, "seconds": 0, "record": str(proj.log / "asks" / f"{result['run_id']}.jsonl")}

    lines = records(result)
    assert [r["type"] for r in lines] == ["run", "api_call", "tool_call", "api_call", "tool_call", "api_call",
                                          "tool_call", "end"]
    run, api1, describe, api2, sql, api3, sub, end = lines
    assert set(run) == RUN_FIELDS  # no question_id unless eval started the run
    assert run | {"started_at": None} == {"type": "run", "run_id": result["run_id"],
                                          "question": "which commit added the store?", "model": "claude-opus-5-5",
                                          "toolset": "graph-first", "max_steps": 8, "started_at": None}
    assert all(set(a) == API_FIELDS for a in (api1, api2, api3))
    assert [(a["iteration"], a["attempt"], a["error"]) for a in (api1, api2, api3)] == [(1, 1, None), (2, 1, None),
                                                                                    (3, 1, None)]
    assert api1["request_id"] == "req_test" and api1["stop_reason"] == "tool_use"
    assert api1["usage"] == {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 0,
                             "cache_read_input_tokens": 0}
    # The signature never reaches the record.
    assert api1["content"] == [{"type": "thinking", "thinking": "Look at the schema first."},
                               {"type": "tool_use", "id": "tu_1", "name": "describe", "input": {}}]
    assert all(set(t) == TOOL_FIELDS for t in (describe, sql, sub))
    assert describe["name"] == "describe" and "commits(hash" in describe["output"] and describe["success"]
    assert sql | {"started_at": None, "duration_ms": None} == {
        "type": "tool_call", "run_id": result["run_id"], "iteration": 2, "tool_use_id": "tu_2", "name": "sql",
        "input": {"query": "SELECT hash FROM commits WHERE subject = 'add store'"},
        "output": json.dumps({"hash": c2}), "rows": 1, "truncated": False, "success": True, "error_type": None,
        "error": None, "started_at": None, "duration_ms": None}
    assert sub["name"] == "submit_answer" and sub["success"]
    assert set(end) == END_FIELDS
    assert (end["status"], end["answer"], end["evidence"]) == ("answered", "add store", [c2])


def test_content_goes_back_unchanged(proj):
    first = tools(("tu_1", "describe", {}), ("tu_2", "sql", {"query": "SELECT 1 AS one"}),
                  thinking="Two calls at once.")
    script = Script(first, submit())
    ask.run(proj, "q", script, question_id="q01")
    one, two = script.requests
    assert one["model"] == "claude-opus-5-5" and one["cache_control"] == {"type": "ephemeral"}
    assert "output_config" not in one and "thinking" not in one
    assert one["messages"] == [{"role": "user", "content": "q"}]
    assert two["messages"][1] == {"role": "assistant", "content": first.content}
    assert two["messages"][1]["content"][0].signature == "c2lnbmF0dXJl"
    results = two["messages"][2]
    assert results["role"] == "user" and [r["tool_use_id"] for r in results["content"]] == ["tu_1", "tu_2"]
    assert results["content"][1]["content"] == '{"one": 1}'


def test_question_id_is_recorded(proj):
    result = ask.run(proj, "q", Script(submit()), question_id="q01")
    assert records(result)[0]["question_id"] == "q01"


def test_log_only_has_no_cypher(proj):
    script = Script(tools(("tu_1", "cypher", {"query": "MATCH (n) RETURN count(n) AS n"})), submit())
    result = ask.run(proj, "q", script, toolset="log-only")
    assert [t["name"] for t in script.requests[0]["tools"]] == ["describe", "sql", "submit_answer"]
    assert "Cypher" not in script.requests[0]["system"]
    call = records(result)[2]
    assert (call["success"], call["error_type"]) == (False, "Refused")
    assert "no tool 'cypher'" in call["output"]
    assert script.requests[1]["messages"][2]["content"][0]["is_error"] is True
    assert result["status"] == "answered"
    with ask.Tools(proj, "log-only") as t, pytest.raises(ask.Refused, match="no tool 'cypher'"):
        t.call("cypher", {"query": "RETURN 1"})
    graph = Script(submit())
    ask.run(proj, "q", graph)
    assert [t["name"] for t in graph.requests[0]["tools"]] == ["describe", "cypher", "sql", "submit_answer"]


def test_row_and_character_caps(proj):
    with ask.Tools(proj, "graph-first") as t:
        text, rows, truncated = t.call("sql", {"query": "SELECT range AS i FROM range(100)"})
        assert (rows, truncated) == (50, True)
        assert text.splitlines()[49] == '{"i": 49}' and "Narrow the query" in text.splitlines()[-1]
        text, rows, truncated = t.call("sql", {"query": "SELECT repeat('x', 300) AS s FROM range(20)"})
        assert truncated and rows == 12 and len(text.rsplit("\n", 1)[0]) <= ask.MAX_CHARS
        text, rows, truncated = t.call("cypher", {"query": "UNWIND range(1, 60) AS i RETURN i"})
        assert (rows, truncated) == (50, True)
        assert t.call("sql", {"query": "SELECT 1 AS a WHERE false"}) == ("(no rows)", 0, False)


def test_last_step_note_and_loop_cap(proj):
    turn = lambda n: tools((f"tu_{n}a", "describe", {}), (f"tu_{n}b", "sql", {"query": "SELECT 1 AS a"}))
    script = Script(turn(1), turn(2), turn(3))
    result = ask.run(proj, "q", script, max_steps=3)
    assert (result["status"], result["steps"], result["tool_calls"]) == ("loop_cap", 3, 6)
    step2, step3 = script.requests[1]["messages"][-1], script.requests[2]["messages"][-1]
    assert not any(ask.LAST_STEP in r["content"] for r in step2["content"])
    # Inside the last tool result of the turn before the last step, not as text after it.
    assert [b["type"] for b in step3["content"]] == ["tool_result", "tool_result"]
    assert ask.LAST_STEP not in step3["content"][0]["content"]
    assert step3["content"][1]["content"] == '{"a": 1}\n\n' + ask.LAST_STEP
    assert records(result)[-1]["status"] == "loop_cap"
    # The record keeps the exact text the model got.
    sent = {r["tool_use_id"]: r["content"] for r in step3["content"]}
    recorded = {r["tool_use_id"]: r["output"] for r in records(result) if r["type"] == "tool_call" and r["iteration"] == 2}
    assert recorded == sent


def test_end_turn_with_text(proj):
    result = ask.run(proj, "q", Script(Response([Text("It was C2.")], stop_reason="end_turn")))
    assert (result["status"], result["answer"], result["evidence"]) == ("answered_text", "It was C2.", [])


def test_other_stop_reason(proj):
    result = ask.run(proj, "q", Script(Response([Text("cut")], stop_reason="max_tokens")))
    assert result["status"] == "stopped_max_tokens"


@pytest.mark.parametrize("error", [status_error(anthropic.RateLimitError, 429),
                                   status_error(anthropic.InternalServerError, 529),
                                   anthropic.APIConnectionError(request=REQUEST)])
def test_retryable_error_is_retried(proj, error):
    slept = []
    result = ask.run(proj, "q", Script(error, submit()), sleep=slept.append)
    assert result["status"] == "answered" and len(slept) == 1
    calls = [r for r in records(result) if r["type"] == "api_call"]
    assert [(c["iteration"], c["attempt"]) for c in calls] == [(1, 1), (1, 2)]
    assert calls[0]["error"].startswith(type(error).__name__ + ": ") and calls[0]["usage"] is None
    assert calls[1]["error"] is None


def test_three_failed_attempts_end_the_run(proj):
    errors = [status_error(anthropic.RateLimitError, 429) for _ in range(3)]
    slept = []
    result = ask.run(proj, "q", Script(*errors), sleep=slept.append)
    assert result["status"] == "api_error" and len(slept) == 2
    assert [r["attempt"] for r in records(result) if r["type"] == "api_call"] == [1, 2, 3]


def test_non_retryable_error(proj):
    slept = []
    result = ask.run(proj, "q", Script(status_error(anthropic.BadRequestError, 400)), sleep=slept.append)
    assert result["status"] == "api_error" and slept == []
    lines = records(result)
    assert [r["type"] for r in lines] == ["run", "api_call", "end"]
    assert lines[1]["error"] == "BadRequestError: refused" and lines[1]["request_id"] == "req_err"


def test_tool_error_goes_back_and_the_run_continues(proj):
    script = Script(tools(("tu_1", "sql", {"query": "SELECT no_such_column FROM commits"})), submit())
    result = ask.run(proj, "q", script)
    assert result["status"] == "answered"
    call = records(result)[2]
    assert (call["success"], call["error_type"]) == (False, "BinderException")
    sent = script.requests[1]["messages"][2]["content"][0]
    assert sent["is_error"] is True and sent["content"].startswith("BinderException: ") and "no_such_column" in sent["content"]


def test_bad_submit_is_an_error_result(proj):
    script = Script(tools(("tu_1", "submit_answer", {"answer": 3})), submit())
    result = ask.run(proj, "q", script)
    assert result["status"] == "answered" and result["steps"] == 2
    assert "evidence, a list of strings" in script.requests[1]["messages"][2]["content"][0]["content"]


# ---- the fences -----------------------------------------------------------------------------

def outside_files(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("a,b\n1,2\n")
    other = tmp_path / "other.parquet"
    duckdb.connect().execute(f"COPY (SELECT 1 AS a) TO '{other}'")
    return secret, other


@pytest.mark.parametrize("query, message", [
    ("SELECT 1; SELECT 2", "exactly one statement, not 2"),
    ("INSERT INTO commits SELECT * FROM commits", "only a SELECT may run, and this is INSERT"),
    ("UPDATE commits SET subject = 'x'", "this is UPDATE"),
    ("DELETE FROM commits", "this is DELETE"),
    ("CREATE TABLE t AS SELECT 1", "this is CREATE"),
    ("COPY commits TO 'out.csv'", "this is COPY"),
    ("ATTACH ':memory:' AS m", "this is ATTACH"),
    ("INSTALL httpfs", "this is LOAD"),
    ("LOAD httpfs", "this is LOAD"),
    ("SET enable_external_access = true", "this is SET"),
    ("PRAGMA version", "this is PRAGMA"),
])
def test_sql_refuses_more_than_one_select(proj, query, message):
    with ask.Tools(proj, "graph-first") as t, pytest.raises(ask.Refused, match=re.escape(message)):
        t.call("sql", {"query": query})


def test_sql_reads_nothing_outside_the_store(proj, tmp_path):
    secret, other = outside_files(tmp_path)
    (proj.log / "asks").mkdir(parents=True, exist_ok=True)
    with ask.Tools(proj, "graph-first") as t:
        for q in [f"SELECT * FROM read_text('{secret}')", f"SELECT * FROM read_csv('{secret}')",
                  f"SELECT * FROM read_parquet('{other}')", f"SELECT * FROM glob('{proj.log}/*')",
                  f"SELECT * FROM read_text('{proj.log}/*.jsonl')",
                  "SELECT * FROM read_csv('https://example.invalid/a.csv')"]:
            with pytest.raises(Exception, match="Cannot access file"):
                t.call("sql", {"query": q})
        with pytest.raises(Exception, match="getenv does not exist"):
            t.call("sql", {"query": "SELECT getenv('HOME')"})
        # An ordinary SELECT with a join still works, after every refusal.
        text, rows, _ = t.call("sql", {"query": "SELECT c.short, s.session_id FROM commits c "
                                                "JOIN commit_sessions s USING (hash) ORDER BY c.committed_at"})
        assert rows == 3 and fixture.S1 in text.splitlines()[0]


def test_sql_reads_nothing_in_the_working_directory(proj, tmp_path, monkeypatch):
    """DuckDB would make its temp directory, .tmp under the working directory, readable."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".tmp").mkdir()
    (tmp_path / ".tmp" / "planted.txt").write_text("planted")
    with ask.Tools(proj, "graph-first") as t:
        assert t.call("sql", {"query": "SELECT current_setting('allowed_directories') AS a"})[0] == '{"a": []}'
        for q in ["SELECT content FROM read_text('.tmp/planted.txt')", "SELECT file FROM glob('.tmp/*')",
                  f"SELECT content FROM read_text('{tmp_path / '.tmp' / 'planted.txt'}')"]:
            with pytest.raises(Exception, match="Cannot access file"):
                t.call("sql", {"query": q})


def test_sql_memory_is_capped(proj):
    with ask.Tools(proj, "log-only") as t:
        assert t.call("sql", {"query": "SELECT current_setting('memory_limit') AS m"})[0] == '{"m": "953.6 MiB"}'
        # About 10 GB uncapped; stopped at the limit, and the connection still works after it.
        with pytest.raises(duckdb.OutOfMemoryException):
            t.call("sql", {"query": "SELECT count(*) FROM (SELECT range AS k, count(*) FROM range(3000000000) "
                                    "GROUP BY 1)"})
        assert t.call("sql", {"query": "SELECT count(*) AS n FROM commits"})[0] == '{"n": 5}'


# The sql process, except that SELECT 1 AS a fails with the given error.
FAILING_WORKER = """
import duckdb
from echtpy import ask, worker
select = ask.select
def failing(con, query, *args):
    if query == "SELECT 1 AS a":
        raise duckdb.{0}({1!r})
    return select(con, query, *args)
ask.select = failing
worker.main()
"""


@pytest.mark.parametrize("error", [duckdb.InternalException("INTERNAL Error: Cannot create a string"),
                                   duckdb.FatalException("FATAL Error: database has been invalidated")])
def test_sql_connection_is_rebuilt_after_a_fatal_error(proj, tmp_path, monkeypatch, error):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".tmp").mkdir()
    (tmp_path / ".tmp" / "planted.txt").write_text("planted")
    monkeypatch.setattr(ask, "WORKER", ["-I", "-c", FAILING_WORKER.format(type(error).__name__, str(error))])
    with ask.Tools(proj, "log-only") as t:
        assert t.call("sql", {"query": "SELECT 2 AS a"})[0] == '{"a": 2}'
        pid = t.db.proc.pid
        with pytest.raises(type(error), match=re.escape(str(error))):
            t.call("sql", {"query": "SELECT 1 AS a"})
        assert t.db.proc is None  # the process with the invalidated database has ended
        assert t.call("sql", {"query": "SELECT count(*) AS n FROM commits"})[0] == '{"n": 5}'
        assert t.db.proc.pid != pid
        # Rebuilt behind the same fences.
        assert not HIDDEN.search(t.call("sql", {"query": "SHOW TABLES"})[0])
        with pytest.raises(Exception, match="Cannot access file"):
            t.call("sql", {"query": "SELECT content FROM read_text('.tmp/planted.txt')"})
        assert t.call("sql", {"query": "SELECT current_setting('lock_configuration') AS l"})[0] == '{"l": true}'


# The sql process, except that SELECT 1 AS a answers only after half a second.
SLOW_WORKER = """
import time
from echtpy import ask, worker
select = ask.select
def slow(con, query, *args):
    if query == "SELECT 1 AS a":
        time.sleep(0.5)
    return select(con, query, *args)
ask.select = slow
worker.main()
"""


@pytest.mark.parametrize("error", [PermissionError("ps denied"), KeyboardInterrupt()])
def test_a_query_stopped_while_waiting_leaves_no_reply_behind(proj, monkeypatch, error):
    monkeypatch.setattr(ask, "WORKER", ["-I", "-c", SLOW_WORKER])
    rss, calls = ask._rss, []

    def failing_once(pid):
        calls.append(pid)
        if len(calls) == 1:
            raise error
        return rss(pid)

    with ask.Tools(proj, "log-only") as t:
        monkeypatch.setattr(ask, "_rss", failing_once)
        with pytest.raises(type(error)):
            t.call("sql", {"query": "SELECT 1 AS a"})
        assert t.db.proc is None  # its unread reply ended with it
        assert t.call("sql", {"query": "SELECT 2 AS a"}) == ('{"a": 2}', 1, False)


@pytest.mark.parametrize("error", [BrokenPipeError(), KeyboardInterrupt()])
def test_a_worker_stopped_while_it_is_set_up_is_ended(proj, monkeypatch, error):
    # The first write tells a new worker what to open; if it fails, the next query's write
    # would be read in its place.
    dump, calls = ask.pickle.dump, []

    def failing_once(obj, file):
        calls.append(obj)
        if len(calls) == 1:
            raise error
        return dump(obj, file)

    with ask.Tools(proj, "log-only") as t:
        monkeypatch.setattr(ask.pickle, "dump", failing_once)
        with pytest.raises(type(error)):
            t.call("sql", {"query": "SELECT 1 AS a"})
        assert t.db.proc is None
        assert t.call("sql", {"query": "SELECT 2 AS a"}) == ('{"a": 2}', 1, False)


@pytest.mark.parametrize("query, name", [("SELECT 1 AS id, 2 AS id", "id"),
                                         ("SELECT count(*), count(*) FROM commits", "count_star()"),
                                         ("SELECT * FROM commits a JOIN commits b ON a.hash = b.hash", "hash")])
def test_sql_refuses_duplicate_column_names(proj, query, name):
    with ask.Tools(proj, "log-only") as t:
        with pytest.raises(ask.Refused, match=re.escape(repr(name))):
            t.call("sql", {"query": query})
        text = t.call("sql", {"query": "SELECT a.hash AS a, b.hash AS b FROM commits a "
                                       "JOIN commits b ON a.hash = b.hash LIMIT 1"})[0]
        assert list(json.loads(text)) == ["a", "b"]
    # The positional rows evaluate reads keep both columns.
    assert ask.select(ask.connect(proj, ask.VISIBLE_TABLES), "SELECT 1 AS id, 2 AS id") == (["id", "id"], [(1, 2)])


def test_sql_errors_are_duckdbs_own(proj):
    # The class and the text a query's error has in DuckDB itself; a recorded BinderException is
    # replayed and compared.
    plain = ask.connect(proj, ask.VISIBLE_TABLES)
    with ask.Tools(proj, "log-only") as t:
        for q in ["SELECT no_such_column FROM commits", "SELEC 1", "SELECT error('boom') AS e",
                  "SELECT CAST('x' AS INTEGER) AS i", "SELECT * FROM read_text('/etc/hosts')",
                  "SELECT * FROM ask_runs"]:
            with pytest.raises(duckdb.Error) as expected:
                plain.execute(q).fetchall()
            with pytest.raises(duckdb.Error) as got:
                t.call("sql", {"query": q})
            assert (type(got.value), str(got.value)) == (type(expected.value), str(expected.value))
    plain.close()


def test_sql_timeout(proj, monkeypatch):
    monkeypatch.setattr(ask, "TIMEOUT_S", 0.5)
    with ask.Tools(proj, "log-only") as t:
        with pytest.raises(TimeoutError, match="stopped after 0.5 s"):
            t.call("sql", {"query": "SELECT sum(range) FROM range(1000000000000000)"})
        assert t.call("sql", {"query": "SELECT 1 AS a"}) == ('{"a": 1}', 1, False)


def test_sql_late_worker_is_killed(proj, monkeypatch):
    # The worker starts with an engine timeout of 60 s, standing for a query DuckDB cannot
    # interrupt: the parent's own clock still ends the call.
    monkeypatch.setattr(ask, "TIMEOUT_S", 60)
    with ask.Tools(proj, "log-only") as t:
        t.call("sql", {"query": "SELECT 1 AS a"})
        monkeypatch.setattr(ask, "TIMEOUT_S", 1)
        t0 = time.perf_counter()
        with pytest.raises(TimeoutError, match=re.escape("the query was stopped after 1 s; narrow it")):
            t.call("sql", {"query": "SELECT sum(a.range * b.range) AS s FROM range(1000000) a, range(1000000) b"})
        assert time.perf_counter() - t0 < 3
        assert t.db.proc is None
        assert t.call("sql", {"query": "SELECT 2 AS a"}) == ('{"a": 2}', 1, False)


def test_sql_memory_cap(proj, monkeypatch):
    # DuckDB turns the result into Python values in one call that holds the GIL and that its
    # own memory limit does not count: in the asking process that took 5.7 GB.
    monkeypatch.setattr(ask, "SQL_MEMORY", 300 * 2**20)
    with ask.Tools(proj, "log-only") as t:
        t.call("sql", {"query": "SELECT 1 AS a"})
        start, peak, done = ask._rss(os.getpid()), [], threading.Event()

        def sample():
            while not done.wait(0.05):
                peak.append(ask._rss(os.getpid()))

        sampler = threading.Thread(target=sample)
        sampler.start()
        t0 = time.perf_counter()
        try:
            with pytest.raises(MemoryError, match=re.escape("the query used more than 300 MB and was stopped; narrow it")):
                t.call("sql", {"query": "SELECT list(range(0, 40000000)) AS x"})
        finally:
            done.set()
            sampler.join()
        assert time.perf_counter() - t0 < 5
        assert max(peak) - start < 200 * 2**20
        assert t.db.proc is None
        assert t.call("sql", {"query": "SELECT count(*) AS n FROM commits"})[0] == '{"n": 5}'


def test_cypher_timeout(proj, monkeypatch):
    monkeypatch.setattr(ask, "TIMEOUT_S", 1)
    with ask.Tools(proj, "graph-first") as t:
        with pytest.raises(Exception, match="timed out"):
            t.call("cypher", {"query": "UNWIND range(1, 1000000000) AS i WITH i WHERE i < 0 RETURN count(*) AS n"})
        assert t.call("cypher", {"query": "RETURN 1 AS a"}) == ('{"a": 1}', 1, False)


def test_cypher_runaway_path_is_stopped(proj):
    # Relate's own timeout let this run for minutes and tens of GB: the worker is stopped instead.
    with ask.Tools(proj, "graph-first") as t:
        t0 = time.perf_counter()
        with pytest.raises((TimeoutError, MemoryError), match="was stopped"):
            t.call("cypher", {"query": "MATCH p=(a)-[*]-(b)-[*]-(c) RETURN p"})
        assert time.perf_counter() - t0 < ask.TIMEOUT_S + 2
        assert t.call("cypher", {"query": "RETURN 1 AS a"}) == ('{"a": 1}', 1, False)


def test_cypher_late_worker_is_killed(proj, monkeypatch):
    # The worker starts with an engine timeout of 60 s, standing for one the engine does not
    # keep: the parent's own clock still ends the call.
    monkeypatch.setattr(ask, "TIMEOUT_S", 60)
    with ask.Tools(proj, "graph-first") as t:
        t.g.query("RETURN 1")
        monkeypatch.setattr(ask, "TIMEOUT_S", 1)
        t0 = time.perf_counter()
        with pytest.raises(TimeoutError, match="stopped after 1 s"):
            t.call("cypher", {"query": "UNWIND range(1, 1000000000000) AS i WITH i WHERE i < 0 RETURN count(*) AS n"})
        assert time.perf_counter() - t0 < 3
        assert t.g.proc is None
        assert t.call("cypher", {"query": "RETURN 2 AS a"}) == ('{"a": 2}', 1, False)


def test_cypher_memory_cap(proj, monkeypatch):
    monkeypatch.setattr(ask, "GRAPH_MEMORY", 200 * 2**20)
    with ask.Tools(proj, "graph-first") as t:
        with pytest.raises(MemoryError, match="more than 200 MB"):
            t.call("cypher", {"query": "MATCH p=(a)-[*]-(b)-[*]-(c) RETURN count(p) AS n"})
        assert t.call("cypher", {"query": "RETURN 1 AS a"}) == ('{"a": 1}', 1, False)


def test_the_memory_cap_counts_the_query_process_alone(proj, monkeypatch):
    # On Linux, getrusage starts a new process's peak at its parent's peak: a parent that holds
    # more than the cap must not end a small query.
    # The cap sits well above an idle worker (230 MB for sql on emulated amd64 Linux) and below
    # what this process holds.
    monkeypatch.setattr(ask, "GRAPH_MEMORY", 400 * 2**20)
    monkeypatch.setattr(ask, "SQL_MEMORY", 400 * 2**20)
    held = b"x" * (600 * 2**20)
    with ask.Tools(proj, "graph-first") as t:
        assert t.call("cypher", {"query": "RETURN 1 AS a"}) == ('{"a": 1}', 1, False)
        assert t.call("sql", {"query": "SELECT 1 AS a"}) == ('{"a": 1}', 1, False)
    assert len(held) == 600 * 2**20


@pytest.mark.parametrize("query", ["CREATE (:Commit {hash: 'x'})", "MATCH (c:Commit) SET c.subject = 'x'",
                                   "MATCH (c:Commit) DETACH DELETE c", "MERGE (:File {path: 'x'})"])
def test_cypher_refuses_writes(proj, query):
    with ask.Tools(proj, "graph-first") as t:
        with pytest.raises(ask.Refused, match="the graph is read-only"):
            t.call("cypher", {"query": query})
        assert t.call("cypher", {"query": "MATCH (c:Commit) RETURN count(c) AS n"})[0] == '{"n": 5}'


def test_ask_tables_are_hidden(fx, proj, capsys):
    ask.run(proj, "which commit added the store?", Script(submit()))
    cli.main([*fx.args(), "ingest", "--json"])
    assert json.loads(capsys.readouterr().out)["tables"]["ask_runs"] == 1
    with ask.Tools(proj, "graph-first") as t:
        assert not HIDDEN.search(t.call("describe", {})[0])
        assert not HIDDEN.search(t.call("sql", {"query": "SHOW TABLES"})[0])
        assert not HIDDEN.search(t.call("sql", {"query": "SELECT table_name FROM duckdb_columns()"})[0])
        with pytest.raises(Exception, match="ask_runs does not exist"):
            t.call("sql", {"query": "SELECT * FROM ask_runs"})
        with pytest.raises(Exception, match="Cannot access file"):
            t.call("sql", {"query": f"SELECT * FROM read_parquet('{proj.tables / 'ask_runs.parquet'}')"})


# ---- the command line -----------------------------------------------------------------------

def run_cli(capsys, *args) -> tuple[int, str, str]:
    status = 0
    try:
        cli.main(list(args))
    except SystemExit as e:
        status = e.code
    out = capsys.readouterr()
    return status, out.out, out.err


def test_no_key(fx, capsys):
    status, out, err = run_cli(capsys, *fx.args(), "ask", "which commit added the store?")
    assert status == 2 and out == ""
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: ") and "ANTHROPIC_API_KEY" in err


def test_no_store(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    status, out, err = run_cli(capsys, *fx.args(), "ask", "q")
    assert status == 2 and out == ""
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: ") and "echtpy ingest" in err


def test_cli_output(fx, proj, capsys, monkeypatch):
    c2 = fx.commits["C2"]
    monkeypatch.setattr(ask, "client", lambda: Script(tools(("tu_1", "describe", {})),
                                                      submit(answer="C2", evidence=[c2, fixture.S1])))
    status, out, _ = run_cli(capsys, *fx.args(), "ask", "q", "--toolset", "log-only")
    assert status == 0
    answer, ev1, ev2, last = out.splitlines()
    assert (answer, ev1, ev2) == ("C2", c2, fixture.S1)
    m = re.fullmatch(r"run ([0-9a-f]{12}): 2 steps, 2 tool calls, [\d.]+ s; record (.+)", last)
    assert m and m.group(2) == str(proj.log / "asks" / f"{m.group(1)}.jsonl")
    assert records({"record": m.group(2)})[0]["toolset"] == "log-only"
