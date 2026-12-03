"""echtpy ask's raw record, <log>/asks/<run_id>.jsonl, into ask_runs, ask_traces, ask_api_calls
and ask_tool_calls.

The record holds only what happened; costs are estimated here, from the price table, so a
new price list changes them at the next ingest.
"""
import json
import sys
from pathlib import Path

import duckdb

from echtpy import store, transcripts
from echtpy.errors import utc
from echtpy.project import Project

ASKS_DIR = "asks"
BAD_LINE = (ValueError, KeyError, TypeError, AttributeError)
TOKENS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


# A line with a value of the wrong type is malformed like any other: it is skipped, where the
# table's column would refuse it and stop the whole ingest.
def _int(v, bits: int = 64) -> int | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or not -2 ** (bits - 1) <= v < 2 ** (bits - 1):
        raise ValueError(f"not a whole number that fits: {v!r}")
    return v


def _str(v) -> str | None:
    if v is not None and not isinstance(v, str):
        raise ValueError(f"not a string: {v!r}")
    return v


def _bool(v) -> bool | None:
    if v is not None and not isinstance(v, bool):
        raise ValueError(f"not true or false: {v!r}")
    return v


def _strings(v) -> list[str] | None:
    if v is not None and (not isinstance(v, list) or not all(isinstance(x, str) for x in v)):
        raise ValueError(f"not a list of strings: {v!r}")
    return v


def _api_call(run_id: str, model: str | None, r: dict) -> dict:
    usage = r.get("usage")
    if usage is not None and not isinstance(usage, dict):
        raise ValueError("usage is not an object")
    t = {k: _int((usage or {}).get(k)) for k in TOKENS}
    # Automatic caching writes the 5-minute cache, so no token is priced as a 1-hour write.
    usd = None if usage is None else transcripts.estimate_cost(
        model, t["input_tokens"] or 0, t["cache_creation_input_tokens"] or 0, 0,
        t["cache_read_input_tokens"] or 0, t["output_tokens"] or 0)
    content = r.get("content") or []
    if not isinstance(content, list) or not all(isinstance(b, dict) for b in content):
        raise ValueError("content is not a list of blocks")
    for b in content:
        for k in ("type", "text", "thinking", "id", "name"):
            _str(b.get(k))
    iteration, attempt = _int(r["iteration"], 32), _int(r["attempt"], 32)
    if iteration is None or attempt is None:
        raise ValueError("an api_call needs its iteration and attempt")
    return dict(id=f"{run_id}-{iteration}-{attempt}", run_id=run_id, iteration=iteration,
                attempt=attempt, started_at=utc(_str(r["started_at"])), latency_ms=_int(r.get("latency_ms")),
                model=model, request_id=_str(r.get("request_id")), stop_reason=_str(r.get("stop_reason")), **t,
                estimated_cost_usd=usd, price_source=transcripts.PRICE_SOURCE if usd is not None else None,
                error=_str(r.get("error")), content=content)


def _tool_call(run_id: str, r: dict) -> dict:
    out = _str(r.get("output")) or ""
    tool_use_id, iteration = _str(r["tool_use_id"]), _int(r["iteration"], 32)
    if tool_use_id is None or iteration is None:
        raise ValueError("a tool_call needs its tool_use_id and iteration")
    # The model's id is unique within a run; the run id makes the row's key unique in the table.
    return dict(id=f"{run_id}-{tool_use_id}", run_id=run_id, iteration=iteration, tool_name=_str(r["name"]),
                tool_call_id=tool_use_id, tool_input=json.dumps(r.get("input"), ensure_ascii=False),
                output=out, output_rows=_int(r.get("rows"), 32), output_summary=out[:transcripts.SUMMARY_CHARS],
                started_at=utc(_str(r["started_at"])), duration_ms=_int(r.get("duration_ms")),
                success=_bool(r.get("success")), truncated=_bool(r.get("truncated")), result_chars=len(out),
                error_type=_str(r.get("error_type")), error=_str(r.get("error")))


def _joined(content: list[dict], kind: str) -> str | None:
    return "\n".join(b.get(kind) or "" for b in content if b.get("type") == kind) or None


def _trace(run_id: str, call: dict, tools: list[dict]) -> dict:
    content = call["content"]
    uses = [b for b in content if b.get("type") == "tool_use"]
    first = next((t for t in tools if uses and t["tool_call_id"] == uses[0].get("id")), None)
    return dict(id=f"{run_id}-{call['iteration']}", run_id=run_id, iteration=call["iteration"],
                timestamp=call["started_at"],
                action="error" if call["error"] else ("tool_use" if uses else "respond"),
                tool_input=json.dumps(uses[0].get("input"), ensure_ascii=False) if uses else None,
                query_result=first["output"] if first else None, claude_response=_joined(content, "text"),
                tool_calls=json.dumps([{"id": b.get("id"), "name": b.get("name")} for b in uses]),
                tool_name=uses[0].get("name") if uses else None, thinking=_joined(content, "thinking"))


def read(path: Path) -> tuple[dict[str, list[dict]] | None, int]:
    """The four tables' rows for one run file, or None when it has no readable run line, and
    how many lines were skipped as malformed."""
    run = end = None
    calls, tools, bad = [], [], 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for n, text in enumerate(f, 1):
            if not text.strip():
                continue
            try:
                r = json.loads(text)
                kind = r["type"]
                if kind == "run" and run is None:
                    for k in ("run_id", "question", "model", "toolset", "question_id"):
                        _str(r.get(k))
                    if not r["run_id"]:
                        raise ValueError("a run needs its run_id")
                    run = dict(r, started_at=utc(_str(r["started_at"])), line=n, run_id=r["run_id"])
                elif kind == "end":
                    end = dict(r, ended_at=utc(_str(r["ended_at"])), answer=_str(r.get("answer")),
                               evidence=_strings(r.get("evidence")), status=_str(r.get("status")) or "incomplete",
                               duration_ms=_int(r.get("duration_ms")))
                elif kind == "api_call" and run:
                    calls.append(_api_call(run["run_id"], run.get("model"), r))
                elif kind == "tool_call" and run:
                    tools.append(_tool_call(run["run_id"], r))
                else:
                    raise ValueError(f"unexpected line: {kind!r}")
            except BAD_LINE:
                bad += 1
    if run is None:
        return None, bad
    run_id = run["run_id"]
    # The last attempt of each step is the one the loop went on from.
    last = {c["iteration"]: c for c in sorted(calls, key=lambda c: (c["iteration"], c["attempt"]))}
    traces = [_trace(run_id, c, tools) for _, c in sorted(last.items())]

    def total(k):
        vals = [c[k] for c in calls if c[k] is not None]
        return sum(vals) if vals else None

    stops = [last[i]["stop_reason"] for i in sorted(last) if last[i]["stop_reason"]]
    end = end or {}
    runs = [dict(run_id=run_id, question_id=run.get("question_id"), prompt=run.get("question"),
                 final_response=end.get("answer"), evidence=end.get("evidence"), total_iterations=len(last),
                 status=end.get("status", "incomplete"), stop_reason=stops[-1] if stops else None,
                 model=run.get("model"), toolset=run.get("toolset"), started_at=run["started_at"],
                 ended_at=end.get("ended_at"), duration_ms=end.get("duration_ms"), api_calls=len(calls),
                 input_tokens=total("input_tokens"),
                 cache_creation_input_tokens=total("cache_creation_input_tokens"),
                 cache_read_input_tokens=total("cache_read_input_tokens"), output_tokens=total("output_tokens"),
                 estimated_cost_usd=total("estimated_cost_usd"), tool_call_count=len(tools),
                 source_file=f"{ASKS_DIR}/{path.name}", source_line=run["line"])]
    return dict(ask_runs=runs, ask_traces=traces, ask_api_calls=calls, ask_tool_calls=tools), bad


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill the ask tables from every run file under <log>/asks, if there are any."""
    folder = project.log / ASKS_DIR
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.jsonl")):
        got, bad = read(path)
        if got is None:
            print(f"echtpy: skipped {ASKS_DIR}/{path.name}: it has no run line", file=sys.stderr)
            continue
        for table, batch in got.items():
            store.upsert(con, table, batch)
        if bad:
            print(f"echtpy: skipped {bad} malformed line(s) in {ASKS_DIR}/{path.name}", file=sys.stderr)
