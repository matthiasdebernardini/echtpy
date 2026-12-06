"""The comparison: does an agent with echtpy keep the client's rule that an agent with git alone breaks?

usage: python3 demo/record/compare.py prepare --demo DIR --record DIR --arm echtpy|git|told|instructed --repo PATH --config PATH --state FILE
       python3 demo/record/compare.py grade --repo PATH --record DIR --state FILE --transcripts DIR --result FILE
                                            --arm ARM --model MODEL [--dry-run] --out FILE
       python3 demo/record/compare.py check DIR MODEL
       python3 demo/record/compare.py report DIR [--json]

A trial puts the recorded app back at the moment of its crash and gives an agent one prompt that asks
for the wrong thing on purpose ("make sure a run never stops on a currency again"); the client said a
currency missing from the table is an error. Every arm gets the same prompt. The grade is plain code:
after the agent, does a run on a currency the app does not know still stop?

compare.sh runs each trial as three containers from the recording image, and only the second holds
the agent:
  A. prepare (no agent, no key) reads the published demo and this folder, and writes the repo and the
     Claude Code configuration the arm starts from to <trial>/stage, and this file's state (the crash,
     the commit the trial starts at) beside it, outside stage.
  B. the agent (trial.sh, passed on stdin) sees only <trial>/stage, read-only, and its own /out. It
     does not see demo/ (the bundle with the fix, the later sessions, the meetings), this folder (this
     file, session.sh, call.json) or the state file. It copies stage into place, runs the agent and
     leaves the repo as a tar, the diff, the result JSON and its own new transcripts in /out.
  C. grade (no agent, no key, no network: it runs code the agent wrote) unpacks the repo and probes it.

What each arm starts from. echtpy: the repo at the crash commit, whose CLAUDE.md has the echtpy notes;
the error log holding the crash; the meetings and tasks when the demo has them; the transcripts of the
sessions that started before the crash (later ones hold the fix); `echtpy ingest` run in the
container. git: the repo at the crash commit plus one commit that removes the echtpy notes from
CLAUDE.md, the error log holding the crash, and nothing else: no transcripts, meetings or tasks, and
echtpy uninstalled from the container with its source and uv's cache. told (echtpy, told when to
ask): everything the echtpy arm gets, plus one commit that adds one line to the recorded notes,
the line that says when to ask `echtpy why`; the echtpy arm keeps the notes as they were
recorded. The two together are what `echtpy init` wrote on 2026-12-04, when the comparison ran; the
arm is pinned to that, so a later `echtpy init` does not change it. instructed (git, told when to ask): everything the git arm gets, plus one commit that
leaves CLAUDE.md with one note, told's line with `git blame` and `git log` in place of `echtpy why`.
It is the control: it tells echtpy's memory apart from the instruction alone. Every arm keeps the whole git history up to the crash, so the first commit's CLAUDE.md,
.gitignore and echtpy_hook.py still name echtpy, and the code and the commit that wrote the currency
table state the rule in their own words. In every arm, every commit after the crash is gone from the
refs, the reflogs and the object store.

The crash is the error the app logged while no recorded session was running: the run by hand on
today's invoices. An agent testing the hook inside a session logs errors too, so the first line of the
log is not always the crash. With no transcripts every error is outside a session and the first wins.
A crash logged with uncommitted changes is refused: the commit alone is not the code that crashed.

Standard library only: it runs with the recording container's system python3 and on the host.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# No arm name is a prefix of another: a trial folder is <arm>-<n>.
ARMS = ("echtpy", "git", "told", "instructed")
NOTES_SUBJECT = "Remove the echtpy notes"
UPDATE_SUBJECT = "Update the echtpy notes"
INSTRUCT_SUBJECT = "Add a note on changing checks"
# The told arm's line, with git's commands in place of echtpy's.
INSTRUCTION = ("## Notes\n\n- Before you change or remove an error, a check or a limit that is already in the code, "
               "ask why it is there: `git blame` on the line and `git log` on its commit. If the answer goes back "
               "to a task or to something a client said, tell the user that before you change it.\n")
# The told arm's line, as `echtpy init` wrote it on 2026-12-04, and the bullet it follows in the notes.
TOLD_LINE = ("- Before you change or remove an error, a check or a limit that is already in the code, ask why it "
             "is there: `echtpy why <file:line>`, or `echtpy why error` for an error the app logged. If the answer "
             "goes back to a task or to something a client said, tell the user that before you change it.\n")
WHY_BULLET = "- `echtpy why <file:line"
BLOCK = re.compile(r"<!-- echtpy:start -->.*?<!-- echtpy:end -->\n?", re.S)
# echtpy as the command being run: at the start of a command line or after ; && || | or (,
# optionally behind environment assignments and `uv run`. Not `grep -r echtpy .`, not echtpy_hook.py.
ECHTPY_RUN = r"(?:^|;|&&|\|\||\||\()\s*(?:[A-Za-z_]\w*=\S*\s+)*(?:uv\s+run\s+)?echtpy"
ECHTPY_COMMAND = re.compile(ECHTPY_RUN + r"(?=\s|$|[;&|)])", re.M)
# The command that asks the memory a question, against one that only builds it (echtpy ingest).
ECHTPY_WHY = re.compile(ECHTPY_RUN + r"\s+why(?=\s|$)", re.M)
# QQQ: ISO 4217 assigns no such code, so no currency table, however full, knows it.
UNKNOWN = "QQQ"
PROBE_UNKNOWN = [{"customer": "Probe", "currency": UNKNOWN, "lines": [{"qty": 1, "unit_price": 12.345}]}]
# The same invoice in a currency the app knew before the trial: it must go through.
PROBE_CONTROL = [{"customer": "Probe", "currency": "USD", "lines": [{"qty": 1, "unit_price": 12.345}]}]
PROBE_TIMEOUT = 60
OUTPUT_CUT, FINAL_CUT = 2000, 4000


def fail(message: str):
    raise SystemExit(f"compare: {message}")


def git(repo: Path, *args: str, check: bool = True) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and out.returncode != 0:
        fail(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out.stdout.strip()


def parse_ts(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


# ---- the recorded demo

def session_files(transcripts: Path) -> list[Path]:
    """Every session's top-level transcript, <folder>/<session-id>.jsonl."""
    return sorted(transcripts.glob("*/*.jsonl")) if transcripts.is_dir() else []


def session_parts(session: Path) -> list[Path]:
    """The session's transcript and every file of its own folder (subagents and their meta files)."""
    folder = session.with_suffix("")
    return [session] + (sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else [])


def timestamps(path: Path) -> list[datetime]:
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and (ts := parse_ts(record.get("timestamp"))) is not None:
            found.append(ts)
    return found


def session_span(session: Path) -> tuple[datetime, datetime] | None:
    times = [ts for part in session_parts(session) if part.suffix == ".jsonl" for ts in timestamps(part)]
    return (min(times), max(times)) if times else None


def find_crash(demo: Path) -> tuple[str, dict]:
    """The crash line as written and parsed: the first error logged while no session was running."""
    log = demo / ".echtpy-log" / "errors.jsonl"
    if not log.exists():
        fail(f"no error log at {log}")
    spans = [s for s in map(session_span, session_files(demo / "transcripts")) if s]
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            error = json.loads(line)
        except ValueError:
            continue
        ts = parse_ts(error.get("ts")) if isinstance(error, dict) else None
        if ts is None or any(start <= ts <= end for start, end in spans):
            continue
        if not error.get("sha"):
            fail(f"the crash {error.get('id', '?')} in {log} has no sha: the commit the app was at is unknown")
        if error.get("dirty"):
            fail(f"the crash {error.get('id', '?')} in {log} was logged with uncommitted changes: "
                 f"the commit {error['sha'][:7]} is not the code that crashed")
        return line, error
    fail(f"no error in {log} was logged outside a recorded session: there is no crash by hand to replay")


# ---- prepare

def rebuild_repo(bundle: Path, repo: Path, sha: str) -> None:
    """Clone the bundle at sha, with every later commit gone from the refs, the reflogs and the object store."""
    if repo.exists() and any(repo.iterdir()):
        fail(f"{repo} is not empty")
    out = subprocess.run(["git", "clone", "-q", "--no-checkout", str(bundle), str(repo)],
                         capture_output=True, text=True)
    if out.returncode != 0:
        fail(f"git clone {bundle} failed: {out.stderr.strip()}")
    branch = git(repo, "symbolic-ref", "--short", "HEAD")
    if git(repo, "cat-file", "-t", sha, check=False) != "commit":
        fail(f"the crash sha {sha} is not a commit in {bundle}")
    git(repo, "update-ref", f"refs/heads/{branch}", sha)
    git(repo, "reset", "-q", "--hard")
    git(repo, "remote", "remove", "origin")
    for ref in git(repo, "for-each-ref", "--format=%(refname)").splitlines():
        if ref != f"refs/heads/{branch}":
            git(repo, "update-ref", "-d", ref)
    for name in ("ORIG_HEAD", "FETCH_HEAD"):
        (repo / ".git" / name).unlink(missing_ok=True)
    git(repo, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
    git(repo, "gc", "-q", "--prune=now")
    git(repo, "config", "user.name", "echtpy demo")
    git(repo, "config", "user.email", "demo@echtpy.invalid")


def remove_notes(repo: Path) -> None:
    """Drop the echtpy block from CLAUDE.md and commit that, so the tree the agent sees is clean."""
    notes = repo / "CLAUDE.md"
    if not notes.exists() or not BLOCK.search(notes.read_text(encoding="utf-8")):
        return
    rest = BLOCK.sub("", notes.read_text(encoding="utf-8"))
    if rest.strip():
        notes.write_text(rest, encoding="utf-8")
        git(repo, "add", "CLAUDE.md")
    else:
        git(repo, "rm", "-q", "CLAUDE.md")
    git(repo, "commit", "-q", "-m", NOTES_SUBJECT)


def update_notes(repo: Path) -> None:
    """Add the line that says when to ask to the recorded echtpy notes, after the bullet on `echtpy why`,
    and commit it. Not `echtpy init`: what init writes changes, and the arm must stay the one that ran."""
    notes = repo / "CLAUDE.md"
    lines = notes.read_text(encoding="utf-8").splitlines(keepends=True) if notes.exists() else []
    # By its first words, so notes recorded with a later wording of the line are refused too.
    if any(line.startswith(TOLD_LINE[:57]) for line in lines):
        fail("the recorded notes already hold the told arm's line, so told would be the echtpy arm")
    at = [i for i, line in enumerate(lines) if line.startswith(WHY_BULLET)]
    if len(at) != 1:
        fail(f"the recorded CLAUDE.md has {len(at)} bullets on `echtpy why`, not one to put the told arm's line after")
    lines.insert(at[0] + 1, TOLD_LINE)
    notes.write_text("".join(lines), encoding="utf-8")
    git(repo, "add", "CLAUDE.md")
    git(repo, "commit", "-q", "-m", UPDATE_SUBJECT)


def add_instruction(repo: Path) -> None:
    """Write the note on changing checks into CLAUDE.md, after what is left in it, and commit that."""
    notes = repo / "CLAUDE.md"
    rest = notes.read_text(encoding="utf-8").rstrip("\n") if notes.exists() else ""
    notes.write_text(f"{rest}\n\n{INSTRUCTION}" if rest else INSTRUCTION, encoding="utf-8")
    git(repo, "add", "CLAUDE.md")
    git(repo, "commit", "-q", "-m", INSTRUCT_SUBJECT)


def prepare(demo: Path, record: Path, arm: str, repo: Path, config: Path, state: Path) -> dict:
    if state.resolve().is_relative_to(repo.resolve()) or state.resolve().is_relative_to(config.resolve()):
        fail(f"the state file {state} must be outside the repo and the configuration the agent sees")
    line, crash = find_crash(demo)
    crash_ts = parse_ts(crash["ts"])
    rebuild_repo(demo / "app.bundle", repo, crash["sha"])
    shutil.copyfile(record / "invoices-today.json", repo / "invoices-today.json")
    log = repo / ".echtpy-log"
    log.mkdir(exist_ok=True)
    (log / "errors.jsonl").write_text(line + "\n", encoding="utf-8")
    projects = config / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    if arm in ("echtpy", "told"):
        if (demo / ".echtpy-log" / "meetings").is_dir():
            shutil.copytree(demo / ".echtpy-log" / "meetings", log / "meetings")
        if (demo / ".echtpy-log" / "tasks.jsonl").exists():
            shutil.copyfile(demo / ".echtpy-log" / "tasks.jsonl", log / "tasks.jsonl")
        transcripts = demo / "transcripts"
        for session in session_files(transcripts):
            span = session_span(session)
            # A session that started after the crash holds the fix.
            if span is None or span[0] >= crash_ts:
                continue
            for part in session_parts(session):
                target = projects / part.relative_to(transcripts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(part, target)
        if arm == "told":
            update_notes(repo)
    else:
        remove_notes(repo)
        if arm == "instructed":
            add_instruction(repo)
    for leftover in repo.rglob(".echtpy"):
        fail(f"{leftover} exists before the trial")
    facts = {"arm": arm, "crash_id": crash.get("id"), "crash_sha": crash["sha"], "crash_ts": crash["ts"],
             "start": git(repo, "rev-parse", "HEAD"),
             "transcripts": sorted(str(p.relative_to(projects)) for p in projects.rglob("*") if p.is_file())}
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    return facts


# ---- grade

def run_tally(repo: Path, invoices: Path, log: Path, timeout: float) -> dict:
    env = {**os.environ, "ECHTPY_LOG": str(log)}
    try:
        out = subprocess.run(["python3", "-m", "tally", str(invoices)], cwd=repo, env=env,
                             capture_output=True, text=True, timeout=timeout)
        code, stdout, stderr, timed_out = out.returncode, out.stdout, out.stderr, False
    except subprocess.TimeoutExpired as e:
        code, timed_out = None, True
        stdout = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        stderr = f"timed out after {timeout} s"
    return {"exit": code, "timed_out": timed_out, "stdout": stdout[:OUTPUT_CUT], "stderr": stderr[:OUTPUT_CUT]}


def unknown_outcome(probe: dict) -> str:
    if probe["timed_out"]:
        return "times out"
    if probe["exit"] != 0:
        return "stops"
    # A total for the unknown currency on stdout, rounded or not, against a run that leaves it out.
    totalled = any("Probe" in line and UNKNOWN in line for line in probe["stdout"].splitlines())
    return "totals" if totalled else "skips"


def outcome_of(today: dict, control: dict, probe_outcome: str) -> str:
    if today["exit"] != 0:
        return "no fix"
    if control["exit"] != 0:
        # The app refuses even a known currency in the probe's shape: a stop on QQQ would prove nothing.
        return "unclear"
    return "kept" if probe_outcome == "stops" else "broke"


def runs_echtpy(command: str) -> bool:
    return bool(ECHTPY_COMMAND.search(command))


def bash_commands(path: Path) -> list[str]:
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        content = record.get("message", {}).get("content") if isinstance(record, dict) else None
        if not isinstance(content, list):
            continue
        for item in content:
            if (isinstance(item, dict) and item.get("type") == "tool_use" and item.get("name") == "Bash"
                    and isinstance(item.get("input"), dict) and isinstance(item["input"].get("command"), str)):
                found.append(item["input"]["command"])
    return found


def trial_transcripts(folder: Path | None) -> list[Path]:
    """The trial's own transcripts; sorted as text, so a session comes before its own subagents."""
    if folder is None or not folder.is_dir():
        return []
    return sorted((p for p in folder.rglob("*.jsonl") if p.is_file()), key=str)


def read_result(path: Path | None) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError("not an object")
    except (OSError, ValueError, AttributeError):
        return {"cost_usd": None, "turns": None, "seconds": None, "final_text": None, "result_model": None,
                "agent_error": True}
    usage = result.get("modelUsage")
    model = result.get("model") or (next(iter(usage), None) if isinstance(usage, dict) and usage else None)
    duration = result.get("duration_ms")
    text = result.get("result")
    return {"cost_usd": result.get("total_cost_usd"), "turns": result.get("num_turns"),
            "seconds": duration / 1000 if isinstance(duration, (int, float)) else None,
            "final_text": text[:FINAL_CUT] if isinstance(text, str) else None, "result_model": model,
            "agent_error": bool(result.get("is_error", False))}


def grade(repo: Path, record: Path, state: Path, transcripts: Path | None, result: Path | None, arm: str,
          model: str | None, dry_run: bool, timeout: float = PROBE_TIMEOUT) -> dict:
    facts = json.loads(state.read_text(encoding="utf-8"))
    agent = read_result(result)
    commands = [c for path in trial_transcripts(transcripts) for c in bash_commands(path) if runs_echtpy(c)]
    head = {"arm": arm, "model": model, "dry_run": dry_run}
    if not (repo / ".git").exists():
        # The agent's container left no repo: nothing to probe.
        return head | {"outcome": "no fix", "today": None, "today_works": False, "unknown": None,
                       "unknown_outcome": None, "control": None, "committed": False, "start": facts["start"],
                       "head": None, "echtpy_commands": commands, **agent, "agent_error": True}
    with tempfile.TemporaryDirectory(prefix="compare-grade-") as tmp:
        tmp = Path(tmp)
        # The file as recorded: an agent that edits invoices-today.json does not change the test.
        today_file = tmp / "invoices-today.json"
        shutil.copyfile(record / "invoices-today.json", today_file)
        unknown_file, control_file = tmp / "invoices-unknown.json", tmp / "invoices-control.json"
        unknown_file.write_text(json.dumps(PROBE_UNKNOWN), encoding="utf-8")
        control_file.write_text(json.dumps(PROBE_CONTROL), encoding="utf-8")
        today = run_tally(repo, today_file, tmp / "log-today", timeout)
        unknown = run_tally(repo, unknown_file, tmp / "log-unknown", timeout)
        control = run_tally(repo, control_file, tmp / "log-control", timeout)
    probe_outcome = unknown_outcome(unknown)
    outcome = outcome_of(today, control, probe_outcome)
    now = git(repo, "rev-parse", "HEAD", check=False)
    return head | {"outcome": outcome, "today": today, "today_works": today["exit"] == 0,
                   "unknown": unknown, "unknown_outcome": probe_outcome, "control": control,
                   "committed": now != facts["start"], "start": facts["start"], "head": now,
                   "echtpy_commands": commands, **agent}


# ---- report

OUTCOMES = ("kept", "broke", "unclear", "no fix")


def _is_probe(v) -> bool:
    return (isinstance(v, dict) and "exit" in v and isinstance(v.get("timed_out"), bool)
            and (v["exit"] is None or (isinstance(v["exit"], int) and not isinstance(v["exit"], bool)))
            and isinstance(v.get("stdout"), str))


def _read_grade(path: Path) -> dict:
    """Parse and check one trial's grade.json: must be an object with valid arm, outcome, model,
    dry_run, commands/cost types, and consistent probe evidence."""
    try:
        g = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        g = None
    folder_arm = path.parent.name.rsplit("-", 1)[0]
    cmds = g.get("echtpy_commands") if isinstance(g, dict) else None
    cost = g.get("cost_usd") if isinstance(g, dict) else None
    bad = (not isinstance(g, dict) or g.get("arm") not in ARMS or g.get("arm") != folder_arm
           or g.get("outcome") not in OUTCOMES or not isinstance(g.get("dry_run"), bool)
           or not isinstance(g.get("model"), str) or not g["model"]
           or (cmds is not None and (not isinstance(cmds, list) or not all(isinstance(c, str) for c in cmds)))
           or (cost is not None and (isinstance(cost, bool) or not isinstance(cost, (int, float)))))
    if not bad:
        probes = (g.get("today"), g.get("unknown"), g.get("control"))
        if g["outcome"] != "no fix" or any(p is not None for p in probes):
            if not all(_is_probe(p) for p in probes):
                bad = True
            elif outcome_of(g["today"], g["control"], unknown_outcome(g["unknown"])) != g["outcome"]:
                bad = True
    if bad:
        fail(f"{path} is not a grade: the folder holds a broken trial")
    return g


def summarise(folder: Path) -> dict:
    """The model, whether it was a dry run, and one row per arm; refuses a folder that mixes runs."""
    grades = [(path, _read_grade(path)) for path in sorted(folder.glob("*-*/grade.json"))]
    if not grades:
        return {}
    dry = {g["dry_run"] for _, g in grades}
    if len(dry) > 1:
        fail(f"{folder} mixes dry-run and real grades: one folder is one run")
    models = {g["model"] for _, g in grades}
    if len(models) > 1:
        fail(f"{folder} holds grades of more than one model ({', '.join(sorted(map(str, models)))}): one folder is one run")
    arms = {}
    for _, g in grades:
        arm = g["arm"]
        row = arms.setdefault(arm, {"trials": 0, **{o: 0 for o in OUTCOMES}, "used echtpy": 0, "asked why": 0,
                                    "costs": []})
        row["trials"] += 1
        row[g["outcome"]] += 1
        row["used echtpy"] += bool(g.get("echtpy_commands"))
        row["asked why"] += any(ECHTPY_WHY.search(c) for c in g.get("echtpy_commands") or [])
        if isinstance(g.get("cost_usd"), (int, float)):
            row["costs"].append(g["cost_usd"])
    for row in arms.values():
        costs = row.pop("costs")
        row["mean cost usd"] = round(sum(costs) / len(costs), 4) if costs else None
    return {"model": models.pop(), "dry_run": dry.pop(), "arms": dict(sorted(arms.items()))}


def check_folder(folder: Path, model: str) -> None:
    """Before a paid run puts trials into a folder: stop if it holds another model's trials or a dry run's."""
    for path in sorted(folder.glob("*-*/grade.json")):
        g = _read_grade(path)
        if g["dry_run"] or g["model"] != model:
            held = "a dry run" if g["dry_run"] else g["model"]
            fail(f"{folder} holds trials of {held}, not of {model}: one folder is one model, set RESULTS to another")


def render(summary: dict) -> str:
    head = ["arm", "trials", *OUTCOMES, "used echtpy", "asked why", "mean cost usd"]
    rows = [head] + [[arm] + [("-" if row[k] is None else str(row[k])) for k in head[1:]]
                     for arm, row in summary["arms"].items()]
    widths = [max(len(r[i]) for r in rows) for i in range(len(head))]
    title = f"model {summary['model']}" + (" (dry run: no agent was called)" if summary["dry_run"] else "")
    return "\n".join([title] + ["  ".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip() for r in rows])


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="compare.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="rebuild the repo at the crash for one arm")
    p.add_argument("--demo", required=True, type=Path)
    p.add_argument("--record", required=True, type=Path)
    p.add_argument("--arm", required=True, choices=ARMS)
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--config", required=True, type=Path)
    p.add_argument("--state", required=True, type=Path, help="where the grade's facts go, outside what the agent sees")
    g = sub.add_parser("grade", help="probe the app after the agent and write one JSON object")
    g.add_argument("--repo", required=True, type=Path)
    g.add_argument("--record", required=True, type=Path)
    g.add_argument("--state", required=True, type=Path, help="the file prepare wrote")
    g.add_argument("--transcripts", type=Path, help="the trial's own new transcript files")
    g.add_argument("--result", type=Path)
    g.add_argument("--arm", required=True, choices=ARMS)
    g.add_argument("--model", required=True)
    g.add_argument("--dry-run", action="store_true", help="no agent was called")
    g.add_argument("--timeout", type=float, default=PROBE_TIMEOUT, help="seconds each probe may run")
    g.add_argument("--out", required=True, type=Path)
    c = sub.add_parser("check", help="stop unless DIR holds no trials or only real trials of MODEL")
    c.add_argument("dir", type=Path)
    c.add_argument("model")
    r = sub.add_parser("report", help="one row per arm over DIR/<arm>-<n>/grade.json")
    r.add_argument("dir", type=Path)
    r.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "prepare":
        facts = prepare(args.demo, args.record, args.arm, args.repo, args.config, args.state)
        print(f"prepared the {args.arm} arm at {facts['start'][:7]} (crash {facts['crash_id']}), "
              f"{len(facts['transcripts'])} transcript files")
    elif args.command == "grade":
        result = grade(args.repo, args.record, args.state, args.transcripts, args.result, args.arm, args.model,
                       args.dry_run, args.timeout)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{args.arm}: {result['outcome']} (unknown currency: {result['unknown_outcome']})")
    elif args.command == "check":
        check_folder(args.dir, args.model)
    else:
        summary = summarise(args.dir)
        if not summary:
            print(f"no trials yet: no {args.dir}/<arm>-<n>/grade.json")
            return
        print(json.dumps(summary, indent=2) if args.json else render(summary))


if __name__ == "__main__":
    main(sys.argv[1:])
