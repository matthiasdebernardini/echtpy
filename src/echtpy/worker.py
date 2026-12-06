"""The process ask.Worker runs one query tool in: python -I -m echtpy.worker.

Neither engine stops itself in time and within memory: Relate checks its statement timeout too
seldom to stop a runaway path expansion, and DuckDB turns a result into Python values in one
call that holds the GIL, so nothing in the process can interrupt it. So the query runs here, and
the parent kills this process when it answers late or holds too much memory. The setup comes
first on stdin: ("sql", project, timeout) or ("cypher", links, timeout). Requests and replies
are pickles over stdin and a private copy of stdout, which nothing else in the process writes to.
"""
import json
import os
import pickle
import struct
import sys

import duckdb
import relate

from echtpy import ask


def _sql(project, timeout: float):
    con = ask.connect(project, ask.VISIBLE_TABLES)

    def run(query: str, limit: int | None) -> list[dict]:
        cols, rows = ask.select(con, query, limit, timeout)
        # A dict keeps only the last of two equal names, so the query is turned away instead of
        # losing a column without a word (Relate refuses the same case for Cypher itself).
        dup = next((c for i, c in enumerate(cols) if c in cols[:i]), None)
        if dup is not None:
            raise ask.Refused(f"two result columns are both named {dup!r}; give each its own name with AS")
        return [dict(zip(cols, r)) for r in rows]

    # Either can leave the database invalidated, failing every later call: this process ends.
    return run, (duckdb.FatalException, duckdb.InternalException)


def _cypher(links: str, timeout: float):
    g = relate.connect(links, read_only=True)
    g.statement_timeout = timeout

    def run(query: str, limit: int | None) -> list[dict]:
        cur = g.execute(query)
        rows = cur.fetchall() if limit is None else cur.fetchmany(limit)
        # Plain JSON values, so the rows cross the pipe whatever Relate returned.
        return [json.loads(json.dumps(dict(r), default=ask._value, ensure_ascii=False)) for r in rows]

    return run, ()


def main() -> None:
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    kind, target, timeout = pickle.load(sys.stdin.buffer)
    run, fatal = (_sql if kind == "sql" else _cypher)(target, timeout)
    while True:
        try:
            query, limit = pickle.load(sys.stdin.buffer)
        except EOFError:
            return
        try:
            reply = ("ok", run(query, limit))
        except Exception as e:
            reply = ("fatal" if isinstance(e, fatal) else "error", e)
        try:
            data = pickle.dumps(reply)
            if reply[0] != "ok":
                pickle.loads(data)  # an exception that pickles may still not unpickle
        except Exception:
            if reply[0] == "ok":
                # The same text in the parent: _result turns these values into JSON the same way.
                data = pickle.dumps(("ok", json.loads(json.dumps(reply[1], default=ask._value, ensure_ascii=False))))
            else:
                data = pickle.dumps((reply[0], RuntimeError(f"{type(reply[1]).__name__}: {reply[1]}")))
        out.write(struct.pack("!Q", len(data)))
        out.write(data)
        out.flush()
        if reply[0] == "fatal":
            return


if __name__ == "__main__":
    main()
