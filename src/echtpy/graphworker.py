"""The process ask.Graph runs cypher in: python -m echtpy.graphworker <links.rl> <timeout s> <memory bytes>.

Relate checks its statement timeout too seldom to stop a runaway path expansion, and no engine
setting bounds the memory one takes, so the query runs here: the parent kills this process
when it answers late, and it ends itself past the memory bound. Requests and replies are
pickles over stdin and a private copy of stdout, which nothing else in the process writes to.
"""
import json
import os
import pickle
import resource
import sys
import threading
import time

import relate

from echtpy import ask


def _rss_bytes() -> int:
    """The memory this process holds now (Linux), or the most it has held (macOS)."""
    try:
        # Not getrusage on Linux: there a new process's peak starts at the peak of the process
        # that started it, so a parent that once held a lot would end every query at once.
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # macOS: bytes, and its own


def main(links: str, timeout: float, memory: int) -> None:
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)

    # Relate releases the GIL while it works, so this runs during a query.
    def watch():
        while _rss_bytes() < memory:
            time.sleep(0.05)
        os._exit(ask.MEMORY_EXIT)

    threading.Thread(target=watch, daemon=True).start()
    g = relate.connect(links, read_only=True)
    g.statement_timeout = timeout
    while True:
        try:
            query, limit = pickle.load(sys.stdin.buffer)
        except EOFError:
            return
        try:
            cur = g.execute(query)
            rows = cur.fetchall() if limit is None else cur.fetchmany(limit)
            # Plain JSON values, so the rows cross the pipe whatever Relate returned.
            reply = ("ok", [json.loads(json.dumps(dict(r), default=ask._value, ensure_ascii=False)) for r in rows])
        except Exception as e:
            reply = ("error", e)
        try:
            data = pickle.dumps(reply)
        except Exception:
            data = pickle.dumps(("error", RuntimeError(f"{type(reply[1]).__name__}: {reply[1]}")))
        out.write(data)
        out.flush()


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]), int(sys.argv[3]))
