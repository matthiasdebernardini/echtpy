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
    if not app.exists() and not app.is_symlink():  # a broken link is refused below, not cloned onto
        subprocess.run(["git", "clone", "-q", str(demo / "app.bundle"), str(app)], check=True)
        # stderr, so the answer on stdout stays parseable with --json.
        print(f"echtpy: unpacked the demo's git history into {app}", file=sys.stderr)
    # Checked on every run, reads too: blame against the wrong tree gives wrong answers, and ingest
    # would rewrite the committed store from the wrong history.
    if not _is_bundle(app, demo / "app.bundle"):
        raise SystemExit(f"echtpy: {app} is not the demo's history from demo/app.bundle; "
                         "delete it and run echtpy demo again")
    return projects.resolve(repo=app, store=demo / ".echtpy", log=demo / ".echtpy-log",
                            transcripts=demo / "transcripts",
                            recorded_root=json.loads((demo / "recorded.json").read_text())["recorded_root"])


def _is_bundle(app: Path, bundle: Path) -> bool:
    """Whether app is its own full (non-shallow) git repo with HEAD at the bundle's HEAD, every
    bundle commit reachable, and no commit the bundle lacks.

    An empty or non-git directory would make git walk up to the echtpy clone around it; an older or
    shallow clone would answer from incomplete history. Ingest reads every ref, so a commit on any
    other branch inside app would go into the committed tables."""
    # -C, not cwd=: a plain file at app is refused by git instead of raising here.
    top = subprocess.run(["git", "-C", str(app), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode != 0 or Path(top.stdout.strip()) != app.resolve():
        return False
    shallow = subprocess.run(["git", "-C", str(app), "rev-parse", "--is-shallow-repository"],
                             capture_output=True, text=True)
    if shallow.returncode != 0 or shallow.stdout.strip() != "false":
        return False
    head = subprocess.run(["git", "-C", str(app), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    heads = subprocess.run(["git", "bundle", "list-heads", str(bundle)], capture_output=True, text=True).stdout
    lines = heads.splitlines()
    if f"{head} HEAD" not in lines:
        return False
    shas = [line.split()[0] for line in lines if line.split()]
    for sha in shas:
        if subprocess.run(["git", "-C", str(app), "cat-file", "-e", f"{sha}^{{commit}}"],
                          capture_output=True).returncode != 0:
            return False
    extra = subprocess.run(["git", "-C", str(app), "rev-list", "--all", "--not", *shas],
                           capture_output=True, text=True)
    return extra.returncode == 0 and extra.stdout.strip() == ""
