"""The committed demo: a small app recorded in a clean container, its raw sources and its store."""
import json
import subprocess
import sys
from pathlib import Path

from echtpy import project as projects
from echtpy.project import Project

NOT_A_CLONE = "echtpy: no demo here; run echtpy demo from a clone of echtpy, which has demo/app.bundle"
QUESTIONS = "questions.json"
APP = "demo-app"
# A bare "echtpy demo" opens with this: its answer starts with the word Error, which reads as echtpy failing.
INTRO = ("The demo app raised the error below. echtpy traces it back through the commit, the session "
         "and the prompt to the task and the client's sentence behind it.")


def directory(cwd: Path) -> Path:
    """The demo/ directory of the echtpy clone that holds cwd."""
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(NOT_A_CLONE)
    demo = Path(out.stdout.strip()) / "demo"
    if not ((demo / "app.bundle").is_file() and (demo / "recorded.json").is_file()):
        raise SystemExit(NOT_A_CLONE)
    return demo


def project(demo: Path) -> Project:
    """The demo as a project, unpacking its git history first so git blame works."""
    # Beside demo/, not inside it: demo/ then holds only what is published, which the gate reads.
    app = demo.parent / APP
    if not app.exists():
        subprocess.run(["git", "clone", "-q", str(demo / "app.bundle"), str(app)], check=True)
        # stderr, so the answer on stdout stays parseable with --json.
        print(f"echtpy: unpacked the demo's git history into {app}", file=sys.stderr)
    return projects.resolve(repo=app, store=demo / ".echtpy", log=demo / ".echtpy-log",
                            transcripts=demo / "transcripts",
                            recorded_root=json.loads((demo / "recorded.json").read_text())["recorded_root"])
