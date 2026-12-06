"""The echtpy command line. Parsing and printing only; the work is in the modules."""
import argparse
import json
import sys
from pathlib import Path

from echtpy import ask, demo, evaluate, ingest, init, meetings, project, why

GLOBAL_OPTIONS = ("repo", "store", "log", "transcripts", "recorded_root")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="echtpy",
        description="A local memory for building apps with Claude Code.")
    p.add_argument("--repo", metavar="DIR", help="git work tree (default: the one containing the current directory)")
    p.add_argument("--store", metavar="DIR", help="tables and links (default: <repo>/.echtpy)")
    p.add_argument("--log", metavar="DIR", help="the app's errors and log records, and the run log (default: <repo>/.echtpy-log)")
    p.add_argument("--transcripts", metavar="DIR",
                   help="Claude Code projects directory (default: $CLAUDE_CONFIG_DIR/projects or ~/.claude/projects)")
    p.add_argument("--recorded-root", metavar="PATH",
                   help="absolute path the repo had when the transcripts were recorded (default: the repo's real path)")
    sub = p.add_subparsers(dest="command", required=True, metavar="<command>")
    ing = sub.add_parser("ingest", help="rebuild tables and links from transcripts, git and the app's errors and log records")
    ing.add_argument("--json", action="store_true", help="print the summary as one JSON object")
    w = sub.add_parser("why", help="walk from a line, commit, error, log record or text back to the session and "
                                   "its prompts")
    w.add_argument("target", help='file:line, a commit hash or prefix, err_<id> or "error", log_<id> or "log", '
                                  'task_<id>, or text')
    w.add_argument("--json", action="store_true", help="print the whole answer as one JSON object")
    w.add_argument("--sql", action="store_true", help="answer from the Parquet tables alone, without the links file")
    w.add_argument("--show-query", action="store_true", help="print the queries and parameters behind the answer")
    w.add_argument("--history", action="store_true",
                   help="for file:line, also walk the line's earlier versions and the prompts behind each")
    a = sub.add_parser("ask", help="answer a question about the project's history with a model and read-only tools")
    a.add_argument("question", help="the question, in quotes")
    a.add_argument("--toolset", choices=list(ask.TOOLSETS), default="graph-first",
                   help="the tools the model gets (default: graph-first)")
    a.add_argument("--model", default=ask.MODEL, metavar="ID", help=f"model id (default: {ask.MODEL})")
    a.add_argument("--json", action="store_true", help="print the result as one JSON object")
    e = sub.add_parser("eval", help="compare the toolsets of ask on questions with known answers, "
                                    "from the recorded runs (or new ones with --live)")
    e.add_argument("questions", nargs="?", type=Path, metavar="QUESTIONS",
                   help=f"a JSON list of questions (default under echtpy demo: demo/{demo.QUESTIONS})")
    e.add_argument("--live", action="store_true", help="run every question on both toolsets first (needs a key)")
    e.add_argument("--model", default=ask.MODEL, metavar="ID", help=f"model id for --live (default: {ask.MODEL})")
    e.add_argument("--max-usd", type=float, default=10, metavar="N",
                   help="with --live, stop once the estimated dollars spent pass N (default: 10)")
    e.add_argument("--json", action="store_true", help="print the numbers as one JSON object")
    sub.add_parser("init", help="write the echtpy block into AGENTS.md (imported from CLAUDE.md), and git-ignore the memory")
    # No option prefix that anyone types, so REMAINDER also takes options that come first
    # ("demo --log x ingest"), and the inner parse can refuse them.
    d = sub.add_parser("demo", prefix_chars="+", add_help=False,
                       help="run an echtpy command other than gate, init or add against the committed demo "
                            "(default: why error)")
    d.add_argument("rest", nargs=argparse.REMAINDER, metavar="COMMAND ...", help="the echtpy command to run")
    g = sub.add_parser("gate", help="fail when files hold secrets or private data")
    g.add_argument("paths", nargs="+", type=Path, metavar="PATH", help="files or directories to scan")
    g.add_argument("--allow-email", action="append", default=[], metavar="PATTERN",
                   help="an email address pattern that may appear")
    g.add_argument("--secret-env", action="append", metavar="NAME",
                   help="an environment variable whose value must not appear (default: ANTHROPIC_API_KEY)")
    g.add_argument("--words", type=Path, metavar="FILE", help="a file of private words, one per line, that must not appear")
    # A nested command's --json is SUPPRESSed unless given, so it never resets the outer one.
    m = sub.add_parser("meetings", help="list the meeting transcripts of this project, or add or show one")
    m.add_argument("--json", action="store_true", help="print the list as one JSON object")
    m_sub = m.add_subparsers(dest="meetings_command", metavar="<add|show>")
    m_add = m_sub.add_parser("add", help="keep a Superwhisper transcript (its --transcript --json output)")
    m_add.add_argument("file", type=Path, metavar="FILE", help="the transcript as a JSON file")
    m_show = m_sub.add_parser("show", help="print every turn of one meeting with its segment id")
    m_show.add_argument("meeting", metavar="ID_OR_PREFIX", help="a meeting id or the start of one")
    m_show.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print it as one JSON object")
    t = sub.add_parser("tasks", help="list tasks with the sentence each came from, the prompts that name it "
                                     "and the commits made for it, or add one")
    t.add_argument("--json", action="store_true", help="print the list as one JSON object")
    t_sub = t.add_subparsers(dest="tasks_command", metavar="<add>")
    t_add = t_sub.add_parser("add", help="make a task from one sentence of a meeting")
    t_add.add_argument("--from", dest="segment", required=True, metavar="SEGMENT_ID",
                       help="the segment id, as echtpy meetings show prints it")
    t_add.add_argument("title", help="the task's title, in quotes")
    return p


def print_summary(summary: dict) -> None:
    width = max(len(t) for t in summary["tables"])
    for t, n in summary["tables"].items():
        print(f"{t:<{width}}  {n:>8}")
    print("nodes: " + (", ".join(f"{k}={v}" for k, v in summary["nodes"].items()) or "none"))
    print("relationships: " + (", ".join(f"{k}={v}" for k, v in summary["relationships"].items()) or "none"))
    print("seconds: " + ", ".join(f"{k}={v:.2f}" for k, v in summary["seconds"].items()))


def need_store(proj: project.Project) -> None:
    if not (proj.links.is_file() and (proj.tables / "sessions.parquet").is_file()):
        raise SystemExit(f"echtpy: no store at {proj.store}; run echtpy ingest first")


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    try:
        run(args)
    except SystemExit as e:
        # A user error raised as SystemExit("echtpy: ...") would exit 1; every user error exits 2.
        if not isinstance(e.code, str):
            raise
        print(e.code, file=sys.stderr)
        raise SystemExit(2)


def run(args: argparse.Namespace) -> None:
    if args.command == "gate":
        # Imported here so the rest of the command line works without the gate's module.
        from echtpy import gate
        secret_envs = args.secret_env or ["ANTHROPIC_API_KEY"]
        gate.require_secrets(secret_envs)
        try:
            report = gate.scan(args.paths, args.allow_email, secret_envs, args.words)
        except FileNotFoundError as e:
            raise SystemExit(f"echtpy gate: no such file or directory: {e.filename}")
        print(gate.render(report))
        raise SystemExit(1 if report.findings else 0)
    intro = None
    if args.command == "demo":
        outer = args
        args = parser().parse_args(outer.rest or ["why", "error"])
        # Refused before anything is unpacked. Gate takes paths, not a project, so under demo it would
        # fall through every branch below and exit 0 unscanned; the others would write into the demo.
        if (args.command in ("demo", "gate", "init")
                or "add" in (getattr(args, "meetings_command", None), getattr(args, "tasks_command", None))):
            raise SystemExit("echtpy: demo does not run demo, gate, init, meetings add or tasks add; "
                             "to scan the demo, run echtpy gate demo")
        if any(getattr(a, o) for a in (outer, args) for o in GLOBAL_OPTIONS):
            raise SystemExit("echtpy: demo sets every path itself; leave out --repo, --store, --log, "
                             "--transcripts and --recorded-root")
        demo_dir = demo.directory(Path.cwd())
        proj = demo.project(demo_dir)
        if args.command == "eval" and args.questions is None:
            args.questions = demo_dir / demo.QUESTIONS
        if not outer.rest:
            intro = demo.INTRO
    else:
        proj = project.resolve(repo=args.repo, store=args.store, log=args.log,
                               transcripts=args.transcripts, recorded_root=args.recorded_root)
    if args.command == "ingest":
        summary = ingest.run(proj)
        if args.json:
            print(json.dumps(summary))
        else:
            print_summary(summary)
    elif args.command == "why":
        try:
            answer = why.answer(proj, args.target, "sql" if args.sql else "cypher", history=args.history)
        except why.UserError as e:
            print(f"echtpy: {e}", file=sys.stderr)
            raise SystemExit(2)
        # A running app logs all the time, so refusing would lock `why log` out: answer and say so.
        if args.target == "log" and why.newer_logs(proj):
            print(f"echtpy: {proj.logs_log.name} has records newer than the store; this is the newest stored record. "
                  "Run echtpy ingest for the newer ones", file=sys.stderr)
        queries = answer.pop("queries")
        if args.json:
            print(json.dumps(answer | ({"queries": queries} if args.show_query else {}), ensure_ascii=False))
        else:
            if intro:
                print(intro + "\n")
            print(why.render(answer))
            if args.show_query:
                print()
                print(why.render_queries(proj, queries))
    elif args.command == "ask":
        need_store(proj)
        result = ask.run(proj, args.question, ask.client(), toolset=args.toolset, model=args.model)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result["answer"] if result["answer"] is not None else f"(no answer: {result['status']})")
            for e in result["evidence"]:
                print(e)
            print(f"run {result['run_id']}: {result['steps']} steps, {result['tool_calls']} tool calls, "
                  f"{result['seconds']:.1f} s; record {result['record']}")
    elif args.command == "eval":
        if args.questions is None:
            raise SystemExit("echtpy: give the question file (a JSON list of questions)")
        need_store(proj)
        questions = evaluate.load_questions(args.questions)
        finished = True
        if args.live:
            evaluate.answers(proj, questions)  # a bad question file stops before anything is spent
            finished = evaluate.live(proj, questions, ask.client(), args.model, args.max_usd)
            ingest.run(proj)
        rep = evaluate.report(proj, questions)
        print(json.dumps(rep, ensure_ascii=False) if args.json else evaluate.render(rep))
        if not finished:
            raise SystemExit(1)
    elif args.command == "init":
        for line in init.run(proj):
            print(line)
    elif args.command == "meetings" and args.meetings_command == "add":
        meeting, path = meetings.add(proj, args.file)
        print(f"added meeting {meeting['id']} ({meeting['title'] or 'no title'}) with "
              f"{len(meeting['turns'])} turns to {path}")
    elif args.command == "meetings":
        if args.meetings_command == "show":
            got = meetings.show(proj, args.meeting)
            print(json.dumps(got, ensure_ascii=False) if args.json else meetings.render_show(got))
        else:
            got = meetings.listing(proj)
            print(json.dumps(got, ensure_ascii=False) if args.json else meetings.render_listing(got))
    elif args.command == "tasks" and args.tasks_command == "add":
        print(meetings.add_task(proj, args.segment, args.title))
    elif args.command == "tasks":
        need_store(proj)
        got = meetings.tasks(proj)
        print(json.dumps(got, ensure_ascii=False) if args.json else meetings.render_tasks(got))
