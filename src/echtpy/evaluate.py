"""echtpy eval: the two toolsets of echtpy ask compared on questions with known answers.

A run is graded by plain code every time results are shown, against the store as it is
then; no grade is stored and no model judges. Without --live the latest recorded run of each
question, as worded now, and toolset is graded and its queries run again, so the comparison
needs no key.
"""
import json
import re
import sys
from pathlib import Path

import duckdb

from echtpy import ask, asks, schema, transcripts
from echtpy.project import Project

FIELDS = ("id", "kind", "question", "truth_sql", "wrong_sql")


def load_questions(path: Path) -> list[dict]:
    """The question file, checked for the fields every question needs."""
    try:
        questions = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"echtpy: no question file {path}") from None
    except OSError as e:
        raise SystemExit(f"echtpy: cannot read {path}: {e.strerror}") from None
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SystemExit(f"echtpy: {path} is not JSON: {e}") from None
    if not isinstance(questions, list) or not questions:
        raise SystemExit(f"echtpy: {path} must hold a non-empty JSON list of questions")
    seen = set()
    for n, q in enumerate(questions, 1):
        if not isinstance(q, dict) or not all(isinstance(q.get(f), str) and q[f] for f in FIELDS):
            raise SystemExit(f"echtpy: question {n} in {path} needs {', '.join(FIELDS)} as strings")
        if q["id"] in seen:
            raise SystemExit(f"echtpy: question id {q['id']} appears twice in {path}")
        seen.add(q["id"])
    return questions


def _open(project: Project) -> duckdb.DuckDBPyConnection:
    # Fenced as the sql tool is, since a question file is as untrusted as a model's query; the
    # ask tables stay visible, as the report reads them.
    return ask.connect(project, schema.TABLE_NAMES)


def _values(con: duckdb.DuckDBPyConnection, qid: str, field: str, sql: str) -> list[str]:
    try:
        rows = ask.select(con, sql)[1]
    except ask.Refused:
        raise SystemExit(f"echtpy: question {qid}: {field} must be exactly one SELECT") from None
    except (duckdb.Error, TimeoutError) as e:
        # One line: a parser error goes on to quote the query under a caret.
        raise SystemExit(f"echtpy: question {qid}: {field} failed: {str(e).splitlines()[0]}") from None
    values = [str(r[0]) for r in rows if r[0] is not None]
    if not values:
        # An empty wrong set would let an answer that names every id in the store pass.
        raise SystemExit(f"echtpy: question {qid}: {field} returned no rows")
    return values


def answers(project: Project, questions: list[dict]) -> dict[str, tuple[list[str], list[str]]]:
    """Question id -> (values a right answer must contain, values it must not)."""
    con = _open(project)
    try:
        out = {}
        for q in questions:
            out[q["id"]] = (_values(con, q["id"], "truth_sql", q["truth_sql"]),
                            _values(con, q["id"], "wrong_sql", q["wrong_sql"]))
        return out
    finally:
        con.close()


def appears(value: str, text: str) -> bool:
    """value stands in text as a whole token, ignoring case: "1" is not in "12", nor a short
    hash in the full one."""
    return re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text, re.IGNORECASE) is not None


def stands_alone(value: str, text: str) -> bool:
    """value stands in text with nothing glued to it: not "4" in "-4", "−4", "1.4", "4.5",
    "4,000", "2,123", "1\u202f234", "4—6" or "4%", nor a path inside a longer path. A full stop
    or comma that ends a clause still parts it."""
    return re.search(
        rf"(?<![\w./\-\u2212\u2013\u2014])(?<!\d,)(?<!\d\u202f){re.escape(value)}"
        rf"(?![\w/%\-\u2212\u2013\u2014]|\.\w|,\d|\u202f\d)",
        text, re.IGNORECASE) is not None


def grade(answer: str | None, truth: list[str], wrong: list[str]) -> bool:
    """Whether the answer itself names every truth value and no wrong one. The evidence list is
    not graded: it rightly holds the ids on the way to the answer, which are often wrong values,
    and an answer that only points at its evidence has not answered. A truth value must stand
    alone, and a wrong value counts wherever it appears as a token, so a hedge glued to the
    answer ("4-5", "a/b.py") still fails."""
    text = answer or ""
    return all(stands_alone(v, text) for v in truth) and not any(appears(v, text) for v in wrong)


def _rows(text: str) -> list[str]:
    # Compared in any order: a query with no ORDER BY may give its rows in another order each
    # time it runs, and that is the same result.
    return sorted(text.splitlines())


def _replay(tools: ask.Tools, calls: list[tuple]) -> tuple[int, int]:
    """How many of the recorded calls give the recorded result again, and how many of those are
    a query that failed when recorded and fails with the same error now."""
    same = same_error = 0
    for name, tool_input, output in calls:
        failed = False
        try:
            text = tools.call(name, json.loads(tool_input))[0]
        except Exception as e:
            text, failed = f"{type(e).__name__}: {e}", True  # as ask.run sends a failed call to the model
        if _rows(text) == _rows(output.removesuffix("\n\n" + ask.LAST_STEP)):
            same += 1
            same_error += failed
    return same, same_error


def _mean(xs: list) -> float | None:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _sum(xs: list) -> float | None:
    xs = [x for x in xs if x is not None]
    return sum(xs) if xs else None


def report(project: Project, questions: list[dict]) -> dict:
    """The latest recorded run per question, as worded now, and toolset, graded and replayed,
    with totals."""
    expected = answers(project, questions)
    con = _open(project)
    try:
        # The wording is part of the key, so a newer run asked in other words (or with no text)
        # neither counts nor hides an older run of the question as it reads now.
        cur = con.execute(
            "SELECT * FROM ask_runs WHERE question_id IS NOT NULL QUALIFY row_number() OVER "
            "(PARTITION BY question_id, toolset, prompt ORDER BY started_at DESC, run_id DESC) = 1")
        cols = [d[0] for d in cur.description]
        latest = {(r["question_id"], r["toolset"], r["prompt"]): r
                  for r in (dict(zip(cols, row)) for row in cur.fetchall())}
        runs = []
        for q in questions:
            truth, wrong = expected[q["id"]]
            for toolset in ask.TOOLSETS:
                r = latest.get((q["id"], toolset, q["question"]))
                row = {"question_id": q["id"], "kind": q["kind"], "toolset": toolset, "recorded": r is not None}
                if r is not None:
                    calls = con.execute(
                        "SELECT tool_name, tool_input, output FROM ask_tool_calls WHERE run_id = ? AND "
                        "tool_name IN ('sql', 'cypher') ORDER BY iteration, started_at, id", [r["run_id"]]).fetchall()
                    with ask.Tools(project, toolset) as tools:
                        same, same_error = _replay(tools, calls)
                    row |= {"run_id": r["run_id"], "status": r["status"],
                            "correct": grade(r["final_response"], truth, wrong),
                            "steps": r["total_iterations"], "tool_calls": r["tool_call_count"],
                            "tokens_in": sum(r[k] or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                                  "cache_read_input_tokens")),
                            "tokens_out": r["output_tokens"] or 0, "usd": r["estimated_cost_usd"],
                            "seconds": r["duration_ms"] / 1000 if r["duration_ms"] is not None else None,
                            "cypher_queries": sum(c[0] == "cypher" for c in calls),
                            "sql_queries": sum(c[0] == "sql" for c in calls),
                            "replayed": len(calls), "replay_same": same, "replay_same_error": same_error}
                runs.append(row)
    finally:
        con.close()

    def summary(rs: list[dict]) -> dict:
        got = [r for r in rs if r["recorded"]]
        return {"recorded": len(got), "missing": len(rs) - len(got), "correct": sum(r["correct"] for r in got),
                "mean_steps": _mean([r["steps"] for r in got]),
                "mean_tool_calls": _mean([r["tool_calls"] for r in got]),
                "cypher_queries": sum(r["cypher_queries"] for r in got),
                "sql_queries": sum(r["sql_queries"] for r in got),
                "tokens_in": sum(r["tokens_in"] for r in got), "tokens_out": sum(r["tokens_out"] for r in got),
                "usd": _sum([r["usd"] for r in got]), "mean_seconds": _mean([r["seconds"] for r in got])}

    kinds = list(dict.fromkeys(q["kind"] for q in questions))
    return {"runs": runs,
            "by_toolset": {t: summary([r for r in runs if r["toolset"] == t]) for t in ask.TOOLSETS},
            "by_kind": {k: {t: {f: v for f, v in summary([r for r in runs if r["kind"] == k and r["toolset"] == t])
                                .items() if f in ("recorded", "missing", "correct")} for t in ask.TOOLSETS}
                        for k in kinds},
            "replay": {"queries": sum(r.get("replayed", 0) for r in runs),
                       "same": sum(r.get("replay_same", 0) for r in runs),
                       "same_error": sum(r.get("replay_same_error", 0) for r in runs)}}


def _num(x, fmt: str) -> str:
    return "-" if x is None else format(x, fmt)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def render(rep: dict) -> str:
    lines = []
    by_question: dict[str, list[dict]] = {}
    for r in rep["runs"]:
        by_question.setdefault(r["question_id"], []).append(r)
    width = max(len(f"{rs[0]['question_id']} ({rs[0]['kind']})") for rs in by_question.values())
    for rs in by_question.values():
        cells = []
        for r in rs:
            if not r["recorded"]:
                cells.append(f"{r['toolset']}: not recorded")
                continue
            status = "" if r["status"] == "answered" else f" ({r['status']})"
            cells.append(f"{r['toolset']}: {'correct' if r['correct'] else 'wrong'}{status}, "
                         f"{_count(r['steps'], 'step')}, {_count(r['tool_calls'], 'tool call')}, "
                         f"{r['tokens_in']} in / {r['tokens_out']} out tokens, "
                         f"${_num(r['usd'], '.4f')}, {_num(r['seconds'], '.1f')} s")
        lines.append(f"{rs[0]['question_id'] + ' (' + rs[0]['kind'] + ')':<{width}}  " + "  |  ".join(cells))
    lines.append("")
    for t, s in rep["by_toolset"].items():
        lines.append(f"{t}: {s['correct']} of {s['recorded']} correct ({s['missing']} not recorded); mean "
                     f"{_num(s['mean_steps'], '.1f')} steps, {_num(s['mean_tool_calls'], '.1f')} tool calls, "
                     f"{_num(s['mean_seconds'], '.1f')} s; tokens {s['tokens_in']} in, {s['tokens_out']} out; "
                     f"${_num(s['usd'], '.4f')}; queries: {s['cypher_queries']} cypher, {s['sql_queries']} sql")
    lines.append("")
    for k, ts in rep["by_kind"].items():
        lines.append(f"{k}: " + ", ".join(f"{t} {s['correct']} of {s['recorded']}" for t, s in ts.items()))
    lines.append("")
    r = rep["replay"]
    # A query that failed when it was recorded gives no rows: it is counted apart, never as rows.
    lines.append(f"replayed {r['queries']} recorded queries against the store: "
                 f"{r['same'] - r['same_error']} gave the same rows"
                 + (f", {r['same_error']} failed with the same error" if r["same_error"] else ""))
    return "\n".join(lines)


def live(project: Project, questions: list[dict], client, model: str, max_usd: float) -> bool:
    """Run every question on every toolset, recording each run. Returns False when it stopped
    because the dollars spent passed max_usd."""
    if transcripts.estimate_cost(model, 0, 0, 0, 0, 0) is None:
        raise SystemExit(f"echtpy: no price for model {model}, so --max-usd cannot be kept")
    total, done, spent = len(questions) * len(ask.TOOLSETS), 0, 0.0
    for q in questions:
        for toolset in ask.TOOLSETS:
            if spent > max_usd:
                print(f"echtpy: stopped before run {done + 1} of {total}: ${spent:.4f} spent, "
                      f"over --max-usd {max_usd:g}", file=sys.stderr)
                return False
            result = ask.run(project, q["question"], client, toolset=toolset, model=model, question_id=q["id"])
            # Counted from the raw record, as ingest will price it.
            spent += asks.read(Path(result["record"]))[0]["ask_runs"][0]["estimated_cost_usd"] or 0.0
            done += 1
            print(f"echtpy: run {done} of {total}: {q['id']} {toolset}: {result['status']}, "
                  f"{result['steps']} steps, {result['seconds']:.1f} s; ${spent:.4f} spent", file=sys.stderr)
    return True
