"""The plan's checkpoint, end to end: an error raised by a real app leads back to the commit, the
session and the prompt behind the failing line.

A small invoice totaller is built in a temporary git repo by three invented Claude Code sessions
whose transcripts agree exactly with the repo: every Write and Edit holds the real text, and every
commit is made at the time of its session's `git commit` call. Only the sessions are invented; the
app, its crash, the hook that logs it, and every echtpy command are real processes.

  2026-12-06 13:00:00  C1 initial app                                  no session
  2026-12-06 14:00     S1: runs echtpy init, makes the entry point import echtpy_hook,
                       commits printing the short hash                 C2, hash_in_output
  2026-12-06 15:00     S2: adds the rounding table (USD and EUR only), commits with -q
                       printing nothing                                C3, commit_call_window
  (the app runs at C3 on a JPY invoice and crashes in round_currency, whose line C3 wrote)
  2026-12-07 09:00     S3: fixes JPY, commits printing the short hash  C4, hash_in_output
"""
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from cc_records import Transcript, bash_result, edit_result, text_block

ECHTPY = str(Path(sys.executable).parent / "echtpy")
AUTHOR = ("Test Author", "test@example.invalid")
S1 = "22222222-0000-4000-8000-000000000001"
S2 = "22222222-0000-4000-8000-000000000002"
S3 = "22222222-0000-4000-8000-000000000003"

INIT = '"""Invoice totals per currency."""\n'
ITEMS = '''\
"""Invoice lines from the command line."""


def parse(args):
    """AMOUNT CURRENCY pairs to (amount, currency) items."""
    return [(float(a), c.upper()) for a, c in zip(args[::2], args[1::2])]
'''
INVOICE = '''\
"""Invoice totals, one per currency."""


def totals(items):
    """Sum (amount, currency) items into one total per currency."""
    out = {}
    for amount, code in items:
        out[code] = out.get(code, 0) + amount
    return out
'''
MAIN = '''\
"""python -m tally AMOUNT CURRENCY [AMOUNT CURRENCY ...]: print the invoice's totals."""
import sys

from tally.items import parse
from tally.invoice import totals


def main(args):
    for code, total in sorted(totals(parse(args)).items()):
        print(code, total)


if __name__ == "__main__":
    main(sys.argv[1:])
'''
# S1's edits to the entry point: the hook first, and in the second variant a top-level handler.
HOOK_IMPORT = ("import sys\n", "import sys\n\nimport echtpy_hook\n")
HANDLER = ("    main(sys.argv[1:])\n",
           "    try:\n"
           "        main(sys.argv[1:])\n"
           "    except Exception as e:\n"
           "        echtpy_hook.record(*sys.exc_info())\n"
           "        sys.exit(f\"tally: cannot total this invoice: {e!r}\")\n")
# S2's edits to invoice.py: the table, then rounding with it.
TABLE = ('"""Invoice totals, one per currency."""\n',
         '"""Invoice totals, one per currency."""\n\n# Decimal places per currency.\n'
         'DECIMALS = {"USD": 2, "EUR": 2}\n')
ROUND = ("    return out\n",
         "    return {code: round_currency(total, code) for code, total in out.items()}\n\n\n"
         "def round_currency(amount, code):\n"
         "    return round(amount, DECIMALS[code])\n")
FAILING = "    return round(amount, DECIMALS[code])"
# S3's fix.
FIX_TABLE = ('DECIMALS = {"USD": 2, "EUR": 2}\n', 'DECIMALS = {"USD": 2, "EUR": 2, "JPY": 0}\n')
FIX_ROUND = ("    return round(amount, DECIMALS[code])\n", "    return round(amount, DECIMALS.get(code, 2))\n")

P1 = "set up echtpy in this repo and make the app log its errors"
P2 = "totals must be rounded per currency: USD and EUR to 2 decimal places"
P3 = "tally crashes on a JPY invoice with KeyError: 'JPY'; yen has no decimals"
INVOICE_ARGS = ["10.005", "usd", "3.333", "eur", "500", "jpy"]


@dataclass
class App:
    root: Path
    repo: Path
    transcripts: Path
    env: dict
    caught: bool
    commits: dict[str, str] = field(default_factory=dict)      # C1..C4 -> full hash
    runs: dict[str, str] = field(default_factory=dict)         # S1..S3 -> the run of its prompt
    tool_calls: dict[str, str] = field(default_factory=dict)   # name -> tool call id

    @property
    def log(self) -> Path:
        return self.repo / ".echtpy-log" / "errors.jsonl"

    def git(self, *args: str, when: datetime | None = None) -> str:
        env = dict(self.env)
        if when:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        return subprocess.run(["git", *args], cwd=self.repo, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def echtpy(self, *args: str) -> str:
        """echtpy as a person runs it in the repo: every path left to its default but the transcripts."""
        out = subprocess.run([ECHTPY, "--transcripts", str(self.transcripts), *args], cwd=self.repo,
                             env=self.env, capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        return out.stdout

    def tally(self) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "tally", *INVOICE_ARGS], cwd=self.repo, env=self.env,
                              capture_output=True, text=True)

    def recorded(self, rel: str) -> str:
        return f"{os.path.realpath(self.repo)}/{rel}"

    def write(self, rel: str, text: str) -> None:
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def edit(self, s: Transcript, rel: str, change: tuple[str, str]) -> str:
        """Apply one Edit to the work tree and record it in s with the same strings."""
        old, new = change
        text = (self.repo / rel).read_text()
        assert text.count(old) == 1, (rel, old)
        (self.repo / rel).write_text(text.replace(old, new))
        return s.tool("Edit", {"file_path": self.recorded(rel), "old_string": old, "new_string": new},
                      "The file has been updated.", tool_use_result=edit_result(self.recorded(rel), old, new))

    def commit_in(self, s: Transcript, name: str, message: str, print_hash: bool) -> None:
        """Commit at the time s's `git commit` call starts, and record the call with git's real output."""
        when = s.clock + timedelta(seconds=1)
        self.git("add", "-A")
        out = self.git("commit", "-m", message, when=when)
        self.commits[name] = self.git("rev-parse", "HEAD")
        if print_hash:
            assert self.commits[name][:7] in out
            self.tool_calls[name] = s.tool("Bash", {"command": f"git add -A && git commit -m '{message}'",
                                                    "description": "Commit"}, out, tool_use_result=bash_result(out))
        else:
            self.tool_calls[name] = s.tool("Bash", {"command": f"git add -A && git commit -qm '{message}'",
                                                    "description": "Commit"}, "", tool_use_result=bash_result(""))
        assert s.clock - timedelta(seconds=1) == when


def lineno(text: str, needle: str) -> int:
    (n,) = [i for i, line in enumerate(text.splitlines(), 1) if line == needle]
    return n


def build(tmp_path: Path, caught: bool) -> App:
    """Steps 1 to 3: the app at C1, init through the command line, and sessions S1 and S2."""
    (tmp_path / "no-config").mkdir()
    env = {k: v for k, v in os.environ.items() if k != "ECHTPY_LOG"}
    # The user's own git config (signing, hooks) must not change the hashes; no real history is read.
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "CLAUDE_CONFIG_DIR": str(tmp_path / "no-config"),
            "GIT_AUTHOR_NAME": AUTHOR[0], "GIT_AUTHOR_EMAIL": AUTHOR[1],
            "GIT_COMMITTER_NAME": AUTHOR[0], "GIT_COMMITTER_EMAIL": AUTHOR[1], "PYTHONDONTWRITEBYTECODE": "1"}
    app = App(root=tmp_path, repo=tmp_path / "tally-app", transcripts=tmp_path / "claude" / "projects",
              env=env, caught=caught)
    app.repo.mkdir()
    app.git("init", "-q", "-b", "main")
    for rel, text in {"tally/__init__.py": INIT, "tally/items.py": ITEMS, "tally/invoice.py": INVOICE,
                      "tally/__main__.py": MAIN}.items():
        app.write(rel, text)
    app.git("add", "-A")
    app.git("commit", "-qm", "initial tally app", when=datetime(2026, 12, 6, 13, 0, 0))
    app.commits["C1"] = app.git("rev-parse", "HEAD")
    cwd = os.path.realpath(app.repo)

    # S1: the real echtpy init, its real output in the transcript, then the hook at the entry point.
    s1 = Transcript(S1, cwd=cwd, start=datetime(2026, 12, 6, 14, 0, 0))
    app.runs["S1"] = s1.prompt(P1)
    out = app.echtpy("init")
    assert out.splitlines() == ["created CLAUDE.md with the echtpy block",
                                "created .gitignore with .echtpy/, .echtpy-log/", "created echtpy_hook.py"]
    s1.tool("Bash", {"command": "echtpy init", "description": "Set up echtpy"}, out.strip(),
            tool_use_result=bash_result(out.strip()))
    app.edit(s1, "tally/__main__.py", HOOK_IMPORT)
    if caught:
        app.edit(s1, "tally/__main__.py", HANDLER)
    app.commit_in(s1, "C2", "set up echtpy and log errors", print_hash=True)
    assert set(app.git("show", "--name-only", "--format=", "HEAD").split()) == {
        "CLAUDE.md", ".gitignore", "echtpy_hook.py", "tally/__main__.py"}
    s1.assistant([text_block("echtpy is set up and the app logs its errors.")])
    s1.write(app.transcripts)

    # S2: the session whose prompt holds the bug, since it names only USD and EUR.
    s2 = Transcript(S2, cwd=cwd, start=datetime(2026, 12, 6, 15, 0, 0))
    app.runs["S2"] = s2.prompt(P2)
    s2.assistant([text_block("Adding a table of decimal places.")])
    app.edit(s2, "tally/invoice.py", TABLE)
    app.tool_calls["round"] = app.edit(s2, "tally/invoice.py", ROUND)
    app.commit_in(s2, "C3", "round totals per currency", print_hash=False)
    s2.assistant([text_block("Totals are rounded per currency.")])
    s2.write(app.transcripts)
    return app


def fix(app: App) -> None:
    """Step 7's session: S3 fixes the line and commits."""
    s3 = Transcript(S3, cwd=os.path.realpath(app.repo), start=datetime(2026, 12, 7, 9, 0, 0))
    app.runs["S3"] = s3.prompt(P3)
    app.edit(s3, "tally/invoice.py", FIX_TABLE)
    app.edit(s3, "tally/invoice.py", FIX_ROUND)
    app.commit_in(s3, "C4", "round yen and unknown currencies", print_hash=True)
    s3.write(app.transcripts)


def frames(app: App) -> list[dict]:
    """The frames inside the repo the hook must log, outermost first, from the source at C3."""
    main = app.git("show", f"{app.commits['C3']}:tally/__main__.py")
    invoice = app.git("show", f"{app.commits['C3']}:tally/invoice.py") + "\n"
    call = "        main(sys.argv[1:])" if app.caught else "    main(sys.argv[1:])"
    loop = "    for code, total in sorted(totals(parse(args)).items()):"
    return [
        {"file": "tally/__main__.py", "line": lineno(main, call), "function": "<module>", "text": call.strip()},
        {"file": "tally/__main__.py", "line": lineno(main, loop), "function": "main", "text": loop.strip()},
        {"file": "tally/invoice.py", "line": lineno(invoice, ROUND[1].splitlines()[0]), "function": "totals",
         "text": ROUND[1].splitlines()[0].strip()},
        {"file": "tally/invoice.py", "line": lineno(invoice, FAILING), "function": "round_currency",
         "text": FAILING.strip()},
    ]


def why(app: App, target: str, *flags: str) -> dict:
    a = json.loads(app.echtpy("why", target, "--json", *flags))
    assert a.pop("engine") == ("sql" if "--sql" in flags else "cypher")
    assert set(a.pop("ms")) == {"blame", "query", "total"}
    return a


def expected_text(app: App, error: dict) -> str:
    c3, line = app.commits["C3"], error["frames"][-1]["line"]
    ts = error["ts"]
    head = [
        f"Error {error['id']}  KeyError: 'JPY'  {ts[:10]} {ts[11:16]} UTC",
        f"  at tally/invoice.py:{line} in round_currency  (version {c3[:7]}, clean tree)",
        f"  <- Commit {c3[:7]}  \"round totals per currency\"  2026-12-06 15:00 UTC",
        f"  <- Session {S2[:8]}  2026-12-06, 1 prompt  (rule: commit_call_window)",
        f"  <- Prompt 1 of 1  \"{P2}\"",
        f"     exact edit: found (Edit, tool call {app.tool_calls['round']}, prompt 1)",
        "Frames inside the repo, outermost first:",
    ]
    return "\n".join(head + [f"  {f['file']}:{f['line']} in {f['function']}" for f in error["frames"]] + [
        "Prompts in this session up to the commit:",
        f"  *  1. {P2}",
        "Files the commit changed: 1",
        "  tally/invoice.py",
        f"ids: error={error['id']} commit={c3} session={S2} run={app.runs['S2']}",
    ]) + "\n"


def check_answer(app: App, a: dict, error: dict) -> None:
    """The --json answer for the error: every id is the known one."""
    assert a["kind"] == "error"
    assert a["error"] | {"time": None} == {
        "id": error["id"], "time": None, "type": "KeyError", "message": "'JPY'", "sha": app.commits["C3"],
        "dirty": False, "file": "tally/invoice.py", "line": error["frames"][-1]["line"],
        "function": "round_currency", "frames": error["frames"]}
    assert a["line"] == {"path": "tally/invoice.py", "number": error["frames"][-1]["line"], "text": FAILING,
                         "commit": app.commits["C3"]}
    assert a["commit"]["hash"] == app.commits["C3"]
    assert a["session"]["id"] == S2
    assert a["made"] == {"rule": "commit_call_window", "run_id": app.runs["S2"], "tool_call_id": app.tool_calls["C3"]}
    assert a["made_by"] == {"run_id": app.runs["S2"], "index": 1}
    assert [(p["run_id"], p["text"], p["made_commit"]) for p in a["prompts"]] == [(app.runs["S2"], P2, True)]
    assert a["exact_edit"] == {"found": True, "reason": None, "run_id": app.runs["S2"], "index": 1,
                               "tool": "Edit", "tool_call_id": app.tool_calls["round"]}
    assert a["changed"] == {"count": 1, "files": ["tally/invoice.py"]}


@pytest.mark.parametrize("caught", [False, True], ids=["uncaught", "caught"])
def test_error_leads_back_to_commit_session_and_prompt(tmp_path, caught):
    app = build(tmp_path, caught)
    commits = app.echtpy("ingest", "--json")
    assert json.loads(commits)["tables"]["commit_sessions"] == 2

    # Step 4: the app crashes for real, and the real hook logs it.
    run = app.tally()
    assert run.returncode == 1 and run.stdout == ""
    if caught:
        assert run.stderr == "tally: cannot total this invoice: KeyError('JPY')\n"
    else:
        assert run.stderr.startswith("Traceback") and run.stderr.endswith("KeyError: 'JPY'\n")
    (line,) = app.log.read_text().splitlines()
    error = json.loads(line)
    assert error["id"].startswith("err_") and len(error["id"]) == 14
    assert error | {"id": None, "ts": None} == {"id": None, "ts": None, "type": "KeyError", "message": "'JPY'",
                                                "sha": app.commits["C3"], "dirty": False, "frames": frames(app)}

    # Step 5: ingest, then why, on both engines and from the line and the message too.
    app.echtpy("ingest")
    text = app.echtpy("why", "error")
    print(text)
    assert text == expected_text(app, error)
    a = why(app, "error")
    check_answer(app, a, error)
    assert why(app, "error", "--sql") == a
    assert why(app, error["id"]) == a | {"target": error["id"]}
    failing = f"tally/invoice.py:{error['frames'][-1]['line']}"
    by_line = why(app, failing)
    assert (by_line["commit"]["hash"], by_line["session"]["id"]) == (app.commits["C3"], S2)
    assert by_line["exact_edit"]["tool_call_id"] == app.tool_calls["round"]
    (hit,) = why(app, "'JPY'")["hits"]
    assert (hit["kind"], hit["id"], hit["file"], hit["line"]) == ("error", error["id"], "tally/invoice.py",
                                                                  error["frames"][-1]["line"])
    via_hit = why(app, hit["id"])
    assert (via_hit["commit"]["hash"], via_hit["session"]["id"]) == (app.commits["C3"], S2)

    # Step 6: the log is raw and outside the store, so a new store gives the same answer.
    shutil.rmtree(app.repo / ".echtpy")
    app.echtpy("ingest")
    assert app.echtpy("why", "error") == text
    assert why(app, "error") == a

    # Step 7: fixed in S3's commit, the app runs clean and logs nothing new; the old error is still
    # explained at the version that ran, although the line has changed since.
    fix(app)
    run = app.tally()
    assert (run.returncode, run.stderr) == (0, "")
    assert run.stdout.splitlines() == ["EUR 3.33", "JPY 500.0", "USD 10.01"]
    assert app.log.read_text() == line + "\n"
    app.echtpy("ingest")
    assert app.echtpy("why", "error") == text
    assert why(app, "error") == a
    assert why(app, "error", "--sql") == a
    now = why(app, failing)
    assert now["line"]["text"] == FIX_ROUND[1].rstrip("\n")
    assert (now["commit"]["hash"], now["session"]["id"]) == (app.commits["C4"], S3)
