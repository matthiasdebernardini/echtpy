"""The echtpy command line. Parsing and printing only; the work is in the modules."""
import argparse
import json

from echtpy import ingest, project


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
    proj = project.resolve(repo=args.repo, store=args.store, log=args.log,
                           transcripts=args.transcripts, recorded_root=args.recorded_root)
    if args.command == "ingest":
        summary = ingest.run(proj)
        if args.json:
            print(json.dumps(summary))
        else:
            print_summary(summary)
