"""The error hook, run as the app being built runs it: a real Python process in a temporary git repo."""
import ast
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from echtpy import errors, init

HOOK = init.hook()

RUN = '''\
import sys

import echtpy_hook
from tally import invoice


class Unprintable(Exception):
    def __str__(self):
        raise RuntimeError("no str")


def main(mode):
    if mode == "caught":
        try:
            invoice.parse("{")
        except ValueError:
            echtpy_hook.record(*sys.exc_info())
        print("handled, carrying on")
    elif mode == "stdlib":
        invoice.parse("{")  # mark:run-stdlib
    elif mode in ("vendored", "site"):
        sys.path.insert(0, sys.argv[2])
        import vendored
        vendored.call(invoice.rate, "JPY")  # mark:run-vendored
    elif mode == "big":
        raise ValueError("x" * 200000)
    elif mode == "thread":
        import threading
        t = threading.Thread(target=invoice.rate, args=("JPY",))
        t.start()
        t.join()
        print("main thread carries on")
    elif mode == "interrupt":
        raise KeyboardInterrupt
    elif mode == "exit":
        sys.exit(3)
    elif mode == "unprintable":
        raise Unprintable()
    elif mode == "surrogate":
        import os
        raise ValueError("unknown currency " + os.fsdecode(b"\\xff"))
    elif mode == "late":
        import os, time
        later = time.time() + 5  # as if the file were edited while the app runs
        os.utime("tally/invoice.py", (later, later))
        invoice.rate("JPY")
    elif mode == "gone":
        import os
        os.remove("tally/invoice.py")  # as if the module were deleted or moved while the app runs
        invoice.rate("JPY")
    else:
        invoice.rate("JPY")  # mark:run-main


main(sys.argv[1])  # mark:run-top
'''

INVOICE = '''\
import json

RATES = {"USD": 1.0}


def rate(code):
    return RATES[code]  # mark:rate


def parse(text):
    return json.loads(text)  # mark:parse
'''

VENDORED = '''\
def call(f, *args):
    return f(*args)
'''

GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Test Author", "GIT_AUTHOR_EMAIL": "test@example.invalid",
           "GIT_COMMITTER_NAME": "Test Author", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

# The hook must run on the oldest Python an app might use; /usr/bin/python3 is 3.9 on current macOS.
PYTHONS = [sys.executable] + [p for p in ["/usr/bin/python3"] if os.path.exists(p)]


def line_of(text: str, mark: str) -> int:
    return next(i for i, line in enumerate(text.splitlines(), 1) if f"# mark:{mark}" in line)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, env={**os.environ, **GIT_ENV}, check=True,
                          capture_output=True, text=True).stdout.strip()


def make_app(root: Path, with_git: bool = True) -> Path:
    for rel, text in {"run.py": RUN, "tally/__init__.py": "", "tally/invoice.py": INVOICE,
                      ".venv/lib/site-packages/vendored.py": VENDORED,
                      "venv/lib/python3/site-packages/vendored.py": VENDORED}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    (root / "echtpy_hook.py").write_bytes(HOOK)
    if with_git:
        git(root, "init", "-q")
        git(root, "add", "run.py", "tally", "echtpy_hook.py")
        git(root, "commit", "-q", "-m", "a tiny app")
    return root


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path / "app")


def run(repo: Path, *args: str, python: str = sys.executable, log: str | None = None,
        wait: bool = True, path: str | None = None):
    env = {k: v for k, v in os.environ.items() if k not in ("ECHTPY_LOG", "PYTHONPATH")}
    # The hook must find the repo through git's own discovery, never through the test's environment.
    env.update(GIT_ENV, GIT_CEILING_DIRECTORIES=str(repo.parent))
    if path is not None:
        env["PATH"] = path
    if log is not None:
        env["ECHTPY_LOG"] = log
    cmd = [python, str(repo / "run.py"), *args]
    if not wait:
        return subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True)


def logged(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def errors_of(repo: Path) -> list[dict]:
    return logged(repo / ".echtpy-log" / "errors.jsonl")


@pytest.mark.parametrize("python", PYTHONS)
def test_uncaught_error_writes_one_whole_line(app, python):
    out = run(app, "main", python=python)
    assert out.returncode == 1
    assert "Traceback (most recent call last)" in out.stderr and "KeyError: 'JPY'" in out.stderr
    [e] = errors_of(app)
    assert set(e) == {"id", "ts", "type", "message", "sha", "dirty", "launch", "pid", "seq", "frames"}
    assert isinstance(e["pid"], int) and e["seq"] >= 1
    assert re.fullmatch(r"launch_[0-9a-f]{12}", e["launch"])
    assert re.fullmatch(r"err_[0-9a-f]{10}", e["id"])
    ts = datetime.fromisoformat(e["ts"])
    assert ts.utcoffset().total_seconds() == 0
    assert (e["type"], e["message"]) == ("KeyError", "'JPY'")
    assert e["sha"] == git(app, "rev-parse", "HEAD") and e["dirty"] is False
    assert e["frames"] == [
        {"file": "run.py", "line": line_of(RUN, "run-top"), "function": "<module>",
         "text": "main(sys.argv[1])  # mark:run-top"},
        {"file": "run.py", "line": line_of(RUN, "run-main"), "function": "main",
         "text": 'invoice.rate("JPY")  # mark:run-main'},
        {"file": "tally/invoice.py", "line": line_of(INVOICE, "rate"), "function": "rate",
         "text": "return RATES[code]  # mark:rate"},
    ]


def test_error_inside_the_standard_library_ends_at_the_apps_line(app):
    run(app, "stdlib")
    [e] = errors_of(app)
    assert e["type"] == "JSONDecodeError"
    assert [(f["file"], f["line"]) for f in e["frames"]] == [
        ("run.py", line_of(RUN, "run-top")), ("run.py", line_of(RUN, "run-stdlib")),
        ("tally/invoice.py", line_of(INVOICE, "parse"))]


@pytest.mark.parametrize("libdir", [".venv/lib/site-packages", "venv/lib/python3/site-packages"])
def test_frames_from_a_virtual_environment_inside_the_repo_are_left_out(app, libdir):
    out = run(app, "vendored", str(app / libdir))
    assert out.returncode == 1 and "vendored.py" in out.stderr
    [e] = errors_of(app)
    assert [f["file"] for f in e["frames"]] == ["run.py", "run.py", "tally/invoice.py"]
    assert e["frames"][1]["line"] == line_of(RUN, "run-vendored")


def test_dirty_only_for_changes_to_tracked_files(app):
    (app / "notes.txt").write_text("untracked\n")
    run(app, "main")
    (app / "tally" / "invoice.py").write_text(INVOICE + "\n# edited\n")
    run(app, "main")
    clean, dirty = errors_of(app)
    assert clean["dirty"] is False and dirty["dirty"] is True
    assert clean["sha"] == dirty["sha"] == git(app, "rev-parse", "HEAD")
    assert clean["id"] != dirty["id"]


def test_a_file_changed_while_the_app_ran_logs_no_version(app):
    # The code that ran is the code loaded at the start: the version on disk now, the line and
    # its text may all be newer, so the hook names no version and nothing can be blamed.
    out = run(app, "late")
    assert out.returncode == 1 and "KeyError" in out.stderr
    [e] = errors_of(app)
    assert e["sha"] is None and e["frames"][-1]["file"] == "tally/invoice.py"
    line = (app / ".echtpy-log" / "errors.jsonl").read_text().splitlines()[0]
    assert errors.parse(line, 1)  # the line still loads


@pytest.mark.parametrize("python", PYTHONS)
def test_a_file_deleted_while_the_app_ran_logs_no_version_and_keeps_its_frame(app, python):
    # Dropping the gone file's frame would make the caller the innermost frame and blame its commit.
    out = run(app, "gone", python=python)
    assert out.returncode == 1 and "KeyError" in out.stderr
    [e] = errors_of(app)
    assert e["sha"] is None
    assert (e["frames"][-1]["file"], e["frames"][-1]["line"]) == ("tally/invoice.py", line_of(INVOICE, "rate"))
    line = (app / ".echtpy-log" / "errors.jsonl").read_text().splitlines()[0]
    assert errors.parse(line, 1)


def test_outside_a_git_repo_sha_is_null(tmp_path):
    plain = make_app(tmp_path / "plain", with_git=False)
    out = run(plain, "main")
    assert out.returncode == 1 and "KeyError" in out.stderr
    [e] = errors_of(plain)
    assert e["sha"] is None and e["dirty"] is False
    assert e["frames"][-1]["file"] == "tally/invoice.py"


def test_record_in_an_except_block_logs_and_the_app_continues(app):
    out = run(app, "caught")
    assert out.returncode == 0 and out.stdout == "handled, carrying on\n" and out.stderr == ""
    [e] = errors_of(app)
    assert e["type"] == "JSONDecodeError"
    assert e["frames"][-1] == {"file": "tally/invoice.py", "line": line_of(INVOICE, "parse"),
                               "function": "parse", "text": "return json.loads(text)  # mark:parse"}


def test_echtpy_log_moves_the_log(app, tmp_path):
    elsewhere = tmp_path / "logs" / "deep"
    run(app, "main", log=str(elsewhere))
    assert not (app / ".echtpy-log").exists()
    [e] = logged(elsewhere / "errors.jsonl")
    assert e["type"] == "KeyError"


def test_unwritable_log_does_not_break_the_app(app):
    # A directory below a regular file cannot be made, whoever runs the test.
    blocked = str(app / "run.py" / "logs")
    out = run(app, "main", log=blocked)
    assert out.returncode == 1 and "KeyError: 'JPY'" in out.stderr
    assert "echtpy" not in out.stderr.replace(str(app), "<app>").replace("echtpy_hook", "")
    out = run(app, "caught", log=blocked)
    assert out.returncode == 0 and out.stdout == "handled, carrying on\n" and out.stderr == ""


def test_two_processes_crashing_at_once_give_two_whole_lines(app):
    procs = [run(app, "big", wait=False) for _ in range(2)]
    # communicate, not wait: each 200 KB traceback would fill its stderr pipe and block.
    for p in procs:
        p.communicate()
    assert [p.returncode for p in procs] == [1, 1]
    errors = errors_of(app)
    assert len(errors) == 2 and errors[0]["id"] != errors[1]["id"]
    assert all(e["message"] == "x" * 200000 for e in errors)


@pytest.mark.parametrize("python", PYTHONS)
def test_uncaught_error_in_a_thread_is_logged(app, python):
    out = run(app, "thread", python=python)
    assert out.returncode == 0 and out.stdout == "main thread carries on\n"
    assert "KeyError: 'JPY'" in out.stderr
    [e] = errors_of(app)
    assert (e["type"], e["message"]) == ("KeyError", "'JPY'")
    assert e["frames"] == [{"file": "tally/invoice.py", "line": line_of(INVOICE, "rate"), "function": "rate",
                            "text": "return RATES[code]  # mark:rate"}]


@pytest.mark.parametrize("mode", ["interrupt", "exit"])
def test_interrupt_and_exit_are_not_app_errors(app, mode):
    out = run(app, mode)
    if mode == "exit":
        assert out.returncode == 3
    else:
        assert out.returncode != 0 and "KeyboardInterrupt" in out.stderr
    assert not (app / ".echtpy-log").exists()


def test_without_git_on_path_the_error_is_still_logged(app):
    out = run(app, "main", path=str(app / "no-such-dir"))
    assert out.returncode == 1 and "KeyError: 'JPY'" in out.stderr
    [e] = errors_of(app)
    assert e["sha"] is None and e["dirty"] is False
    assert e["frames"][-1]["file"] == "tally/invoice.py"


def test_an_exception_whose_str_raises_is_still_logged(app):
    out = run(app, "unprintable")
    assert out.returncode == 1 and "Unprintable" in out.stderr
    [e] = errors_of(app)
    assert (e["type"], e["message"]) == ("Unprintable", "<exception str() failed>")


def test_a_message_with_undecodable_bytes_loads(app):
    run(app, "surrogate")
    (line,) = (app / ".echtpy-log" / "errors.jsonl").read_text().splitlines()
    row = errors.parse(line, 1)
    # A lone surrogate cannot be stored as UTF-8, so it is kept as its escape.
    assert row["message"] == "unknown currency \\udcff"
    row["message"].encode("utf-8")


def test_hook_is_small_standard_library_only_and_valid_on_python_3_8():
    source = HOOK.decode()
    tree = ast.parse(source, feature_version=(3, 8))
    docstring_end = tree.body[0].end_lineno
    code = [line for line in source.splitlines()[docstring_end:]
            if line.strip() and not line.strip().startswith("#")]
    assert len(code) <= 51  # 20 for errors alone, before it kept log records
    imported = {a.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for a in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported and imported <= sys.stdlib_module_names


@pytest.mark.parametrize("change, line", [
    (lambda s: s.replace("import json\n\n", "import json\n", 1), line_of(INVOICE, "rate") - 1),  # a line removed above
    (lambda s: "\n\n" + s, line_of(INVOICE, "rate") + 2),                                        # lines added above
    (lambda s: s + "\n# edited\n", line_of(INVOICE, "rate")),                                    # a change below only
])
def test_dirty_tree_blames_only_the_line_that_ran(app, change, line):
    invoice = app / "tally" / "invoice.py"
    invoice.write_text(change(INVOICE))
    run(app, "main")
    [e] = errors_of(app)
    inner = e["frames"][-1]
    assert e["dirty"] is True and (inner["line"], inner["text"]) == (line, "return RATES[code]  # mark:rate")
    blamed = errors.blame(app, e["sha"], inner["file"], inner["line"], e["dirty"], inner["text"])
    # Moved, the number names another line at the sha (or none), so nothing is blamed.
    assert blamed == (git(app, "rev-parse", "HEAD") if line == line_of(INVOICE, "rate") else None)


@pytest.mark.parametrize("how", ["module", "pythonpath"])
def test_an_entry_point_in_a_subdirectory_runs_as_the_echtpy_block_says(app, how):
    # The block in AGENTS.md is what the coding agent follows, so it must name both ways.
    assert "`python -m package.module`" in init.BLOCK and "`PYTHONPATH=.`" in init.BLOCK
    (app / "tools").mkdir()
    (app / "tools" / "__init__.py").write_text("")
    (app / "tools" / "cli.py").write_text("import echtpy_hook\n\nraise ValueError('bad input')\n")
    env = {k: v for k, v in os.environ.items() if k not in ("ECHTPY_LOG", "PYTHONPATH")}
    if how == "module":
        cmd = [sys.executable, "-m", "tools.cli"]
    else:
        cmd, env["PYTHONPATH"] = [sys.executable, "tools/cli.py"], "."
    out = subprocess.run(cmd, cwd=app, env=env, capture_output=True, text=True)
    assert out.returncode == 1 and "ValueError: bad input" in out.stderr
    [e] = errors_of(app)
    assert e["frames"][-1] == {"file": "tools/cli.py", "line": 3, "function": "<module>",
                               "text": "raise ValueError('bad input')"}


# --- log records ----------------------------------------------------------------

LOGS_RUN = '''\
import logging
import os
import sys

if not os.environ.get("NO_HOOK"):
    import echtpy_hook
from tally import report

log = logging.getLogger("tally.run")


class Loud:
    def __str__(self):
        log.warning("str was called")
        return "loud"


def redact(record):
    record.msg, record.args = "token <redacted>", ()
    return True


def main(mode):
    if mode == "configured":
        logging.basicConfig(level=logging.INFO)
        report.start(3)
        report.warn("JPY")
        report.rate("JPY")
    elif mode == "bare":
        logging.getLogger("tally").warning("nobody configured logging")  # mark:last-resort
        logging.warning("x")  # mark:bare
        logging.info("not kept")
        logging.warning("%d", "x")  # mark:badargs
        print("carried on")
    elif mode == "filters":
        logging.basicConfig(level=logging.INFO)
        log.addFilter(lambda r: "secret" not in r.getMessage())
        logging.getLogger("tally.report").addFilter(redact)
        log.info("the secret is out")
        report.start(2)
    elif mode == "levels":
        logging.getLogger().setLevel(logging.DEBUG)
        handler = logging.StreamHandler()
        handler.setLevel(logging.WARNING)
        logging.getLogger().addHandler(handler)
        log.debug("d")
        log.info("i")
        log.warning("w")  # mark:levels-w
        log.error("e")
    elif mode == "two":
        log.addHandler(logging.StreamHandler(sys.stdout))
        log.addHandler(logging.StreamHandler())
        logging.basicConfig()
        log.warning("shown three times, kept once")  # mark:two
    elif mode == "queue":
        import queue
        from logging import handlers
        q = queue.Queue()
        listener = handlers.QueueListener(q, logging.StreamHandler())
        logging.getLogger().addHandler(handlers.QueueHandler(q))
        listener.start()
        log.warning("through the queue")  # mark:queue
        listener.stop()
    elif mode == "dict":
        logging.basicConfig()
        logging.getLogger("x").handle(logging.makeLogRecord({
            "name": "from.dict", "levelname": "ERROR", "levelno": logging.ERROR, "msg": "made from %s",
            "args": ("a dict",), "pathname": os.path.abspath(sys.argv[2]), "lineno": int(sys.argv[3]),
            "funcName": "start"}))
    elif mode == "exception":
        logging.basicConfig()
        try:
            report.rate("JPY")
        except KeyError:
            log.exception("pricing failed")
        print("carried on")
    elif mode == "loud":
        logging.basicConfig()
        log.warning("value: %s", Loud())
        print("carried on")
    elif mode == "order":
        logging.basicConfig()
        log.warning("one")
        try:
            report.rate("JPY")
        except KeyError:
            echtpy_hook.record(*sys.exc_info())
        log.warning("two")
    elif mode == "factory":
        logging.basicConfig()
        previous = logging.getLogRecordFactory()
        logging.setLogRecordFactory(lambda *a, **k: previous(*a, **k))
        log.warning("after a library set its own factory")
    elif mode == "library":
        logging.basicConfig()
        sys.path.insert(0, sys.argv[2])
        import outside
        outside.say()
    elif mode == "late":
        logging.basicConfig(level=logging.INFO)
        later = __import__("time").time() + 5  # as if the file were edited while the app runs
        os.utime("tally/report.py", (later, later))
        report.start(1)
        logging.info("from the entry point")  # mark:late-main
    elif mode == "nopath":
        logging.basicConfig()
        fields = {"name": "nopath", "levelno": logging.ERROR, "levelname": "ERROR", "msg": "no path"}
        logging.getLogger("nopath").handle(logging.makeLogRecord(fields))
        # The name logging itself gives a record when it cannot find the caller.
        logging.getLogger("nopath").handle(logging.makeLogRecord({**fields, "pathname": "(unknown file)"}))


main(sys.argv[1])
'''

REPORT = '''\
import logging

log = logging.getLogger(__name__)
RATES = {"USD": 1.0}


def start(n):
    log.debug("not kept at INFO")
    log.info("pricing %d items", n)  # mark:start


def warn(code):
    log.warning("no rate for %s", code)  # mark:warn


def rate(code):
    return RATES[code]
'''

OUTSIDE = '''\
import logging


def say():
    logging.getLogger("outside").warning("from a library")
'''

LOG_KEYS = ["id", "ts", "level", "logger", "message", "exc", "file", "line", "function", "text", "sha", "dirty",
            "launch", "pid", "seq"]


@pytest.fixture
def log_app(app):
    for rel, text in {"logs_run.py": LOGS_RUN, "tally/report.py": REPORT}.items():
        (app / rel).write_text(text)
    git(app, "add", "logs_run.py", "tally/report.py")
    git(app, "commit", "-q", "-m", "logging")
    return app


def run_logs(repo: Path, *args: str, python: str = sys.executable, hook: bool = True):
    env = {k: v for k, v in os.environ.items() if k not in ("ECHTPY_LOG", "PYTHONPATH", "NO_HOOK")}
    env.update(GIT_ENV, GIT_CEILING_DIRECTORIES=str(repo.parent))
    if not hook:
        env["NO_HOOK"] = "1"
    return subprocess.run([python, str(repo / "logs_run.py"), *args], cwd=repo, env=env, capture_output=True,
                          text=True)


def unchanged(repo: Path, *args: str, python: str = sys.executable):
    # The app's own output, byte for byte, is what it is without the hook.
    plain = run_logs(repo, *args, python=python, hook=False)
    assert not (repo / ".echtpy-log").exists()
    hooked = run_logs(repo, *args, python=python)
    assert (hooked.returncode, hooked.stdout, hooked.stderr) == (plain.returncode, plain.stdout, plain.stderr)
    return hooked


def logs_of(repo: Path) -> list[dict]:
    path = repo / ".echtpy-log" / "logs.jsonl"
    return logged(path) if path.exists() else []


def kept(repo: Path, *keys: str) -> list[tuple]:
    return [tuple(r[k] for k in keys) for r in logs_of(repo)]


@pytest.mark.parametrize("python", PYTHONS)
def test_log_records_carry_their_line_version_and_the_errors_launch(log_app, python):
    out = unchanged(log_app, "configured", python=python)
    assert out.returncode == 1 and "KeyError: 'JPY'" in out.stderr
    assert out.stderr.startswith("INFO:tally.report:pricing 3 items\nWARNING:tally.report:no rate for JPY\n")
    start, warn = logs_of(log_app)
    [e] = errors_of(log_app)
    assert list(e)[-6:] == ["launch", "pid", "seq", "sha", "dirty", "frames"]
    sha = git(log_app, "rev-parse", "HEAD")
    for r in (start, warn):
        assert list(r) == LOG_KEYS
        assert re.fullmatch(r"log_[0-9a-f]{16}", r["id"])
        assert datetime.fromisoformat(r["ts"]).utcoffset().total_seconds() == 0 and len(r["ts"]) == 29
        assert (r["sha"], r["dirty"], r["exc"]) == (sha, False, None)
        assert (r["launch"], r["pid"]) == (e["launch"], e["pid"])
    assert isinstance(e["pid"], int) and start["seq"] < warn["seq"] < e["seq"]
    assert {k: start[k] for k in LOG_KEYS[2:10]} == {
        "level": "INFO", "logger": "tally.report", "message": "pricing 3 items", "exc": None,
        "file": "tally/report.py", "line": line_of(REPORT, "start"), "function": "start",
        "text": 'log.info("pricing %d items", n)  # mark:start'}
    assert {k: warn[k] for k in LOG_KEYS[2:10]} == {
        "level": "WARNING", "logger": "tally.report", "message": "no rate for JPY", "exc": None,
        "file": "tally/report.py", "line": line_of(REPORT, "warn"), "function": "warn",
        "text": 'log.warning("no rate for %s", code)  # mark:warn'}


@pytest.mark.parametrize("python", PYTHONS)
def test_without_logging_configured_the_output_is_unchanged_and_what_shows_is_kept(log_app, python):
    out = unchanged(log_app, "bare", python=python)
    # Python's last-resort output and logging's own report of bad arguments are both still there.
    assert out.returncode == 0 and out.stdout == "carried on\n"
    assert out.stderr.startswith("nobody configured logging\nWARNING:root:x\n--- Logging error ---\n")
    assert kept(log_app, "logger", "level", "message", "file", "line", "function") == [
        ("tally", "WARNING", "nobody configured logging", "logs_run.py", line_of(LOGS_RUN, "last-resort"), "main"),
        ("root", "WARNING", "x", "logs_run.py", line_of(LOGS_RUN, "bare"), "main"),
        # The arguments do not fit the format: the record is kept with a placeholder.
        ("root", "WARNING", "<log message formatting failed>", "logs_run.py", line_of(LOGS_RUN, "badargs"), "main")]


def test_a_rejecting_filter_drops_the_record_and_a_redacting_one_is_kept_redacted(log_app):
    out = unchanged(log_app, "filters")
    assert out.stderr == "INFO:tally.report:token <redacted>\n"
    assert kept(log_app, "logger", "message", "line") == [
        ("tally.report", "token <redacted>", line_of(REPORT, "start"))]


def test_a_handler_level_above_the_loggers_keeps_only_what_it_emits(log_app):
    out = unchanged(log_app, "levels")
    assert out.stderr == "w\ne\n"
    assert kept(log_app, "level", "message", "line") == [
        ("WARNING", "w", line_of(LOGS_RUN, "levels-w")), ("ERROR", "e", line_of(LOGS_RUN, "levels-w") + 1)]


def test_a_record_three_handlers_emit_is_kept_once(log_app):
    out = unchanged(log_app, "two")
    assert out.stdout == "shown three times, kept once\n"
    assert out.stderr == "shown three times, kept once\nWARNING:tally.run:shown three times, kept once\n"
    assert kept(log_app, "message", "line") == [("shown three times, kept once", line_of(LOGS_RUN, "two"))]


@pytest.mark.parametrize("python", PYTHONS)
def test_a_queue_handler_keeps_the_record_once_where_its_listener_emits_it(log_app, python):
    out = unchanged(log_app, "queue", python=python)
    assert out.stderr == "through the queue\n"
    assert kept(log_app, "logger", "message", "file", "line", "function") == [
        ("tally.run", "through the queue", "logs_run.py", line_of(LOGS_RUN, "queue"), "main")]


def test_a_record_made_from_a_dict_keeps_the_dicts_fields(log_app):
    line = line_of(REPORT, "start")
    out = unchanged(log_app, "dict", "tally/report.py", str(line))
    assert out.stderr == "ERROR:from.dict:made from a dict\n"
    assert kept(log_app, "logger", "level", "message", "file", "line", "function", "text") == [
        ("from.dict", "ERROR", "made from a dict", "tally/report.py", line, "start",
         'log.info("pricing %d items", n)  # mark:start')]


def test_logger_exception_keeps_what_failed(log_app):
    out = unchanged(log_app, "exception")
    assert out.stdout == "carried on\n" and "KeyError: 'JPY'" in out.stderr
    assert kept(log_app, "level", "message", "exc") == [("ERROR", "pricing failed", "KeyError: 'JPY'")]


@pytest.mark.parametrize("python", PYTHONS)
def test_an_argument_whose_str_logs_does_not_recurse(log_app, python):
    out = unchanged(log_app, "loud", python=python)
    assert out.stdout == "carried on\n"
    assert out.stderr == "WARNING:tally.run:str was called\nWARNING:tally.run:value: loud\n"
    # The record its __str__ makes while the formatter runs is the app's own and is kept; the one
    # it makes again while the hook writes is neither kept nor shown.
    assert kept(log_app, "message") == [("str was called",), ("value: loud",)]


def test_seq_rises_across_logs_and_errors_in_one_process(log_app):
    out = run_logs(log_app, "order")
    assert out.returncode == 0
    one, two = logs_of(log_app)
    [e] = errors_of(log_app)
    assert (one["message"], two["message"]) == ("one", "two")
    assert one["pid"] == e["pid"] == two["pid"] and one["launch"] == e["launch"] == two["launch"]
    assert one["seq"] < e["seq"] < two["seq"]


def test_a_record_factory_set_after_the_hook_loses_nothing(log_app):
    unchanged(log_app, "factory")
    assert kept(log_app, "message") == [("after a library set its own factory",)]


@pytest.mark.parametrize("where", ["outside", ".venv/lib/site-packages"])
def test_a_record_made_outside_the_repo_names_no_line(log_app, tmp_path, where):
    lib = (tmp_path / where) if where == "outside" else (log_app / where)
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "outside.py").write_text(OUTSIDE)
    out = unchanged(log_app, "library", str(lib))
    assert (out.returncode, out.stderr) == (0, "WARNING:outside:from a library\n")
    [r] = logs_of(log_app)
    assert (r["logger"], r["message"]) == ("outside", "from a library")
    assert (r["file"], r["line"], r["function"], r["text"]) == (None, None, None, None)
    assert r["sha"] == git(log_app, "rev-parse", "HEAD")


def test_a_record_from_a_file_changed_after_start_logs_no_version(log_app):
    out = run_logs(log_app, "late")
    assert out.returncode == 0
    changed, unchanged_file = logs_of(log_app)
    assert (changed["file"], changed["sha"]) == ("tally/report.py", None)
    assert (unchanged_file["line"], unchanged_file["sha"]) == (
        line_of(LOGS_RUN, "late-main"), git(log_app, "rev-parse", "HEAD"))


def test_a_record_with_no_real_path_names_no_line(log_app):
    # A relative name that is no file is not a place in the repo, though relpath would put it there.
    out = run_logs(log_app, "nopath")
    assert out.returncode == 0
    records = logs_of(log_app)
    assert len(records) == 2
    for r in records:
        assert (r["file"], r["line"], r["function"], r["text"]) == (None, None, None, None)
        assert r["sha"] == git(log_app, "rev-parse", "HEAD")


def test_two_launches_have_two_launch_ids(log_app):
    run_logs(log_app, "bare")
    run_logs(log_app, "bare")
    records = logs_of(log_app)
    assert len(records) == 6
    assert len({r["launch"] for r in records[:3]}) == len({r["launch"] for r in records[3:]}) == 1
    assert records[0]["launch"] != records[3]["launch"]


# --- log records, one small app per case ------------------------------------------

CASE_HEAD = '''\
import os
if not os.environ.get("NO_HOOK"):
    import echtpy_hook
'''


def run_case(repo: Path, source: str, *args: str, python: str = sys.executable, hook: bool = True,
             log: str | None = None):
    # The app is case.py at the root, untracked: an untracked file does not make the tree dirty.
    (repo / "case.py").write_text(CASE_HEAD + source)
    env = {k: v for k, v in os.environ.items() if k not in ("ECHTPY_LOG", "PYTHONPATH", "NO_HOOK")}
    env.update(GIT_ENV, GIT_CEILING_DIRECTORIES=str(repo.parent))
    if not hook:
        env["NO_HOOK"] = "1"
    if log is not None:
        env["ECHTPY_LOG"] = log
    return subprocess.run([python, str(repo / "case.py"), *args], cwd=repo, env=env, capture_output=True,
                          text=True)


def case_unchanged(repo: Path, source: str, *args: str, python: str = sys.executable):
    # As unchanged(), for a case of its own.
    plain = run_case(repo, source, *args, python=python, hook=False)
    assert not (repo / ".echtpy-log").exists()
    hooked = run_case(repo, source, *args, python=python)
    assert (hooked.returncode, hooked.stdout, hooked.stderr) == (plain.returncode, plain.stdout, plain.stderr)
    return hooked


NEXT = '''\
import itertools
import logging

it = itertools.count(1)


class Next:
    def __str__(self):
        return str(next(it))


logging.warning("next %s", Next())
logging.warning("next %s", Next())
'''


@pytest.mark.parametrize("python", PYTHONS)
def test_an_argument_whose_str_has_a_side_effect_is_formatted_once(app, python):
    out = case_unchanged(app, NEXT, python=python)
    assert out.returncode == 0 and out.stderr == "WARNING:root:next 1\nWARNING:root:next 2\n"
    assert kept(app, "message") == [("next 1",), ("next 2",)]


MEMORY = '''\
import logging
import sys
from logging import handlers

log = logging.getLogger("app")
log.propagate = False
mem = handlers.MemoryHandler(capacity=10, target=logging.StreamHandler(sys.stdout), flushOnClose=False)
log.addHandler(mem)
if sys.argv[1] == "both":
    log.addHandler(logging.StreamHandler(sys.stdout))
for n in (1, 2, 3):
    log.warning("m%d", n)
if sys.argv[1] != "never":
    mem.flush()
'''


def test_a_memory_handler_keeps_each_record_once_when_its_target_emits_it(app):
    out = case_unchanged(app, MEMORY, "flush")
    assert out.stdout == "m1\nm2\nm3\n"
    assert kept(app, "message", "seq") == [("m1", 1), ("m2", 2), ("m3", 3)]


def test_a_memory_handler_beside_a_direct_handler_keeps_each_record_once(app):
    out = case_unchanged(app, MEMORY, "both")
    # Shown directly as each is logged, then again by the flush.
    assert out.stdout == "m1\nm2\nm3\nm1\nm2\nm3\n"
    assert kept(app, "message") == [("m1",), ("m2",), ("m3",)]


def test_a_record_left_in_a_memory_handlers_buffer_is_not_kept(app):
    out = case_unchanged(app, MEMORY, "never")
    assert (out.returncode, out.stdout, out.stderr) == (0, "", "")
    assert logs_of(app) == []


UNHASHABLE = '''\
import logging
import sys


class Record(logging.LogRecord):
    # __eq__ without __hash__ makes the record unhashable.
    def __eq__(self, other):
        return self is other


logging.setLogRecordFactory(Record)
log = logging.getLogger("app")
log.propagate = False
log.addHandler(logging.StreamHandler(sys.stdout))
log.addHandler(logging.StreamHandler())
log.warning("an unhashable record")
'''


def test_an_unhashable_record_subclass_is_kept_once(app):
    out = case_unchanged(app, UNHASHABLE)
    assert out.stdout == out.stderr == "an unhashable record\n"
    assert kept(app, "message") == [("an unhashable record",)]


REPLACING_FILTER = '''\
import logging
import sys


def redact(record):
    r = logging.makeLogRecord(record.__dict__)
    r.msg, r.args = "token <redacted>", ()
    return r


log = logging.getLogger("app")
log.propagate = False
for _ in range(int(sys.argv[1])):
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(redact)
    log.addHandler(handler)
log.warning("token %s", "s3cret")
'''


@pytest.mark.parametrize("python", PYTHONS)
@pytest.mark.parametrize("handlers", [1, 2])
def test_a_filter_that_returns_a_replacement_keeps_the_replacement_once(app, python, handlers):
    # Only Python 3.12 and later let a filter return a record to put in place of the one it got.
    new = subprocess.run([python, "-c", "import sys; print(sys.version_info >= (3, 12))"], capture_output=True,
                         text=True).stdout.strip()
    if new != "True":
        pytest.skip(f"{python} is older than 3.12")
    out = case_unchanged(app, REPLACING_FILTER, str(handlers), python=python)
    assert out.stdout == "token <redacted>\n" * handlers
    assert kept(app, "message") == [("token <redacted>",)]


QUEUED_REDACTION = '''\
import logging
import queue
import sys
from logging import handlers


class Sink(logging.Handler):
    # Prints the message itself and never runs a Formatter, so record.message is not refreshed.
    def emit(self, record):
        print("sink:", record.getMessage())


def redact(record):
    # Rewrites args as well as msg: a filter that rewrites only args leaves the same stale message.
    record.msg, record.args = "token %s", ("<redacted>",)
    return True


log = logging.getLogger("app")
log.propagate = False
sink = Sink()
sink.addFilter(redact)
if sys.argv[1] == "queue":
    q = queue.Queue()
    log.addHandler(handlers.QueueHandler(q))
    listener = handlers.QueueListener(q, sink)
    listener.start()
    log.warning("token %s", "s3cret")
    listener.stop()
else:
    # A QueueHandler beside a direct handler: its formatting leaves message on the original record.
    log.addHandler(handlers.QueueHandler(queue.Queue()))
    log.addHandler(sink)
    log.warning("token %s", "s3cret")
'''


@pytest.mark.parametrize("python", PYTHONS)
@pytest.mark.parametrize("mode", ["queue", "beside"])
def test_a_redaction_behind_a_queue_handler_is_kept_redacted(app, python, mode):
    # The QueueHandler formats the record first; the message it left must not be kept as this handler's.
    out = case_unchanged(app, QUEUED_REDACTION, mode, python=python)
    assert out.stdout == "sink: token <redacted>\n"
    assert kept(app, "message") == [("token <redacted>",)]


QUEUED_REPLACEMENT = '''\
import logging
import queue
import sys
from logging import handlers


class Sink(logging.Handler):
    def emit(self, record):
        print("sink:", record.getMessage())


def redact(record):
    # The copy carries the message the QueueHandler left, the very same string.
    r = logging.makeLogRecord(record.__dict__)
    r.msg, r.args = "token <redacted>", ()
    return r


log = logging.getLogger("app")
log.propagate = False
log.addHandler(handlers.QueueHandler(queue.Queue()))
handler = Sink() if sys.argv[1] == "sink" else logging.StreamHandler(sys.stdout)
handler.addFilter(redact)
log.addHandler(handler)
log.warning("token %s", "s3cret")
'''


@pytest.mark.parametrize("python", PYTHONS)
@pytest.mark.parametrize("mode", ["sink", "stream"])
def test_a_replacement_behind_a_queue_handler_is_kept_redacted(app, python, mode):
    # Only Python 3.12 and later let a filter return a record to put in place of the one it got.
    new = subprocess.run([python, "-c", "import sys; print(sys.version_info >= (3, 12))"], capture_output=True,
                         text=True).stdout.strip()
    if new != "True":
        pytest.skip(f"{python} is older than 3.12")
    out = case_unchanged(app, QUEUED_REPLACEMENT, mode, python=python)
    assert out.stdout == ("sink: " if mode == "sink" else "") + "token <redacted>\n"
    assert kept(app, "message") == [("token <redacted>",)]


INSPECTING_FILTER = '''\
import logging
import sys


class Sink(logging.Handler):
    # Prints the message itself and never runs a Formatter after the filter.
    def emit(self, record):
        print("sink:", record.getMessage())


def redact(record):
    # Formatting the record to look at it leaves the unredacted text in record.message.
    if "s3cret" in logging.Formatter().format(record):
        record.msg, record.args = "token %s", ("<redacted>",)
    return True


log = logging.getLogger("app")
log.propagate = False
sink = Sink()
sink.addFilter(redact)
log.addHandler(sink)
log.warning("token %s", "s3cret")
'''


@pytest.mark.parametrize("python", PYTHONS)
def test_a_filter_that_formats_the_record_before_redacting_it_is_kept_redacted(app, python):
    out = case_unchanged(app, INSPECTING_FILTER, python=python)
    assert out.stdout == "sink: token <redacted>\n"
    assert kept(app, "message") == [("token <redacted>",)]


IN_PLACE_MUTATING_FILTER = '''\
import logging
import sys


class Sink(logging.Handler):
    def emit(self, record):
        print("sink:", record.getMessage())


def redact(record):
    # Formatting via either Formatter() or the handler itself caches record.message, then dict args redact in place.
    fmt = sink.format(record) if sys.argv[1] == "handler" else logging.Formatter().format(record)
    if "s3cret" in fmt:
        record.args["token"] = "<redacted>"
    return True


log = logging.getLogger("app")
log.propagate = False
sink = Sink()
sink.addFilter(redact)
log.addHandler(sink)
log.warning("token %(token)s", {"token": "s3cret"})
'''


@pytest.mark.parametrize("python", PYTHONS)
@pytest.mark.parametrize("via", ["formatter", "handler"])
def test_a_filter_that_redacts_mutable_args_in_place_is_kept_redacted(app, python, via):
    out = case_unchanged(app, IN_PLACE_MUTATING_FILTER, via, python=python)
    assert out.stdout == "sink: token <redacted>\n"
    assert kept(app, "message") == [("token <redacted>",)]


FILTER_AND_STATEFUL_ARG = '''\
import itertools
import logging
import sys

it = itertools.count(1)


class Next:
    def __str__(self):
        return str(next(it))


log = logging.getLogger("app")
log.propagate = False
handler = logging.StreamHandler(sys.stdout)
handler.addFilter(lambda r: True)
log.addHandler(handler)
log.warning("next %s", Next())
log.warning("next %s", Next())
'''


@pytest.mark.parametrize("python", PYTHONS)
def test_a_handler_with_a_filter_formats_a_stateful_argument_only_once(app, python):
    out = case_unchanged(app, FILTER_AND_STATEFUL_ARG, python=python)
    assert out.stdout == "next 1\nnext 2\n"
    assert kept(app, "message") == [("next 1",), ("next 2",)]


THREADS = '''\
import logging
import threading

log = logging.getLogger("app")
log.propagate = False
log.addHandler(logging.StreamHandler())


def work(t):
    for n in range(50):
        log.warning("t%d n%d", t, n)


threads = [threading.Thread(target=work, args=(t,)) for t in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()
'''


def test_records_from_eight_threads_are_each_kept_once_with_seq_one_to_four_hundred(app):
    # The threads interleave differently on each run, so the output is not compared with a run without the hook.
    out = run_case(app, THREADS)
    assert out.returncode == 0 and len(out.stderr.splitlines()) == 400
    records = logs_of(app)
    assert sorted(r["message"] for r in records) == sorted(f"t{t} n{n}" for t in range(8) for n in range(50))
    assert sorted(r["seq"] for r in records) == list(range(1, 401))
    assert len({r["launch"] for r in records}) == 1 and len({r["pid"] for r in records}) == 1


FORK = '''\
import logging
import sys

logging.basicConfig()
log = logging.getLogger("app")
log.warning("parent")
child = os.fork()
if child == 0:
    log.warning("child")
    sys.stderr.flush()
    os._exit(0)
sys.exit(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]))
'''


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no os.fork here")
def test_a_forked_child_shares_the_launch_and_has_its_own_pid(app):
    out = run_case(app, FORK)
    assert (out.returncode, out.stderr) == (0, "WARNING:app:parent\nWARNING:app:child\n")
    parent, child = logs_of(app)
    assert (parent["message"], child["message"]) == ("parent", "child")
    assert parent["launch"] == child["launch"] and parent["pid"] != child["pid"]


LOUD_TWO = '''\
import logging
import sys

log = logging.getLogger("app")


class Loud:
    def __str__(self):
        log.warning("str was called")
        return "loud"


log.addHandler(logging.StreamHandler(sys.stdout))
log.addHandler(logging.StreamHandler())
log.warning("outer: %s", Loud())
'''


def test_an_argument_whose_str_logs_through_two_handlers_is_kept_once(app):
    out = case_unchanged(app, LOUD_TWO)
    assert out.returncode == 0 and "outer: loud" in out.stdout and "outer: loud" in out.stderr
    assert [m for (m,) in kept(app, "message")].count("outer: loud") == 1


LOUD_ERROR = '''\
import logging


class Loud(Exception):
    def __str__(self):
        logging.warning("str was called")
        return "loud"


raise Loud()
'''


def test_an_uncaught_error_whose_str_logs_prints_as_without_the_hook(app):
    # The hook's own str(exc) must add no log line.
    out = case_unchanged(app, LOUD_ERROR)
    assert out.returncode == 1 and "Loud: loud" in out.stderr
    [e] = errors_of(app)
    assert (e["type"], e["message"]) == ("Loud", "loud")


BROKEN_EMIT = '''\
import logging


class Broken(logging.Handler):
    def emit(self, record):
        raise RuntimeError("emit failed")


log = logging.getLogger("app")
log.addHandler(Broken())
log.warning("lost")
'''


def without_hook_frame(stderr: str) -> str:
    # The frame of echtpy_hook.py: its File line, and the source lines printed under it, if any.
    out, lines = [], iter(stderr.splitlines(keepends=True))
    for line in lines:
        if re.fullmatch(r'  File ".*echtpy_hook\.py", line \d+, in _handle\n', line):
            line = next(lines)
            while line.startswith("    "):
                line = next(lines)
        out.append(line)
    return "".join(out)


def test_a_handler_whose_emit_raises_fails_the_same_with_one_more_frame(app):
    plain = run_case(app, BROKEN_EMIT, hook=False)
    hooked = run_case(app, BROKEN_EMIT)
    assert hooked.returncode == plain.returncode == 1
    assert hooked.stderr.splitlines()[-1] == plain.stderr.splitlines()[-1] == "RuntimeError: emit failed"
    assert hooked.stderr != plain.stderr and without_hook_frame(hooked.stderr) == plain.stderr
    assert hooked.stdout == plain.stdout
    assert logs_of(app) == []


SHUTDOWN = '''\
import atexit
import logging

logging.basicConfig()
log = logging.getLogger("app")


class Late:
    def __del__(self, log=log):
        log.warning("from __del__")


late = Late()
atexit.register(lambda: log.warning("from atexit"))
'''


def test_logging_during_interpreter_shutdown_prints_as_without_the_hook(app):
    out = case_unchanged(app, SHUTDOWN)
    assert out.returncode == 0
    assert "from atexit" in out.stderr and "from __del__" in out.stderr
    assert "Exception ignored" not in out.stderr


LOGS_AND_PRINTS = '''\
import logging

logging.warning("logged")
print("carried on")
'''


def test_an_unwritable_log_does_not_change_an_app_that_logs(app):
    blocked = str(app / "run.py" / "logs")
    plain = run_case(app, LOGS_AND_PRINTS, hook=False)
    hooked = run_case(app, LOGS_AND_PRINTS, log=blocked)
    assert (hooked.returncode, hooked.stdout, hooked.stderr) == (0, "carried on\n", "WARNING:root:logged\n")
    assert (hooked.returncode, hooked.stdout, hooked.stderr) == (plain.returncode, plain.stdout, plain.stderr)
