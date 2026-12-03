"""The committed demo: a small app recorded in a clean container, its raw sources and its store."""
import json
import subprocess
import sys
from pathlib import Path

from echtpy import project as projects
from echtpy.project import Project

NOT_A_CLONE = "echtpy: no demo here; run echtpy demo from a clone of echtpy, which has demo/app.bundle"


def project(cwd: Path) -> Project:
    """The demo as a project, unpacking its git history first so git blame works."""
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(NOT_A_CLONE)
    demo = Path(out.stdout.strip()) / "demo"
    bundle, recorded = demo / "app.bundle", demo / "recorded.json"
    if not (bundle.is_file() and recorded.is_file()):
        raise SystemExit(NOT_A_CLONE)
    app = demo / "app"
    if not app.exists():
        subprocess.run(["git", "clone", "-q", str(bundle), str(app)], check=True)
        # stderr, so the answer on stdout stays parseable with --json.
        print(f"echtpy: unpacked the demo's git history into {app}", file=sys.stderr)
    return projects.resolve(repo=app, store=demo / ".echtpy", log=demo / ".echtpy-log",
                            transcripts=demo / "transcripts",
                            recorded_root=json.loads(recorded.read_text())["recorded_root"])
