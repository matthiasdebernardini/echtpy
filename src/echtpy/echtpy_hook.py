"""echtpy's error hook: logs each error the app raises, for "echtpy why error".

Put "import echtpy_hook" at the app's entry point. Every uncaught error, in the main thread or any
other thread, is then appended to .echtpy-log/errors.jsonl (or $ECHTPY_LOG/errors.jsonl) as one
JSON line, and the traceback still prints as before. KeyboardInterrupt and SystemExit are not app
errors and are not logged. Where the app catches an error itself, call
echtpy_hook.record(*sys.exc_info()) in that handler; do the same in the function a multiprocessing
child runs, since multiprocessing prints a child's error itself and never calls the hook.

Standard library only, Python 3.8 and later. echtpy init copies this file to the
root of the repository; keep it there, since that is how it knows the repo. The import then needs
the root on sys.path: run the app from the root as "python -m package.module" (or a script at the
root), or set PYTHONPATH to the root for an entry script in a subdirectory.
"""
import datetime, json, os, subprocess, sys, threading, time, traceback

ROOT, STARTED = os.path.dirname(os.path.realpath(__file__)), time.time()


def _or(default, f, *a):
    try: return f(*a)
    except Exception: return default  # git not installed, a str() that raises, a log that cannot be written


# Empty output outside a repo; with --verify -q, also in a repo with no commits yet.
_git = lambda *a: _or("", lambda: subprocess.run(["git", "-C", ROOT, *a], capture_output=True, text=True).stdout.strip())


def _record(exc_type, exc, tb):
    # isfile drops "<string>" and frozen modules, which relpath would place inside ROOT. The line's
    # text lets echtpy check that the number still holds that line at the sha that ran.
    frames = [{"file": "/".join(p), "line": f.lineno, "function": f.name, "text": f.line or None} for f in traceback.extract_tb(tb)
              if os.path.isfile(f.filename) and not {"..", ".venv", "venv", "site-packages"}
              & set(p := os.path.relpath(os.path.realpath(f.filename), ROOT).split(os.sep))]
    entry = {"id": "err_" + os.urandom(5).hex(), "type": exc_type.__name__, "message": _or("<exception str() failed>", str, exc),
             "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
             # A file that changed (or went) after the app started is not the code that ran: the version on
             # disk, the line and its text may all be newer. No version is logged then, so no commit is blamed.
             "sha": None if any(_or(STARTED + 1, os.path.getmtime, os.path.join(ROOT, f["file"])) > STARTED for f in frames) else _git("rev-parse", "--verify", "-q", "HEAD") or None,
             "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")), "frames": frames}
    os.makedirs(log := os.environ.get("ECHTPY_LOG") or os.path.join(ROOT, ".echtpy-log"), exist_ok=True)
    # Unbuffered append: the line goes out in one write, so two crashing processes cannot interleave.
    with open(os.path.join(log, "errors.jsonl"), "ab", buffering=0) as out: out.write((json.dumps(entry) + "\n").encode())


# Appends one error, given as sys.exc_info() gives it. Never raises: a logging hook must never
# break the app it watches.
record = lambda exc_type, exc, tb: _or(None, _record, exc_type, exc, tb)
# KeyboardInterrupt and SystemExit end the app on purpose; only an Exception is the app's error.
_app_error = lambda t, e, tb: issubclass(t, Exception) and record(t, e, tb)
sys.excepthook = lambda *e, previous=sys.excepthook: (_app_error(*e), previous(*e))
# A thread's error arrives as one argument whose first three fields are what sys.exc_info() gives.
threading.excepthook = lambda a, previous=threading.excepthook: (_app_error(*a[:3]), previous(a))
