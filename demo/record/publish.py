"""Copy one recording out of the container's /out folder into demo/, ready for echtpy ingest.

usage: python3 demo/record/publish.py OUT_DIR DEMO_DIR

The app's git history, its error log, its log records (logs.jsonl, when the app wrote any), the
staged client call (meetings/) and the tasks taken from it (tasks.jsonl) are copied as they are. So is every user and assistant record of each
transcript. Records of the other types are kept as an outline: their type, ids, time and working
directory, without their content. That content is Claude Code's own system prompt, its tool list
and a copy of each request, which are not this project's to republish and are most of the bytes.
echtpy reads only the outline of those records (to time each request and to bound each session),
so the store built from the published transcripts has the same rows as one built from the full
ones. recorded.json counts what was left out, and the meetings and tasks published. Log records,
meetings and tasks an older recording left in demo/ are removed first, so a recording without them
leaves none.
So are the recorded echtpy ask runs (.echtpy-log/asks/): their queries ran on the older recording's
store and cannot replay on this one, so the evaluation has to be recorded again.
"""
import collections
import json
import pathlib
import shutil
import sys

WHOLE = ("user", "assistant")
# What echtpy reads from a record of any other type.
OUTLINE = ("type", "uuid", "parentUuid", "timestamp", "sessionId", "bridgeSessionId", "isSidechain",
           "cwd", "gitBranch", "version", "entrypoint")
RECORDED_ROOT = "/work/tally"  # where session.sh builds the app inside the container


def publish(out: pathlib.Path, demo: pathlib.Path) -> dict:
    (demo / ".echtpy-log").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out / "app.bundle", demo / "app.bundle")
    shutil.copyfile(out / "errors.jsonl", demo / ".echtpy-log" / "errors.jsonl")
    logs = demo / ".echtpy-log" / "logs.jsonl"
    logs.unlink(missing_ok=True)
    if (out / "logs.jsonl").exists():
        shutil.copyfile(out / "logs.jsonl", logs)
    meetings, tasks = demo / ".echtpy-log" / "meetings", demo / ".echtpy-log" / "tasks.jsonl"
    if meetings.exists():
        shutil.rmtree(meetings)
    tasks.unlink(missing_ok=True)
    if (demo / ".echtpy-log" / "asks").exists():
        shutil.rmtree(demo / ".echtpy-log" / "asks")
    calls = sorted((out / "meetings").glob("*.json"))
    for src in calls:
        meetings.mkdir(exist_ok=True)
        shutil.copyfile(src, meetings / src.name)
    task_lines = 0
    if (out / "tasks.jsonl").exists():
        shutil.copyfile(out / "tasks.jsonl", tasks)
        task_lines = sum(1 for line in tasks.read_text(encoding="utf-8").splitlines() if line.strip())
    target = demo / "transcripts"
    if target.exists():
        shutil.rmtree(target)
    whole, outlined, size = collections.Counter(), collections.Counter(), collections.Counter()
    for src in sorted((out / "projects").rglob("*")):
        dst = target / src.relative_to(out / "projects")
        if src.name.endswith(".meta.json"):  # says which tool call started a subagent
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        elif src.suffix == ".jsonl":
            dst.parent.mkdir(parents=True, exist_ok=True)
            with src.open(encoding="utf-8") as f, dst.open("w", encoding="utf-8") as g:
                for line in f:
                    # Every line stays a line, so a line number means the same in both copies.
                    r = json.loads(line) if line.strip() else {}
                    kind = r.get("type", "?")
                    if kind in WHOLE:
                        whole[kind] += 1
                        published = line
                    else:
                        outlined[kind] += 1
                        published = json.dumps({k: r[k] for k in OUTLINE if k in r}) + "\n"
                    size["published"] += len(published.encode())
                    size["left_out"] += len(line.encode()) - len(published.encode())
                    g.write(published)
    recorded = {
        "recorded_root": RECORDED_ROOT,
        "claude_code": (out / "claude-version.txt").read_text().strip(),
        "meetings": len(calls),
        "tasks": task_lines,
        "transcript_records_whole": dict(sorted(whole.items())),
        "transcript_records_outlined": dict(sorted(outlined.items())),
        "transcript_bytes_published": size["published"],
        "transcript_bytes_left_out": size["left_out"],
    }
    (demo / "recorded.json").write_text(json.dumps(recorded, indent=2) + "\n")
    return recorded


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(json.dumps(publish(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])), indent=2))
