"""echtpy init: tell the project's coding agent where the memory is, keep the memory out of git,
and put the error hook in the app."""
from importlib import resources
from pathlib import Path

from echtpy.project import Project

START = "<!-- echtpy:start -->"
END = "<!-- echtpy:end -->"

# Every command here was run against a fixture store from the project root.
BLOCK = """\
## echtpy: this project's memory

echtpy keeps every Claude Code session, prompt, tool call, commit and app error of this project, whole and linked, in `.echtpy/`.

- Run `echtpy ingest` before asking it anything: it rebuilds the memory from the raw history in seconds and is safe to re-run.
- `echtpy why <file:line | commit | error | "text">` walks from a line, a commit, an app error or a phrase back to the commit, the session and the prompts behind it. Add `--json` for the full ids.
- Tables are Parquet files in `.echtpy/tables/`. Query them from the project root with `duckdb -init .echtpy/views.sql`.
- Links are one Relate file, `.echtpy/links.rl`. Query it read-only: `relate query --database .echtpy/links.rl --read-only "MATCH (c:Commit) RETURN count(c)"`.
- Put `import echtpy_hook` at the app's entry point so every uncaught error, in any thread, is logged to `.echtpy-log/errors.jsonl`; where the app catches an error itself, and in the function a multiprocessing child runs, call `echtpy_hook.record(*sys.exc_info())` in that handler. Then `echtpy why error` explains the latest one.
- `echtpy_hook.py` must stay at the project root, so the import works only with the root on `sys.path`: start the app from the root as `python -m package.module` or as a script at the root. For an entry script in a subdirectory, run it with `PYTHONPATH=.` from the root.
- Change files with the Edit and Write tools, not with shell redirection (`cat > file`, `sed -i`): echtpy can then name the exact edit and the prompt behind a line. A shell command does not say which files it writes.
- Never edit `.echtpy/` by hand: it is rebuilt from the transcripts, git history and error log.
"""

IGNORED = [".echtpy/", ".echtpy-log/"]

HOOK = "echtpy_hook.py"


def block() -> str:
    return f"{START}\n{BLOCK}{END}"


def _claude_md(path: Path) -> str | None:
    block_bytes = block().encode()
    if not path.exists():
        path.write_bytes(block_bytes + b"\n")
        return f"created {path.name} with the echtpy block"
    # Bytes throughout: the markers and block are ASCII, so line endings and a file in any
    # ASCII-compatible encoding (Latin-1, say) are kept as they are outside the markers.
    old = path.read_bytes()
    start = old.find(START.encode())
    if start == -1:
        sep = b"" if not old else b"\n" if old.endswith(b"\n") else b"\n\n"
        path.write_bytes(old + sep + block_bytes + b"\n")
        return f"added the echtpy block to {path.name}"
    end = old.find(END.encode(), start)
    if end == -1:
        raise SystemExit(f"echtpy: {path} has {START} but no {END} after it; fix it by hand")
    new = old[:start] + block_bytes + old[end + len(END):]
    if new == old:
        return None
    path.write_bytes(new)
    return f"updated the echtpy block in {path.name}"


def _gitignore(path: Path) -> str | None:
    existed = path.exists()
    # Bytes, as git reads it: a pattern in any encoding is left as it is.
    old = path.read_bytes() if existed else b""
    # As git reads a pattern: trailing spaces dropped, leading spaces kept, so "  .echtpy/" ignores nothing.
    present = {line.rstrip(b" ") for line in old.splitlines()}
    # At the root, "/.echtpy/", ".echtpy" and "/.echtpy" ignore the folder as well.
    missing = [p for p in IGNORED
               if not present & {f.encode() for f in (p, "/" + p, p.rstrip("/"), "/" + p.rstrip("/"))}]
    if not missing:
        return None
    sep = b"\n" if old and not old.endswith(b"\n") else b""
    path.write_bytes(old + sep + "".join(p + "\n" for p in missing).encode())
    names = ", ".join(missing)
    return f"added {names} to {path.name}" if existed else f"created {path.name} with {names}"


def hook() -> bytes:
    """The error hook as shipped in the echtpy package."""
    return resources.files("echtpy").joinpath(HOOK).read_bytes()


def _hook(path: Path) -> str | None:
    new = hook()
    if not path.exists():
        path.write_bytes(new)
        return f"created {path.name}"
    if path.read_bytes() == new:
        return None
    path.write_bytes(new)
    return f"replaced {path.name} with the shipped version"


def run(project: Project) -> list[str]:
    """Write the echtpy block into CLAUDE.md, ignore the store and log, and copy the error hook
    to the repo root, where it finds the repo; one line per change."""
    changes = [_claude_md(project.repo / "CLAUDE.md"), _gitignore(project.repo / ".gitignore"),
               _hook(project.repo / HOOK)]
    return [c for c in changes if c]
