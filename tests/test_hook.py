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
    assert set(e) == {"id", "ts", "type", "message", "sha", "dirty", "frames"}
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
    assert "echtpy" not in out.stderr.replace("echtpy_hook", "")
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
    assert len(code) <= 20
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
    # The block in CLAUDE.md is what the coding agent follows, so it must name both ways.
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
