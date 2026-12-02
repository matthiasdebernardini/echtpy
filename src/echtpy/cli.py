"""The echtpy command line. Parsing and printing only; the work is in the modules."""
import argparse
import json
import sys

from echtpy import ingest, init, project, why


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="echtpy",
        description="A local memory for building apps with Claude Code.")
    p.add_argument("--repo", metavar="DIR", help="git work tree (default: the one containing the current directory)")
    p.add_argument("--store", metavar="DIR", help="tables and links (default: <repo>/.echtpy)")
    p.add_argument("--log", metavar="DIR", help="error log and run log (default: <repo>/.echtpy-log)")
    p.add_argument("--transcripts", metavar="DIR",
                   help="Claude Code projects directory (default: $CLAUDE_CONFIG_DIR/projects or ~/.claude/projects)")
    p.add_argument("--recorded-root", metavar="PATH",
                   help="absolute path the repo had when the transcripts were recorded (default: the repo's real path)")
    sub = p.add_subparsers(dest="command", required=True, metavar="<command>")
    ing = sub.add_parser("ingest", help="rebuild tables and links from transcripts, git and the error log")
    ing.add_argument("--json", action="store_true", help="print the summary as one JSON object")
    w = sub.add_parser("why", help="walk from a line, commit, error or text back to the session and its prompts")
    w.add_argument("target", help='file:line, a commit hash or prefix, err_<id> or "error", or text')
    w.add_argument("--json", action="store_true", help="print the whole answer as one JSON object")
    w.add_argument("--sql", action="store_true", help="answer from the Parquet tables alone, without the links file")
    w.add_argument("--show-query", action="store_true", help="print the queries and parameters behind the answer")
    sub.add_parser("init", help="tell the project's CLAUDE.md where the memory is, and git-ignore it")
    return p


def print_summary(summary: dict) -> None:
    width = max(len(t) for t in summary["tables"])
    for t, n in summary["tables"].items():
        print(f"{t:<{width}}  {n:>8}")
    print("nodes: " + (", ".join(f"{k}={v}" for k, v in summary["nodes"].items()) or "none"))
    print("relationships: " + (", ".join(f"{k}={v}" for k, v in summary["relationships"].items()) or "none"))
    print("seconds: " + ", ".join(f"{k}={v:.2f}" for k, v in summary["seconds"].items()))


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
            answer = why.answer(proj, args.target, "sql" if args.sql else "cypher")
        except why.UserError as e:
            print(f"echtpy: {e}", file=sys.stderr)
            raise SystemExit(2)
        queries = answer.pop("queries")
        if args.json:
            print(json.dumps(answer | ({"queries": queries} if args.show_query else {}), ensure_ascii=False))
        else:
            print(why.render(answer))
            if args.show_query:
                print()
                print(why.render_queries(proj, queries))
    elif args.command == "init":
        for line in init.run(proj):
            print(line)
