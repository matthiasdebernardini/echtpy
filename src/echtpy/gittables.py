"""Git history into commits and commit_files."""
import re
import subprocess
from datetime import UTC, datetime

import duckdb

from echtpy import store
from echtpy.project import Project

# One git call for the whole history. git refuses a NUL byte in a commit message, so NUL
# is the only safe separator: any other control byte can sit in a subject, body or path.
# With -z the whole output is one stream of NUL-separated tokens: 10 header tokens per
# commit, then that commit's file tokens.
FORMAT = "%x00".join(["%H", "%P", "%an", "%ae", "%aI", "%cI",
                      "%(trailers:key=Claude-Session,valueonly,separator=%x2c)",
                      "%(trailers:key=Co-Authored-By,valueonly,separator=%x2c)",
                      "%s", "%b"])
HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(UTC).replace(tzinfo=None)


def git_log(repo) -> str:
    # -z keeps paths raw (no quoting of non-ASCII names); --raw gives the status,
    # --numstat the line counts. Merges list no files: their lines come from other commits.
    return subprocess.run(
        ["git", "-C", str(repo), "log", "--all", "--no-renames", "-z", "--raw", "--numstat",
         f"--format={FORMAT}"],
        capture_output=True, check=True).stdout.decode("utf-8", errors="replace")


def parse_files(h: str, toks: list[str], i: int) -> tuple[list[dict], int]:
    """Read commit h's file tokens from toks[i]; returns the rows and the index of the next commit."""
    files: dict[str, dict] = {}
    while i < len(toks):
        tok = toks[i].lstrip("\n")
        if tok.startswith(":"):
            path = toks[i + 1]
            files.setdefault(path, {"hash": h, "file": path})["status"] = tok.split()[-1]
            i += 2
        elif "\t" in tok:
            add, dele, path = tok.split("\t", 2)
            f = files.setdefault(path, {"hash": h, "file": path})
            # Binary files show "-" for both counts.
            f["additions"] = int(add) if add != "-" else None
            f["deletions"] = int(dele) if dele != "-" else None
            i += 1
        elif not tok:
            i += 1
        else:
            # A commit with no files (a merge, an empty commit) runs straight into the next hash.
            break
    return list(files.values()), i


def parse(out: str) -> tuple[list[dict], list[dict]]:
    commits, cfiles = [], []
    toks = out.split("\0")
    i = 0
    while i < len(toks):
        if not toks[i]:
            i += 1
            continue
        # Fields are positional, so a token of any other shape would shift every later one.
        if not HASH.fullmatch(toks[i]):
            raise ValueError(f"git log: expected a commit hash, got {toks[i]!r}")
        h, parents, an, ae, ai, ci, cs, co, subject, body = toks[i:i + 10]
        i += 10
        parent_list = parents.split()
        commits.append({
            "hash": h, "short": h[:7], "author_name": an, "author_email": ae,
            "authored_at": utc(ai), "committed_at": utc(ci),
            # Plain strip() would also drop a trailing \x1c-\x1f byte of the message.
            "subject": subject, "body": body.strip(" \t\r\n") or None,
            "claude_session": cs.split(",")[0].strip() or None,
            "has_coauthor": bool(co.strip()),
            "parents": parent_list, "is_merge": len(parent_list) > 1,
        })
        rows, i = parse_files(h, toks, i)
        cfiles.extend(rows)
    return commits, cfiles


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill commits and commit_files from the history of project.repo, read with --no-renames."""
    commits, cfiles = parse(git_log(project.repo))
    store.upsert(con, "commits", commits)
    store.upsert(con, "commit_files", cfiles)
