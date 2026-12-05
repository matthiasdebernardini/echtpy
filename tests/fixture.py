"""One invented project for end-to-end tests: a small shop app's git repo, the
Claude Code transcripts that built it, and its error log.

Every expected answer below is counted by hand from the records this file
writes, never computed with echtpy's own code. The transcripts are recorded at
RECORDED_ROOT, as if on another machine, so ingest must be given
--recorded-root and every path match goes through it.

Timeline (UTC). Each transcript record advances the clock one second.

  2026-12-06 13:00:00  C1 initial app (app.py, web/index.html, README.md)   no session
  2026-12-06 14:00     S1 at /home/dev/shop: prompt, Read app.py, Write store.py,
                       Read /etc/hosts, `git commit` printing C2's short hash,
                       /review (slash) with a subagent that reads store.py.
                       S1 carries bridge cse_01AbCdEf.
  2026-12-06 14:00:09  C2 add store.py                                       S1 hash_in_output
  2026-12-06 15:00     S2 at /home/dev/shop/web (its own folder): prompt, Read index.html
                       (relative), Edit web/index.html, Edit app.py, `git commit -q` printing
                       nothing, a compaction summary, prompt, a workflow agent that runs pytest.
  2026-12-06 15:00:08  C3 show total; trailers Claude-Session session_01AbCdEf and
                       Co-Authored-By                                       S2 commit_call_window
                       (and S2 CONTINUES S1 through the trailer and S1's bridge)
  2026-12-06 17:00     S4 at /home/dev/shop-tools, a neighbour project: ignored.
  2026-12-07 09:00     S3 at /home/dev/shop: meta record (preamble run), queued prompt,
                       Edit store.py, ./release.sh
  2026-12-07 09:00:05  C4 add count()                                        S3 shell_call_window
  2026-12-08 10:00:00  C5 readme                                             no session

Errors: err_00000000a1 ran at C4 and failed in store.py line 2, which C2 wrote,
so it blames C2. err_00000000b2 names a sha the repo does not have.
add_errors() appends two more, which build() leaves out so the counts above hold:
err_00000000c3 ran at C5 with uncommitted changes and failed in store.py line 6, which
C4 wrote; err_00000000d4 ran at C5 with no frame inside the repo.

Log records: err_00000000a1 was raised in LAUNCH_A by process PID_A as its seq 10. add_logs()
appends log records, which build() leaves out, all on lines whose commits are known:
  LAUNCH_A, PID_A, before the error (seq 7 to 9), the ones "why error" lists, newest first
  LOG_TOTAL_AGAIN, LOG_TOTAL, LOG_MAIN:
    LOG_MAIN         app.py:7    by C3 (S2)   seq 7
    LOG_TOTAL        store.py:2  by C2 (S1)   seq 8, one call site with two messages
    LOG_TOTAL_AGAIN  store.py:2  by C2 (S1)   seq 9
  LOG_AFTER    LAUNCH_A, PID_A, seq 11: after the error, not listed.     store.py:6 by C4 (S3)
  LOG_CHILD    LAUNCH_A, PID_CHILD (a forked child), seq 8: not listed.  store.py:6 by C4 (S3)
  LOG_LATER    LAUNCH_B at C5.                                           app.py:3 by C3 (S2)
  LOG_NO_FILE  LAUNCH_B at C5, made by a library: no file, so no commit.
"""
import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from cc_records import AgentTranscript, Transcript, edit_result, read_result, text_block, write_result, bash_result

RECORDED_ROOT = "/home/dev/shop"
NEIGHBOUR = "/home/dev/shop-tools"
AUTHOR = ("Test Author", "test@example.invalid")
BRIDGE = "cse_01AbCdEf"
TRAILER = "https://claude.ai/code/session_01AbCdEf"

S1 = "11111111-0000-4000-8000-000000000001"
S2 = "11111111-0000-4000-8000-000000000002"
S3 = "11111111-0000-4000-8000-000000000003"
S4 = "11111111-0000-4000-8000-000000000004"
ERR_BLAMED = "err_00000000a1"
ERR_UNKNOWN = "err_00000000b2"
ERR_DIRTY = "err_00000000c3"
ERR_NO_FRAME = "err_00000000d4"
UNKNOWN_SHA = "0123456789abcdef0123456789abcdef01234567"
LAUNCH_A = "launch_0000000000a1"
LAUNCH_B = "launch_0000000000b2"
PID_A, PID_CHILD = 4242, 4243
LOG_MAIN = "log_00000000000000a1"
LOG_TOTAL = "log_00000000000000a2"
LOG_TOTAL_AGAIN = "log_00000000000000a3"
LOG_AFTER = "log_00000000000000a4"
LOG_CHILD = "log_00000000000000a5"
LOG_LATER = "log_00000000000000b1"
LOG_NO_FILE = "log_00000000000000b2"
LOGS_BEFORE_BLAMED = [LOG_TOTAL_AGAIN, LOG_TOTAL, LOG_MAIN]  # newest first

APP_V1 = '''import sys


def main():
    print("shop")


if __name__ == "__main__":
    main()
'''
APP_V2 = '''import sys

from store import total


def main():
    print("shop", total([float(a) for a in sys.argv[1:]]))


if __name__ == "__main__":
    main()
'''
PAGE_V1 = "<h1>Shop</h1>\n"
PAGE_V2 = "<h1>Shop</h1>\n<p id=\"total\"></p>\n"
STORE_V1 = '''def total(prices):
    return sum(prices) / len(prices)
'''
STORE_V2 = STORE_V1 + '''

def count(items):
    return len(items)
'''

EXPECTED_TABLES = {
    "sessions": 3,          # S1, S2, S3; the neighbour S4 is ignored
    "session_bridges": 1,   # S1's cse_01AbCdEf
    "agent_runs": 6,        # S1: prompt, /review. S2: two prompts. S3: preamble, queued prompt
    "agents": 2,            # S1's subagent, S2's workflow agent
    "agent_traces": 20,     # model messages. S1: 8 + subagent 2. S2: 6 + workflow agent 1. S3: 3
    "api_calls": 20,        # the same messages; none is <synthetic>
    "tool_calls": 14,       # S1: Read, Write, Read, Bash, Agent + subagent Read. S2: Read, Edit, Edit,
                            # Bash, Workflow + agent Bash. S3: Edit, Bash
    "file_touches": 8,      # S1: 3 + subagent 1. S2: 3. S3: 1
    "commits": 5,
    "commit_files": 8,      # C1 3, C2 1, C3 2, C4 1, C5 1
    "commit_sessions": 3,   # C2, C3, C4
    "session_continues": 1, # S2 -> S1
    "errors": 2,
    "logs": 0,              # add_logs() appends them
    "meetings": 0,          # the fixture adds no meeting transcripts or tasks
    "segments": 0,
    "tasks": 0,
    "task_refs": 0,
    "ask_runs": 0,         # the fixture records no echtpy ask runs
    "ask_traces": 0,
    "ask_api_calls": 0,
    "ask_tool_calls": 0,
}
EXPECTED_NODES = {"Commit": 5, "Error": 2, "File": 4, "Run": 6, "Session": 3}
EXPECTED_RELATIONSHIPS = {
    "AT": 2,
    "BLAMES": 1,
    "CHANGED": 8,
    "CONTINUES": 1,
    "EDITED": 4,    # S1 prompt: store.py. S2 first prompt: web/index.html, app.py. S3 prompt: store.py
    "HAS_RUN": 6,
    "MADE": 3,
    "READ": 3,      # S1 prompt: app.py. S1 /review (subagent): store.py. S2 first prompt: web/index.html
}

# echtpy why, per commit: (session, rule, number of the prompt that made it, prompts in the
# session up to the commit, the session's total prompts, sessions it continues), or None when
# no session made it. Every session's first human prompt is prompt 1; S1's /review (prompt 2)
# and S2's "now run the tests" (prompt 2) came after their commits.
EXPECTED_WHY_COMMITS = {
    "C1": None,
    "C2": (S1, "hash_in_output", 1, 1, 2, []),
    "C3": (S2, "commit_call_window", 1, 1, 2, [S1]),
    "C4": (S3, "shell_call_window", 1, 1, 1, []),
    "C5": None,
}
# echtpy why, per line of the work tree at C5: (commit, line text, exact edit). The exact edit
# is the name of the tool call that wrote the text, or the reason it was not found, or None
# when no session made the commit. Every Edit in the transcripts writes "b", so only S1's
# Write of store.py carries real text.
EXPECTED_WHY_LINES = {
    "store.py:2": ("C2", "    return sum(prices) / len(prices)", "s1_write"),
    "app.py:3": ("C3", "from store import total",
                 "the session edited the file 1 time but none wrote this text"),
    "store.py:6": ("C4", "    return len(items)",
                   "the session edited the file 1 time but none wrote this text"),
    "README.md:3": ("C5", "A tiny shop.", None),
}
# A line added to store.py and not committed: the runs that edited store.py, newest first.
EXPECTED_WHY_UNCOMMITTED_STORE = [(S3, "s3_prompt"), (S1, "s1_prompt")]
# echtpy why for text: the hits, newest first, as (kind, name): a run name for a prompt, C1..C5
# for a commit, an error id. Searched: human prompts, commit subject and body, error messages.
# "t" is in more than five of them; the five newest are the error at 12-07 11:00, C4 (09:00:05),
# S3's prompt (09:00:02), S2's second prompt (12-06 15:00:11) and C3 (15:00:08).
EXPECTED_WHY_TEXT = {
    "store module": [("prompt", "s1_prompt")],
    "total function": [("prompt", "s1_prompt")],        # S2's prompt has "total" but not "function"
    "show total": [("commit", "C3"), ("prompt", "s2_prompt1")],
    "add count": [("commit", "C4")],
    "ADD Count": [("commit", "C4")],
    "claude-session": [("commit", "C3")],               # in C3's body, as a trailer
    "division": [("error", ERR_BLAMED)],
    "'x'": [("error", ERR_UNKNOWN)],
    "T": [("error", ERR_UNKNOWN), ("commit", "C4"), ("prompt", "s3_prompt"), ("prompt", "s2_prompt2"),
          ("commit", "C3")],
    "zebra": [],
    "store zebra": [],
    "%": [],
    "'; DROP TABLE commits; --": [],
    '"total': [],
    "a\\b": [],
}
# A text that finds only one prompt -> (that prompt, the commits its session made from the
# prompt's start on).
EXPECTED_WHY_PROMPT_COMMITS = {
    "store module": ("s1_prompt", ["C2"]),
    "command-name review": ("s1_review", []),
    "make the page": ("s2_prompt1", ["C3"]),
    "run the tests": ("s2_prompt2", []),
    "cut a release": ("s3_prompt", ["C4"]),
}
# echtpy why, per error: (the commit that ran, the commit it blames, the exact edit as in
# EXPECTED_WHY_LINES), with None for the blamed commit when it cannot be blamed. The blamed
# commits' sessions and prompts are in EXPECTED_WHY_COMMITS.
EXPECTED_WHY_ERRORS = {
    ERR_BLAMED: ("C4", "C2", "s1_write"),
    ERR_UNKNOWN: (None, None, None),     # its sha is not in the repo
    ERR_DIRTY: ("C5", "C4", "the session edited the file 1 time but none wrote this text"),
    ERR_NO_FRAME: ("C5", None, None),
}
# "error" names the newest error by time: in build()'s log, and after add_errors(), whose
# newest error is not its last line.
EXPECTED_WHY_LATEST = ERR_UNKNOWN
EXPECTED_WHY_LATEST_ADDED = ERR_DIRTY


@dataclass
class Fixture:
    root: Path
    repo: Path
    transcripts: Path
    log: Path
    store: Path
    recorded_root: str = RECORDED_ROOT
    commits: dict[str, str] = field(default_factory=dict)      # C1..C5 -> full hash
    runs: dict[str, str] = field(default_factory=dict)         # name -> run id
    tool_calls: dict[str, str] = field(default_factory=dict)   # name -> tool call id
    neighbour_short: str = ""
    tables: dict[str, int] = field(default_factory=lambda: dict(EXPECTED_TABLES))
    nodes: dict[str, int] = field(default_factory=lambda: dict(EXPECTED_NODES))
    relationships: dict[str, int] = field(default_factory=lambda: dict(EXPECTED_RELATIONSHIPS))

    def args(self) -> list[str]:
        """The global options that point echtpy at this fixture."""
        return ["--repo", str(self.repo), "--store", str(self.store), "--log", str(self.log),
                "--transcripts", str(self.transcripts), "--recorded-root", self.recorded_root]

    def made(self) -> dict[str, tuple]:
        """Commit hash -> (session, rule, tool call id, run id), as commit_sessions must hold it."""
        return {
            self.commits["C2"]: (S1, "hash_in_output", self.tool_calls["s1_commit"], self.runs["s1_prompt"]),
            self.commits["C3"]: (S2, "commit_call_window", self.tool_calls["s2_commit"], self.runs["s2_prompt1"]),
            self.commits["C4"]: (S3, "shell_call_window", self.tool_calls["s3_release"], self.runs["s3_prompt"]),
        }


def _git(repo: Path, *args: str, when: str | None = None) -> str:
    # The user's own git config (signing, hooks) must not change the fixture's hashes.
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": AUTHOR[0], "GIT_AUTHOR_EMAIL": AUTHOR[1],
           "GIT_COMMITTER_NAME": AUTHOR[0], "GIT_COMMITTER_EMAIL": AUTHOR[1]}
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str, when: datetime) -> str:
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(repo, "add", *files)
    _git(repo, "commit", "-q", "-m", message, when=when.strftime("%Y-%m-%dT%H:%M:%S+00:00"))
    return _git(repo, "rev-parse", "HEAD")


def build(root: Path) -> Fixture:
    """Build the whole fixture under root and return its paths and expected answers."""
    fx = Fixture(root=root, repo=root / "shop", transcripts=root / "claude" / "projects",
                 log=root / "log", store=root / "store")
    fx.repo.mkdir(parents=True)
    _git(fx.repo, "init", "-q", "-b", "main")
    r = RECORDED_ROOT
    c = fx.commits

    c["C1"] = _commit(fx.repo, {"app.py": APP_V1, "web/index.html": PAGE_V1, "README.md": "# shop\n"},
                      "initial app", datetime(2026, 12, 6, 13, 0, 0))

    # S1: one human prompt and one slash command, a subagent, a commit that prints its hash.
    s1 = Transcript(S1, cwd=r, start=datetime(2026, 12, 6, 14, 0, 0))
    s1.mode()
    s1.bridge(BRIDGE)
    fx.runs["s1_prompt"] = s1.prompt("add a store module with a total function")      # 14:00:01
    s1.assistant([text_block("Reading the app first.")])                                # :02
    s1.tool("Read", {"file_path": f"{r}/app.py"}, "app", tool_use_result=read_result(f"{r}/app.py"))  # :03-:04
    fx.tool_calls["s1_write"] = s1.tool("Write", {"file_path": f"{r}/store.py", "content": STORE_V1},
                                        "File created.",
                                        tool_use_result=write_result(f"{r}/store.py", STORE_V1))  # :05-:06
    s1.tool("Read", {"file_path": "/etc/hosts"}, "hosts", tool_use_result=read_result("/etc/hosts"))  # :07-:08
    c["C2"] = _commit(fx.repo, {"store.py": STORE_V1}, "add store", datetime(2026, 12, 6, 14, 0, 9))
    fx.tool_calls["s1_commit"] = s1.bash_commit("git add store.py && git commit -m 'add store'",
                                                c["C2"][:7], "add store")               # :09-:10
    s1.assistant([text_block("Done.")])                                                 # :11
    fx.runs["s1_review"] = s1.slash("review")                                           # :12
    s1.meta("The review skill's instructions.")                                         # :13
    sub: AgentTranscript = s1.spawn_agent("a1b2c3d4e5f6a7b8")                           # :14-:15
    sub.tool("Read", {"file_path": f"{r}/store.py"}, "store", tool_use_result=read_result(f"{r}/store.py"))
    sub.assistant([text_block("Looks fine.")])
    s1.assistant([text_block("Review done.")])                                          # :16
    s1.write(fx.transcripts)

    # S2: started in web/, so its folder is named after that subdirectory.
    w = f"{r}/web"
    s2 = Transcript(S2, cwd=w, start=datetime(2026, 12, 6, 15, 0, 0))
    fx.runs["s2_prompt1"] = s2.prompt("make the page show the total")                  # 15:00:01
    s2.tool("Read", {"file_path": "index.html"}, "page", tool_use_result=read_result(f"{w}/index.html"))  # :02-:03
    s2.tool("Edit", {"file_path": f"{w}/index.html", "old_string": "a", "new_string": "b"},
            "The file has been updated.", tool_use_result=edit_result(f"{w}/index.html"))  # :04-:05
    s2.tool("Edit", {"file_path": f"{r}/app.py", "old_string": "a", "new_string": "b"},
            "The file has been updated.", tool_use_result=edit_result(f"{r}/app.py"))   # :06-:07
    c["C3"] = _commit(fx.repo, {"app.py": APP_V2, "web/index.html": PAGE_V2},
                      f"show total\n\nClaude-Session: {TRAILER}\n"
                      "Co-Authored-By: Claude <noreply@example.invalid>",
                      datetime(2026, 12, 6, 15, 0, 8))
    fx.tool_calls["s2_commit"] = s2.tool("Bash", {"command": "git commit -qam 'show total'"}, "",
                                         tool_use_result=bash_result(""))               # :08-:09
    s2.compact_summary()                                                                # :10
    fx.runs["s2_prompt2"] = s2.prompt("now run the tests")                              # :11
    (wf_agent,) = s2.run_workflow("wf-check", ["wf0000000000000a"])                     # :12-:13
    wf_agent.tool("Bash", {"command": "python -m pytest -q"}, "2 passed", tool_use_result=bash_result("2 passed"))
    s2.assistant([text_block("Tests pass.")])                                           # :14
    s2.write(fx.transcripts)

    # S4: a neighbour project whose directory name starts with the repo's name.
    s4 = Transcript(S4, cwd=NEIGHBOUR, start=datetime(2026, 12, 6, 17, 0, 0))
    s4.prompt("tidy the notes")
    s4.tool("Edit", {"file_path": f"{NEIGHBOUR}/notes.txt", "old_string": "a", "new_string": "b"},
            "The file has been updated.", tool_use_result=edit_result(f"{NEIGHBOUR}/notes.txt"))
    fx.neighbour_short = "fedcba9"
    s4.bash_commit("git commit -am tidy", fx.neighbour_short, "tidy")
    s4.write(fx.transcripts)

    # S3: opens with a meta record, so its first run is the preamble.
    s3 = Transcript(S3, cwd=r, start=datetime(2026, 12, 7, 9, 0, 0))
    s3.meta("Caveat: the messages below were generated by the user while running local commands.")  # 09:00:01
    fx.runs["s3_preamble"] = f"{S3}:preamble"
    fx.runs["s3_prompt"] = s3.prompt("cut a release", source="queued")                  # :02
    s3.tool("Edit", {"file_path": f"{r}/store.py", "old_string": "a", "new_string": "b"},
            "The file has been updated.", tool_use_result=edit_result(f"{r}/store.py"))  # :03-:04
    c["C4"] = _commit(fx.repo, {"store.py": STORE_V2}, "add count", datetime(2026, 12, 7, 9, 0, 5))
    fx.tool_calls["s3_release"] = s3.tool("Bash", {"command": "./release.sh"}, "released",
                                          tool_use_result=bash_result("released"))       # :05-:06
    s3.assistant([text_block("Released.")])                                             # :07
    s3.write(fx.transcripts)

    c["C5"] = _commit(fx.repo, {"README.md": "# shop\n\nA tiny shop.\n"}, "readme",
                      datetime(2026, 12, 8, 10, 0, 0))
    assert not any(h.startswith(fx.neighbour_short) for h in c.values())

    fx.log.mkdir(parents=True)
    errors = [
        {"id": ERR_BLAMED, "ts": "2026-12-07T10:00:00Z", "type": "ZeroDivisionError",
         "message": "division by zero", "sha": c["C4"], "dirty": False,
         "launch": LAUNCH_A, "pid": PID_A, "seq": 10,
         "frames": [{"file": "app.py", "line": 7, "function": "main"},
                    {"file": "store.py", "line": 2, "function": "total"}]},
        {"id": ERR_UNKNOWN, "ts": "2026-12-07T11:00:00Z", "type": "ValueError",
         "message": "could not convert string to float: 'x'", "sha": UNKNOWN_SHA, "dirty": True,
         "frames": [{"file": "app.py", "line": 7, "function": "main"}]},
    ]
    (fx.log / "errors.jsonl").write_text("".join(json.dumps(e) + "\n" for e in errors))
    return fx


def add_errors(fx: Fixture) -> None:
    """Append the dirty-tree error and the error with no frame inside the repo to the log."""
    errors = [
        {"id": ERR_DIRTY, "ts": "2026-12-08T12:00:00Z", "type": "TypeError",
         "message": "object of type 'int' has no len()", "sha": fx.commits["C5"], "dirty": True,
         "frames": [{"file": "app.py", "line": 7, "function": "main"},
                    {"file": "store.py", "line": 6, "function": "count"}]},
        {"id": ERR_NO_FRAME, "ts": "2026-12-08T11:00:00Z", "type": "KeyboardInterrupt",
         "message": "", "sha": fx.commits["C5"], "dirty": False, "frames": []},
    ]
    with (fx.log / "errors.jsonl").open("a") as f:
        f.write("".join(json.dumps(e) + "\n" for e in errors))


def add_logs(fx: Fixture) -> None:
    """Append the log records the docstring lists, written as the hook writes them."""
    def rec(id, ts, level, logger, message, file, line, function, text, sha, launch, pid, seq):
        return {"id": id, "ts": ts, "level": level, "logger": logger, "message": message, "exc": None,
                "file": file, "line": line, "function": function, "text": text, "sha": sha, "dirty": False,
                "launch": launch, "pid": pid, "seq": seq}
    c4, c5 = fx.commits["C4"], fx.commits["C5"]
    main = ("app.py", 7, "main", 'print("shop", total([float(a) for a in sys.argv[1:]]))')
    total = ("store.py", 2, "total", "return sum(prices) / len(prices)")
    count = ("store.py", 6, "count", "return len(items)")
    logs = [
        rec(LOG_MAIN, "2026-12-07T09:59:57.000+00:00", "INFO", "shop", "pricing 3 items", *main, c4, LAUNCH_A, PID_A, 7),
        rec(LOG_CHILD, "2026-12-07T09:59:57.500+00:00", "INFO", "shop.store", "child counting 3 items", *count, c4,
            LAUNCH_A, PID_CHILD, 8),
        rec(LOG_TOTAL, "2026-12-07T09:59:58.250+00:00", "INFO", "shop.store", "summing 3 prices", *total, c4,
            LAUNCH_A, PID_A, 8),
        rec(LOG_TOTAL_AGAIN, "2026-12-07T09:59:59.500+00:00", "WARNING", "shop.store", "summing 0 prices", *total, c4,
            LAUNCH_A, PID_A, 9),
        rec(LOG_AFTER, "2026-12-07T10:00:00.000+00:00", "INFO", "shop.store", "counting 0 items", *count, c4,
            LAUNCH_A, PID_A, 11),
        rec(LOG_LATER, "2026-12-08T11:30:00.000+00:00", "INFO", "shop", "imported store", "app.py", 3, "<module>",
            "from store import total", c5, LAUNCH_B, 5150, 1),
        rec(LOG_NO_FILE, "2026-12-08T11:30:01.000+00:00", "DEBUG", "urllib3.connectionpool",
            "Starting new HTTPS connection (1): example.invalid:443", None, None, None, None, c5, LAUNCH_B, 5150, 2),
    ]
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write("".join(json.dumps(r) + "\n" for r in logs))
