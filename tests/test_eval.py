"""echtpy eval: grading, the latest run, replay, the printed table and --live, on the invented
project. Runs come from the scripted client or are written by hand; no model key is used."""
import itertools
import json
import secrets
from pathlib import Path

import anthropic
import httpx2
import pytest

import fixture
from echtpy import ask, cli, evaluate, project
from test_ask import Response, Script, Usage, submit, tools
from test_demo import clone  # noqa: F401 (a fixture)

QUESTIONS_FILE = Path(__file__).with_name("eval_questions.json")
QUESTIONS = json.loads(QUESTIONS_FILE.read_text())
TEXT = {q["id"]: q["question"] for q in QUESTIONS}
TOOLSETS = list(ask.TOOLSETS)


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    ingest(fx, capsys)
    return fx


@pytest.fixture
def proj(fx):
    return project.resolve(repo=fx.repo, store=fx.store, log=fx.log, transcripts=fx.transcripts,
                           recorded_root=fx.recorded_root)


def ingest(fx, capsys) -> None:
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()


def run_cli(capsys, *args) -> tuple[int, str, str]:
    status = 0
    try:
        cli.main(list(args))
    except SystemExit as e:
        status = e.code
    out = capsys.readouterr()
    return status, out.out, out.err


def questions_file(tmp_path, *ids, extra=()) -> Path:
    path = tmp_path / f"questions-{secrets.token_hex(3)}.json"
    path.write_text(json.dumps([q for q in QUESTIONS if q["id"] in ids] + list(extra)))
    return path


def record(fx, question_id, toolset, started, answer, evidence=(), calls=(), duration_ms=2000, question=None) -> str:
    """A finished run's raw record written by hand: one step per (tool, query, output) in
    calls, then submit_answer. Every step costs 1,000 tokens in and 100 out. The run is asked
    with the question's current text unless question gives other wording."""
    rid = secrets.token_hex(6)
    question = question if question is not None else TEXT.get(question_id, "q")
    lines = [{"type": "run", "run_id": rid, "question": question, "model": ask.MODEL, "toolset": toolset, "max_steps": 8,
              "started_at": started} | ({"question_id": question_id} if question_id else {})]
    steps = [(name, {"query": query}, output) for name, query, output in calls]
    steps.append(("submit_answer", {"answer": answer, "evidence": list(evidence)}, "Answer recorded."))
    for it, (name, input_, output) in enumerate(steps, 1):
        tid = f"toolu_{rid}_{it}"
        lines.append({"type": "api_call", "run_id": rid, "iteration": it, "attempt": 1, "started_at": started,
                      "latency_ms": 10, "request_id": "req_test", "stop_reason": "tool_use",
                      "usage": {"input_tokens": 1000, "output_tokens": 100, "cache_creation_input_tokens": 0,
                                "cache_read_input_tokens": 0},
                      "content": [{"type": "tool_use", "id": tid, "name": name, "input": input_}], "error": None})
        lines.append({"type": "tool_call", "run_id": rid, "iteration": it, "tool_use_id": tid, "name": name,
                      "input": input_, "output": output, "rows": 1, "truncated": False, "success": True,
                      "error_type": None, "error": None, "started_at": started, "duration_ms": 1})
    lines.append({"type": "end", "run_id": rid, "status": "answered", "answer": answer, "evidence": list(evidence),
                  "ended_at": started, "duration_ms": duration_ms})
    path = fx.log / "asks" / f"{rid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in lines))
    return rid


def eval_json(capsys, fx, path) -> dict:
    status, out, _ = run_cli(capsys, *fx.args(), "eval", str(path), "--json")
    assert status == 0
    return json.loads(out)


def run_of(rep, question_id, toolset) -> dict:
    return next(r for r in rep["runs"] if (r["question_id"], r["toolset"]) == (question_id, toolset))


# ---- grading --------------------------------------------------------------------------------

def test_whole_tokens_ignoring_case(fx):
    full = fx.commits["C2"]
    short = full[:7]
    assert evaluate.appears("1", "commit 1.") and evaluate.appears("1", "(1)")
    assert not evaluate.appears("1", "12") and not evaluate.appears("1", "commit_1") and not evaluate.appears("12", "1")
    assert not evaluate.appears(short, full) and not evaluate.appears(full, short)
    assert evaluate.appears(short, f"the commit {short}, which") and evaluate.appears(full, f"[{full}]")
    assert evaluate.appears(fixture.ERR_BLAMED, fixture.ERR_BLAMED.upper())
    assert evaluate.appears(full.upper(), full)
    assert evaluate.appears("web/index.html", "it edited web/index.html.")
    assert not evaluate.appears("index.html", "web/index.htmlx")


def test_a_truth_value_must_stand_alone():
    for value, text in [("4", "-4"), ("4", "1.4"), ("tally/invoice.py", "other/tally/invoice.py"),
                        ("tally/invoice.py", "tally/invoice.py.bak"), ("tally/invoice.py", "tally/invoice.py/x")]:
        assert not evaluate.stands_alone(value, text), (value, text)
    for value, text in [("4", "4."), ("4", "**4**"), ("tally/invoice.py", "`tally/invoice.py`,")]:
        assert evaluate.stands_alone(value, text), (value, text)


def test_a_count_is_not_part_of_a_larger_number():
    wrong = [str(n) for n in range(1000) if n != 4]
    for text in ["There are 4,000 files.", "It is 4%.", "It is 4.5 files.", "It is \u22124.", "4\u20135 files",
                 "4\u20146 files"]:
        assert not evaluate.grade(text, ["4"], wrong), text
    for text in ["There are 2,123 files.", "There are 1\u202f123 files."]:
        assert not evaluate.grade(text, ["123"], []), text
    assert evaluate.grade("Values: 2, 123.", ["123"], [])
    for text in ["The answer is 4.", "4, and no more", "There are 4 files."]:
        assert evaluate.grade(text, ["4"], wrong), text


def test_grading(fx):
    c2, c4 = fx.commits["C2"], fx.commits["C4"]
    assert evaluate.grade(f"It was {c2}.", [c2], [])
    assert not evaluate.grade("see the evidence", [c2], [])             # the answer itself must name it
    assert not evaluate.grade(None, [c2], [])
    assert not evaluate.grade(f"It was {c2[:7]}.", [c2], [])            # a short hash is not the full one
    assert not evaluate.grade(c2, [c2, fixture.S1], [])                  # every truth value is needed
    assert evaluate.grade(f"{c2} in {fixture.S1}", [c2, fixture.S1], [])
    assert not evaluate.grade(f"{c2}, or maybe {c4}", [c2], [c4])       # a wrong value fails it
    assert not evaluate.grade(f"{c2} or {c4.upper()}", [c2], [c4])
    assert evaluate.grade("3 of them", ["3"], ["5"])
    assert not evaluate.grade("3 of 5", ["3"], ["5"])
    assert not evaluate.grade("13", ["3"], [])
    assert not evaluate.grade("-4", ["4"], ["5"])                        # a truth value must stand alone
    assert not evaluate.grade("other/tally/invoice.py", ["tally/invoice.py"], ["x"])
    # A wrong value glued to the answer is still a hedge.
    assert not evaluate.grade("3, or 4-5", ["3"], ["4", "5"])
    assert not evaluate.grade("3 (or 3.5)", ["3"], ["5"])
    assert not evaluate.grade("tally/invoice.py, or demo-app/tally/cli.py", ["tally/invoice.py"], ["tally/cli.py"])


def test_the_question_file_on_the_fixture(fx, proj):
    c, r = fx.commits, fx.runs
    got = {qid: (sorted(truth), sorted(wrong)) for qid, (truth, wrong) in evaluate.answers(proj, QUESTIONS).items()}

    def others(values, *truth):
        return sorted(str(v) for v in values if v not in truth)

    # Every wrong set is the whole rest of the answer's kind.
    assert got == {
        "q01": ([c["C2"]], others(c.values(), c["C2"])),
        "q02": ([fixture.S2], [fixture.S1, fixture.S3]),
        "q03": ([r["s1_prompt"]], others(r.values(), r["s1_prompt"])),
        "q04": ([fixture.S1], [fixture.S2, fixture.S3]),
        "q05": (["3"], others(range(1000), 3)),
        "q06": (["2"], others(range(1000), 2)),
        "q07": ([r["s3_prompt"]], others(r.values(), r["s3_prompt"])),  # the run with no prompt too
        "q08": (sorted([fixture.ERR_BLAMED, c["C2"]]),
                sorted([fixture.ERR_UNKNOWN] + [h for k, h in c.items() if k != "C2"])),
    }
    kinds = {q["kind"] for q in QUESTIONS}
    assert {"one hop", "several hops", "count", "text"} <= kinds and 6 <= len(QUESTIONS) <= 8


# ---- recorded runs --------------------------------------------------------------------------

def test_nothing_recorded(fx, capsys):
    status, out, _ = run_cli(capsys, *fx.args(), "eval", str(QUESTIONS_FILE))
    assert status == 0
    lines = out.splitlines()
    assert sum("graph-first: not recorded  |  log-only: not recorded" in line for line in lines) == len(QUESTIONS)
    assert f"graph-first: 0 of 0 correct ({len(QUESTIONS)} not recorded); mean - steps, - tool calls, - s; " \
           "tokens 0 in, 0 out; $-; queries: 0 cypher, 0 sql" in lines
    assert lines[-1] == "replayed 0 recorded queries against the store: 0 gave the same rows"


def test_latest_run_wins_and_other_runs_are_ignored(fx, capsys, tmp_path):
    c2, c4 = fx.commits["C2"], fx.commits["C4"]
    record(fx, "q01", "graph-first", "2026-12-10T10:00:00Z", c2)
    newest_gf = record(fx, "q01", "graph-first", "2026-12-10T11:00:00Z", c4)
    record(fx, "q01", "graph-first", "2026-12-10T09:00:00Z", c2)
    record(fx, "q01", "log-only", "2026-12-10T10:00:00Z", c4)
    newest_lo = record(fx, "q01", "log-only", "2026-12-10T12:00:00Z", c2)
    record(fx, None, "log-only", "2026-12-10T13:00:00Z", c4)             # not started by echtpy eval
    record(fx, "q99", "log-only", "2026-12-10T13:00:00Z", c4)            # not in this question set
    ingest(fx, capsys)
    rep = eval_json(capsys, fx, questions_file(tmp_path, "q01"))
    gf, lo = run_of(rep, "q01", "graph-first"), run_of(rep, "q01", "log-only")
    assert (gf["run_id"], gf["correct"]) == (newest_gf, False)
    assert (lo["run_id"], lo["correct"]) == (newest_lo, True)
    assert len(rep["runs"]) == 2


def test_a_run_for_other_wording_is_not_graded(fx, capsys, tmp_path):
    """A run counts only if it was asked with the question's current text, and a newer run under
    other wording or with no text does not hide an older one that was."""
    c2 = fx.commits["C2"]
    current = record(fx, "q01", "graph-first", "2026-12-10T10:00:00Z", "no idea")
    record(fx, "q01", "graph-first", "2026-12-11T10:00:00Z", c2, question="old wording")
    record(fx, "q05", "graph-first", "2026-12-10T10:00:00Z", "3", question="old wording")
    # The newest run of all has no question text: it is not graded either.
    no_text = fx.log / "asks" / f"{record(fx, 'q01', 'graph-first', '2026-12-12T10:00:00Z', c2)}.jsonl"
    lines = no_text.read_text().splitlines()
    head = json.loads(lines[0])
    del head["question"]
    no_text.write_text("\n".join([json.dumps(head), *lines[1:]]) + "\n")
    ingest(fx, capsys)
    rep = eval_json(capsys, fx, questions_file(tmp_path, "q01", "q05"))
    gf = run_of(rep, "q01", "graph-first")
    assert (gf["run_id"], gf["correct"]) == (current, False)
    assert run_of(rep, "q05", "graph-first")["recorded"] is False
    assert {k: rep["by_toolset"]["graph-first"][k] for k in ("recorded", "missing", "correct")} == \
        {"recorded": 1, "missing": 1, "correct": 0}


def test_not_recorded_counts_in_no_total(fx, capsys, tmp_path):
    record(fx, "q05", "graph-first", "2026-12-10T10:00:00Z", "3")
    record(fx, "q01", "graph-first", "2026-12-10T10:00:00Z", "no idea")
    ingest(fx, capsys)
    rep = eval_json(capsys, fx, questions_file(tmp_path, "q01", "q05"))
    assert run_of(rep, "q05", "log-only") == {"question_id": "q05", "kind": "count", "toolset": "log-only",
                                               "recorded": False}
    assert {k: rep["by_toolset"]["graph-first"][k] for k in ("recorded", "missing", "correct")} == \
        {"recorded": 2, "missing": 0, "correct": 1}
    assert {k: rep["by_toolset"]["log-only"][k] for k in ("recorded", "missing", "correct", "mean_steps")} == \
        {"recorded": 0, "missing": 2, "correct": 0, "mean_steps": None}
    assert rep["by_kind"] == {"one hop": {"graph-first": {"recorded": 1, "missing": 0, "correct": 0},
                                          "log-only": {"recorded": 0, "missing": 1, "correct": 0}},
                              "count": {"graph-first": {"recorded": 1, "missing": 0, "correct": 1},
                                        "log-only": {"recorded": 0, "missing": 1, "correct": 0}}}


# ---- replay ---------------------------------------------------------------------------------

def scripted_run(proj, question_id, toolset, *queries):
    """One run that makes the (tool, query) calls in one turn, then submits."""
    calls = [(f"tu_{secrets.token_hex(4)}", name, {"query": q}) for name, q in queries]
    return ask.run(proj, TEXT[question_id], Script(tools(*calls), submit(f"tu_{secrets.token_hex(4)}")), toolset=toolset,
                   question_id=question_id)


def test_replay_finds_the_same_result(fx, proj, capsys, tmp_path):
    scripted_run(proj, "q01", "graph-first", ("sql", "SELECT hash FROM commit_files WHERE file = 'store.py'"),
                 ("cypher", "MATCH (c:Commit) RETURN count(c) AS n"), ("sql", "SELECT no_such FROM commits"))
    # Refused on log-only, and refused the same way again.
    scripted_run(proj, "q01", "log-only", ("cypher", "MATCH (c:Commit) RETURN c.hash AS h"),
                 ("sql", "SELECT 1; SELECT 2"))
    ingest(fx, capsys)
    rep = eval_json(capsys, fx, questions_file(tmp_path, "q01"))
    # Three of the five failed when recorded and fail the same way: counted, but never as rows.
    assert rep["replay"] == {"queries": 5, "same": 5, "same_error": 3}
    assert [(r["replayed"], r["replay_same"], r["replay_same_error"]) for r in rep["runs"]] == [(3, 3, 1), (2, 2, 2)]
    assert evaluate.render(rep).splitlines()[-1] == \
        "replayed 5 recorded queries against the store: 2 gave the same rows, 3 failed with the same error"


def test_replay_of_the_step_before_the_last(fx, proj, capsys, tmp_path):
    """The note the model got with its last tool result is not part of the query's result."""
    script = Script(tools(("tu_1", "sql", {"query": "SELECT count(*) AS n FROM commits"})), submit())
    ask.run(proj, TEXT["q01"], script, toolset="log-only", question_id="q01", max_steps=2)
    assert script.requests[1]["messages"][-1]["content"][0]["content"].endswith(ask.LAST_STEP)
    ingest(fx, capsys)
    assert eval_json(capsys, fx, questions_file(tmp_path, "q01"))["replay"] == {"queries": 1, "same": 1, "same_error": 0}


def test_replay_sees_a_changed_record(fx, proj, capsys, tmp_path):
    result = scripted_run(proj, "q01", "graph-first", ("sql", "SELECT count(*) AS n FROM commits"),
                          ("cypher", "MATCH (c:Commit) RETURN count(c) AS n"))
    path = Path(result["record"])
    path.write_text(path.read_text().replace('"output": "{\\"n\\": 5}"', '"output": "{\\"n\\": 6}"', 1))
    ingest(fx, capsys)
    assert eval_json(capsys, fx, questions_file(tmp_path, "q01"))["replay"] == {"queries": 2, "same": 1, "same_error": 0}


def test_replay_sees_a_changed_store(fx, proj, capsys, tmp_path):
    scripted_run(proj, "q01", "log-only", ("sql", "SELECT count(*) AS n FROM errors"),
                 ("sql", "SELECT count(*) AS n FROM commits"))
    ingest(fx, capsys)
    path = questions_file(tmp_path, "q01")
    assert eval_json(capsys, fx, path)["replay"] == {"queries": 2, "same": 2, "same_error": 0}
    fixture.add_errors(fx)
    ingest(fx, capsys)
    assert eval_json(capsys, fx, path)["replay"] == {"queries": 2, "same": 1, "same_error": 0}


def test_replay_ignores_row_order(fx, proj, capsys, tmp_path):
    """Without ORDER BY the same query may list its rows in another order on another day."""
    query = "SELECT short FROM commits"
    with ask.Tools(proj, "log-only") as tools:
        lines = tools.call("sql", {"query": query})[0].splitlines()
    assert len(lines) > 2
    record(fx, "q01", "log-only", "2026-12-10T10:00:00Z", "x", calls=[("sql", query, "\n".join(reversed(lines)))])
    record(fx, "q05", "log-only", "2026-12-10T10:00:00Z", "x",
           calls=[("sql", query, "\n".join([*lines[:-1], '{"short": "0000000"}']))])
    ingest(fx, capsys)
    rep = eval_json(capsys, fx, questions_file(tmp_path, "q01", "q05"))
    assert (run_of(rep, "q01", "log-only")["replay_same"], run_of(rep, "q05", "log-only")["replay_same"]) == (1, 0)


# ---- the printed table ----------------------------------------------------------------------

EXPECTED_TEXT = """\
q01 (one hop)  graph-first: correct, 2 steps, 2 tool calls, 2000 in / 200 out tokens, $0.0120, 2.0 s  |  log-only: wrong, 1 step, 1 tool call, 1000 in / 100 out tokens, $0.0060, 1.5 s
q05 (count)    graph-first: correct, 2 steps, 2 tool calls, 2000 in / 200 out tokens, $0.0120, 3.0 s  |  log-only: not recorded

graph-first: 2 of 2 correct (0 not recorded); mean 2.0 steps, 2.0 tool calls, 2.5 s; tokens 4000 in, 400 out; $0.0240; queries: 1 cypher, 1 sql
log-only: 0 of 1 correct (1 not recorded); mean 1.0 steps, 1.0 tool calls, 1.5 s; tokens 1000 in, 100 out; $0.0060; queries: 0 cypher, 0 sql

one hop: graph-first 1 of 1, log-only 0 of 1
count: graph-first 1 of 1, log-only 0 of 0

replayed 2 recorded queries against the store: 2 gave the same rows"""


def test_printed_table_and_json_agree(fx, capsys, tmp_path):
    c2, c4 = fx.commits["C2"], fx.commits["C4"]
    # At the claude-opus-5-5 list price (USD per million: input 4, output 20) a step of
    # 1,000 tokens in and 100 out costs 0.004 + 0.002 = $0.006.
    record(fx, "q01", "graph-first", "2026-12-10T10:00:00Z", f"{c2} added it", [c2, c4],
           calls=[("sql", "SELECT hash FROM commit_files WHERE file = 'store.py' AND status = 'A'",
                   json.dumps({"hash": c2}))])
    record(fx, "q01", "log-only", "2026-12-10T10:00:00Z", f"{c2} or {c4}", duration_ms=1500)
    record(fx, "q05", "graph-first", "2026-12-10T10:00:00Z", "3 commits", duration_ms=3000,
           calls=[("cypher", "MATCH (:Session)-[m:MADE]->(:Commit) RETURN count(m) AS n", '{"n": 3}')])
    ingest(fx, capsys)
    path = questions_file(tmp_path, "q01", "q05")
    status, text, _ = run_cli(capsys, *fx.args(), "eval", str(path))
    assert status == 0
    assert text == EXPECTED_TEXT + "\n"
    rep = eval_json(capsys, fx, path)
    for r in rep["runs"]:
        line = next(line for line in text.splitlines() if line.startswith(r["question_id"] + " "))
        if r["recorded"]:
            assert (f"{r['toolset']}: {'correct' if r['correct'] else 'wrong'}, "
                    f"{evaluate._count(r['steps'], 'step')}, {evaluate._count(r['tool_calls'], 'tool call')}, "
                    f"{r['tokens_in']} in / {r['tokens_out']} out tokens, "
                    f"${r['usd']:.4f}, {r['seconds']:.1f} s") in line
        else:
            assert f"{r['toolset']}: not recorded" in line
    for t, s in rep["by_toolset"].items():
        assert (f"{t}: {s['correct']} of {s['recorded']} correct ({s['missing']} not recorded); mean "
                f"{s['mean_steps']:.1f} steps, {s['mean_tool_calls']:.1f} tool calls, {s['mean_seconds']:.1f} s; "
                f"tokens {s['tokens_in']} in, {s['tokens_out']} out; ${s['usd']:.4f}; "
                f"queries: {s['cypher_queries']} cypher, {s['sql_queries']} sql") in text
    for k, ts in rep["by_kind"].items():
        assert f"{k}: " + ", ".join(f"{t} {s['correct']} of {s['recorded']}" for t, s in ts.items()) in text
    assert rep["replay"] == {"queries": 2, "same": 2, "same_error": 0}
    assert set(rep) == {"runs", "by_toolset", "by_kind", "replay"}


def test_an_answer_naming_every_id_is_wrong(fx, proj, capsys):
    """Listing everything the store holds is no way to be right: every question has values a
    right answer must not name."""
    con = evaluate._open(proj)
    try:
        every = [str(v) for (v,) in con.execute(
            "SELECT hash FROM commits UNION ALL SELECT session_id FROM sessions UNION ALL SELECT run_id FROM "
            "agent_runs UNION ALL SELECT error_id FROM errors").fetchall()] + [str(n) for n in range(20)]
    finally:
        con.close()
    for q in QUESTIONS:
        record(fx, q["id"], "graph-first", "2026-12-10T10:00:00Z", " ".join(every), every)
    ingest(fx, capsys)
    rep = eval_json(capsys, fx, QUESTIONS_FILE)
    assert [r["correct"] for r in rep["runs"] if r["toolset"] == "graph-first"] == [False] * len(QUESTIONS)


def test_the_truth_with_one_more_candidate_is_wrong(fx, proj, capsys):
    """Hedging is no way to be right either: the truth beside any other value of its kind fails,
    and so does the truth named only in the evidence."""
    expected = evaluate.answers(proj, QUESTIONS)
    for q in QUESTIONS:
        truth, wrong = expected[q["id"]]
        assert evaluate.grade(" and ".join(truth), truth, wrong)
        for other in wrong:
            assert not evaluate.grade(" and ".join(truth) + f", or {other}", truth, wrong), (q["id"], other)
    for q in QUESTIONS:
        truth, wrong = expected[q["id"]]
        record(fx, q["id"], "graph-first", "2026-12-10T10:00:00Z", " and ".join(truth), wrong[:3])
        record(fx, q["id"], "log-only", "2026-12-10T10:00:00Z", "see the evidence", truth)
    ingest(fx, capsys)
    rep = eval_json(capsys, fx, QUESTIONS_FILE)
    assert rep["by_toolset"]["graph-first"]["correct"] == len(QUESTIONS)  # wrong values as evidence do not count
    assert rep["by_toolset"]["log-only"]["correct"] == 0


def test_a_run_that_did_not_answer_shows_its_status(fx, proj, capsys, tmp_path):
    errors = [anthropic.InternalServerError("down", body=None, response=httpx2.Response(
        500, request=httpx2.Request("POST", "https://api.invalid/v1/messages"))) for _ in range(3)]
    ask.run(proj, TEXT["q05"], Script(*errors), toolset="log-only", question_id="q05", sleep=lambda s: None)
    record(fx, "q05", "graph-first", "2026-12-10T10:00:00Z", "3")
    ingest(fx, capsys)
    status, out, _ = run_cli(capsys, *fx.args(), "eval", str(questions_file(tmp_path, "q05")))
    assert status == 0
    line = next(line for line in out.splitlines() if line.startswith("q05 "))
    assert "graph-first: correct, 1 step, " in line and "log-only: wrong (api_error), 1 step, 0 tool calls" in line


# ---- the question file ----------------------------------------------------------------------

def test_a_truth_with_no_rows_is_refused(fx, capsys, tmp_path, monkeypatch):
    path = questions_file(tmp_path, "q01", extra=[{"id": "qx", "kind": "count", "question": "q",
                                                    "truth_sql": "SELECT hash FROM commits WHERE false",
                                                    "wrong_sql": "SELECT hash FROM commits"}])
    status, out, err = run_cli(capsys, *fx.args(), "eval", str(path))
    assert (status, out) == (2, "")
    assert err == "echtpy: question qx: truth_sql returned no rows\n"
    client = Script()
    monkeypatch.setattr(ask, "client", lambda: client)
    status, out, err = run_cli(capsys, *fx.args(), "eval", str(path), "--live")
    assert (status, out, client.requests) == (2, "", [])
    assert not (fx.log / "asks").exists()


@pytest.mark.parametrize("questions, message", [
    ("not json", "is not JSON"),
    ([], "non-empty JSON list"),
    ([{"id": "q", "kind": "k", "question": "q"}], "needs id, kind, question, truth_sql"),
    ([{"id": "q", "kind": "k", "question": "q", "truth_sql": "DELETE FROM commits", "wrong_sql": "SELECT 1"}],
     "question q: truth_sql must be exactly one SELECT"),
    # Without a wrong set an answer that names every id in the store would pass.
    ([{"id": "q", "kind": "k", "question": "q", "truth_sql": "SELECT 1"}], "needs id, kind, question, truth_sql, wrong_sql"),
    ([{"id": "q", "kind": "k", "question": "q", "truth_sql": "SELECT 1", "wrong_sql": "SELECT 2 WHERE false"}],
     "question q: wrong_sql returned no rows"),
    ([{"id": "q", "kind": "k", "question": "q", "truth_sql": "SELEC 1", "wrong_sql": "SELECT 2"}],
     "question q: truth_sql failed: Parser Error"),
    ([{"id": "q", "kind": "k", "question": "q", "truth_sql": "SELECT 1", "wrong_sql": "SELECT 2 FROM"}],
     "question q: wrong_sql failed: Parser Error"),
    (b"[\xff]", "is not JSON"),
])
def test_a_bad_question_file_is_refused(fx, capsys, tmp_path, questions, message):
    path = tmp_path / "bad.json"
    if isinstance(questions, bytes):
        path.write_bytes(questions)
    else:
        path.write_text(questions if isinstance(questions, str) else json.dumps(questions))
    status, out, err = run_cli(capsys, *fx.args(), "eval", str(path))
    assert (status, out) == (2, "") and message in err and len(err.splitlines()) == 1


def test_a_directory_is_not_a_question_file(fx, capsys, tmp_path):
    status, out, err = run_cli(capsys, *fx.args(), "eval", str(tmp_path))
    assert (status, out) == (2, "") and err.startswith(f"echtpy: cannot read {tmp_path}") and len(err.splitlines()) == 1


@pytest.mark.parametrize("field", ["truth_sql", "wrong_sql"])
def test_question_queries_are_fenced(fx, capsys, tmp_path, monkeypatch, field):
    """A question file's queries can read the store's tables and nothing else."""
    secret = tmp_path / "secret.txt"
    secret.write_text("a,b\n1,2\n")
    # DuckDB's own temp directory is .tmp under the working directory.
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".tmp").mkdir()
    (tmp_path / ".tmp" / "planted.txt").write_text("planted")
    for query in [f"SELECT content FROM read_text('{secret}')", f"SELECT a FROM read_csv('{secret}')",
                  f"SELECT file FROM glob('{tmp_path}/*')", "SELECT content FROM read_text('.tmp/planted.txt')",
                  "SELECT content FROM read_text('http://127.0.0.1:9/x')"]:
        q = {"id": "qx", "kind": "k", "question": "q", "truth_sql": "SELECT 1", "wrong_sql": "SELECT 2"} | {field: query}
        path = tmp_path / "questions.json"
        path.write_text(json.dumps([q]))
        status, out, err = run_cli(capsys, *fx.args(), "eval", str(path))
        assert (status, out) == (2, ""), query
        assert err.startswith(f"echtpy: question qx: {field} failed: ") and "Cannot access file" in err, err


# ---- --live ---------------------------------------------------------------------------------

class Oracle:
    """A scripted client that answers every question right: it runs the question's truth
    query, then submits the rows it got back."""

    def __init__(self, questions):
        self.by_text = {q["question"]: q for q in questions}
        self.messages = self
        self.ids = itertools.count(1)
        self.requests = 0

    def create(self, **request):
        self.requests += 1
        messages = request["messages"]
        q = self.by_text[messages[0]["content"]]
        usage = Usage(input_tokens=1000, output_tokens=100)
        if len(messages) == 1:
            return Response(tools((f"toolu_{next(self.ids)}", "sql", {"query": q["truth_sql"]})).content,
                            usage=usage)
        rows = messages[-1]["content"][0]["content"]
        return Response(submit(f"toolu_{next(self.ids)}", answer=rows, evidence=[]).content, usage=usage)


def test_live_runs_every_question_on_both_toolsets(fx, capsys, monkeypatch):
    oracle = Oracle(QUESTIONS)
    monkeypatch.setattr(ask, "client", lambda: oracle)
    status, out, err = run_cli(capsys, *fx.args(), "eval", str(QUESTIONS_FILE), "--live", "--json")
    assert status == 0
    n = len(QUESTIONS) * len(TOOLSETS)
    progress = err.splitlines()
    assert len(progress) == n and oracle.requests == 2 * n
    assert progress[0].startswith(f"echtpy: run 1 of {n}: q01 graph-first: answered, 2 steps, ")
    assert progress[-1].endswith(f"; ${n * 0.012:.4f} spent")
    assert len(list((fx.log / "asks").glob("*.jsonl"))) == n
    rep = json.loads(out)
    assert [(r["question_id"], r["toolset"]) for r in rep["runs"]] == [(q["id"], t) for q in QUESTIONS
                                                                         for t in TOOLSETS]
    assert all(r["recorded"] and r["correct"] and r["steps"] == 2 for r in rep["runs"])
    assert rep["replay"] == {"queries": n, "same": n, "same_error": 0}
    for t in TOOLSETS:
        s = rep["by_toolset"][t]
        assert (s["correct"], s["recorded"], s["tokens_in"], s["usd"]) == (len(QUESTIONS), len(QUESTIONS),
                                                                           2000 * len(QUESTIONS),
                                                                           pytest.approx(0.012 * len(QUESTIONS)))
    # The recorded runs replay with no client.
    monkeypatch.setattr(ask, "client", lambda: pytest.fail("replay needs no client"))
    status, again, _ = run_cli(capsys, *fx.args(), "eval", str(QUESTIONS_FILE), "--json")
    assert status == 0 and json.loads(again) == rep


def test_max_usd_stops_a_live_run(fx, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(ask, "client", lambda: Oracle(QUESTIONS))
    path = questions_file(tmp_path, "q01", "q05")
    # Each run costs $0.012: two runs pass $0.02, so the third does not start.
    status, out, err = run_cli(capsys, *fx.args(), "eval", str(path), "--live", "--max-usd", "0.02")
    assert status == 1
    assert err.splitlines()[-1] == "echtpy: stopped before run 3 of 4: $0.0240 spent, over --max-usd 0.02"
    assert len(err.splitlines()) == 3
    assert len(list((fx.log / "asks").glob("*.jsonl"))) == 2
    assert "q05 (count)    graph-first: not recorded  |  log-only: not recorded" in out


def test_live_needs_a_key(fx, capsys):
    status, out, err = run_cli(capsys, *fx.args(), "eval", str(QUESTIONS_FILE), "--live")
    assert (status, out) == (2, "") and "ANTHROPIC_API_KEY" in err
    assert not (fx.log / "asks").exists()


# ---- the demo -------------------------------------------------------------------------------

def test_demo_eval_and_ask(clone, capsys, monkeypatch):  # noqa: F811
    fx, root = clone
    assert "no question file" in run_cli(capsys, "demo", "eval")[2]
    (root / "demo" / "questions.json").write_text(QUESTIONS_FILE.read_text())
    status, out, _ = run_cli(capsys, "demo", "eval")
    assert status == 0 and out.splitlines()[-1].startswith("replayed 0 recorded queries")
    assert sum("not recorded  |  log-only: not recorded" in line for line in out.splitlines()) == len(QUESTIONS)

    monkeypatch.setattr(ask, "client", lambda: Script(submit(answer="C2", evidence=[fx.commits["C2"]])))
    status, out, _ = run_cli(capsys, "demo", "ask", "which commit added store.py?", "--json")
    assert status == 0
    result = json.loads(out)
    assert result["status"] == "answered" and result["evidence"] == [fx.commits["C2"]]
    assert Path(result["record"]).parent == (root / "demo" / ".echtpy-log" / "asks").resolve()

    monkeypatch.setattr(ask, "client", lambda: Oracle(QUESTIONS))
    status, out, _ = run_cli(capsys, "demo", "eval", "--live", "--json")
    assert status == 0
    assert all(r["recorded"] and r["correct"] for r in json.loads(out)["runs"])
