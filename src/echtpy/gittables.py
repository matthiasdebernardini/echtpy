"""Git history into commits and commit_files."""
import subprocess
from datetime import UTC, datetime

import duckdb

from echtpy import store
from echtpy.project import Project

# One git call for the whole history. Records start with \x1e, fields split on \x1f,
# and \x1d ends the message so the -z file list that follows can be told apart.
FORMAT = ("%x1e%H%x1f%P%x1f%an%x1f%ae%x1f%aI%x1f%cI"
          "%x1f%(trailers:key=Claude-Session,valueonly,separator=%x2c)"
          "%x1f%(trailers:key=Co-Authored-By,valueonly,separator=%x2c)"
          "%x1f%s%x1f%b%x1d")


def utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC).replace(tzinfo=None)


def git_log(repo) -> str:
    # -z keeps paths raw (no quoting of non-ASCII names); --raw gives the status,
    # --numstat the line counts. Merges list no files: their lines come from other commits.
    return subprocess.run(
        ["git", "-C", str(repo), "log", "--all", "--no-renames", "-z", "--raw", "--numstat",
         f"--format={FORMAT}"],
        capture_output=True, check=True).stdout.decode("utf-8", errors="replace")


def parse_files(h: str, rest: str) -> list[dict]:
    files: dict[str, dict] = {}
    tokens = rest.lstrip("\0\n").split("\0")
    i = 0
    while i < len(tokens):
        tok = tokens[i].lstrip("\n")
        if tok.startswith(":"):
            path = tokens[i + 1]
            files.setdefault(path, {"hash": h, "file": path})["status"] = tok.split()[-1]
            i += 2
            continue
        if tok:
            add, dele, path = tok.split("\t", 2)
            f = files.setdefault(path, {"hash": h, "file": path})
            # Binary files show "-" for both counts.
            f["additions"] = int(add) if add != "-" else None
            f["deletions"] = int(dele) if dele != "-" else None
        i += 1
    return list(files.values())


def parse(out: str) -> tuple[list[dict], list[dict]]:
    commits, cfiles = [], []
    for chunk in out.split("\x1e")[1:]:
        head, _, rest = chunk.partition("\x1d")
        h, parents, an, ae, ai, ci, cs, co, subject, body = head.split("\x1f", 9)
        parent_list = parents.split()
        commits.append({
            "hash": h, "short": h[:7], "author_name": an, "author_email": ae,
            "authored_at": utc(ai), "committed_at": utc(ci),
            "subject": subject, "body": body.strip() or None,
            "claude_session": cs.split(",")[0].strip() or None,
            "has_coauthor": bool(co.strip()),
            "parents": parent_list, "is_merge": len(parent_list) > 1,
        })
        cfiles.extend(parse_files(h, rest))
    return commits, cfiles


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill commits and commit_files from the history of project.repo, read with --no-renames."""
    commits, cfiles = parse(git_log(project.repo))
    store.upsert(con, "commits", commits)
    store.upsert(con, "commit_files", cfiles)
