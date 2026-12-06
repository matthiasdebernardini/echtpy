"""echtpy init: tell the project's coding agent where the memory is, keep the memory out of git,
and put the hook for errors and log records in a Python app."""
import fcntl
import os
import re
import shlex
import subprocess
from importlib import resources
from pathlib import Path

from echtpy.project import Project

START = "<!-- echtpy:start -->"
END = "<!-- echtpy:end -->"

# Every command here was run against a fixture store from the project root.
_BLOCK = """\
## echtpy: this project's memory

echtpy keeps every Claude Code session, prompt, tool call, commit, app error and app log record of this project, whole and linked, in `.echtpy/`.

- Run `echtpy ingest` before asking it anything: it rebuilds the memory from the raw history in seconds and is safe to re-run.
- `echtpy why <file:line | commit | error | log | "text">` walks from a line, a commit, an app error, a log record or a phrase back to the commit, the session and the prompts behind it. Add `--history` to a `file:line` for the line's earlier versions and the prompt behind each, and `--json` for the full ids.
- Before you change or remove an error, a check or a limit that is already in the code, ask why it is there: `echtpy why <file:line>`, or `echtpy why error` for an error the app logged. If the answer goes back to a task or to something a client said, tell the user that before you change it.
- Meetings and tasks: `echtpy meetings add FILE` keeps a meeting transcript (Superwhisper's JSON), `echtpy meetings show ID` prints its turns with their segment ids, and `echtpy tasks add --from SEGMENT_ID "title"` makes a task from one turn. Name the task id (like `task_1a2b3c4d`) in a prompt or in the commit message, and `why` walks on from the code to the task and the sentence that asked for it. `echtpy why task_1a2b3c4d` goes the other way, from the task to its prompts and commits, and `echtpy tasks` lists every task.
- Tables are Parquet files in `.echtpy/tables/`. Query them from the project root with `duckdb -init .echtpy/views.sql`.
- Links are one Relate file, `.echtpy/links.rl`. Query it read-only: `relate query --database .echtpy/links.rl --read-only "MATCH (c:Commit) RETURN count(c)"`.
HOOK_BULLETS
- Change files with the Edit and Write tools, not with shell redirection (`cat > file`, `sed -i`): echtpy can then name the exact edit and the prompt behind a line. A shell command does not say which files it writes.
- Never edit `.echtpy/` by hand: it is rebuilt from the transcripts, the git history and the app's error and log files.
"""

_PYTHON_HOOK = """\
- Put `import echtpy_hook` at the app's entry point so every uncaught error, in any thread, is logged to `.echtpy-log/errors.jsonl`; where the app catches an error itself, and in the function a multiprocessing child runs, call `echtpy_hook.record(*sys.exc_info())` in that handler. Then `echtpy why error` explains the latest one and lists what the app logged before it.
- The hook also keeps every record the app's `logging` handlers emit, in `.echtpy-log/logs.jsonl` (`print` output is not kept, so use `logging` for diagnostics and leave what the app prints for its user as it is). `echtpy why log` or `echtpy why log_<id>` walks from a record to the prompt behind the line that logged it.
- `echtpy_hook.py` must stay at the project root, so the import works only with the root on `sys.path`: start the app from the root as `python -m package.module` or as a script at the root. For an entry script in a subdirectory, run it with `PYTHONPATH=.` from the root.
"""

_NO_HOOK = """\
- The hook for errors and log records is for Python apps. This repo had no Python file when `echtpy init` ran, so `echtpy_hook.py` was left out. The app can write `errors.jsonl` and `logs.jsonl` in `.echtpy-log/` itself for `echtpy why error` and `echtpy why log`: the format is in echtpy's README, under Other languages.
"""

# The block for a Python repo; block(python=False) swaps its three hook bullets for one.
BLOCK = _BLOCK.replace("HOOK_BULLETS\n", _PYTHON_HOOK)

# The default store and log. Both are ignored even when --store or --log moves them: the hook
# writes to .echtpy-log unless ECHTPY_LOG is set, and an ignored folder that is never used costs nothing.
DEFAULTS = (".echtpy/", ".echtpy-log/")

HOOK = "echtpy_hook.py"

LEFT_OUT = f"left out {HOOK}: no Python file in this repo (run echtpy init again once there is one)"


def block(python: bool = True) -> str:
    body = BLOCK if python else _BLOCK.replace("HOOK_BULLETS\n", _NO_HOOK)
    return f"{START}\n{body}{END}"


def _ignored(project: Project) -> list[str]:
    """The folders git must ignore, relative to the repo, as POSIX text ending in "/": the two
    defaults, then the store and the log wherever they are inside the repo."""
    rels = list(DEFAULTS)
    for path in (project.store, project.log):
        try:
            rel = path.relative_to(project.repo)
        except ValueError:
            continue  # outside the repo: git never sees it
        if rel != Path(".") and rel.as_posix() + "/" not in rels:
            rels.append(rel.as_posix() + "/")
    return rels


def _pattern(rel: str) -> str:
    """The .gitignore line for a folder. A custom one is anchored, so a store at mem/ cannot hide
    src/mem/, and its glob, comment and space characters are escaped, so git matches it as written."""
    if rel in DEFAULTS:
        return rel
    return "/" + re.sub(r"([\\*?\[\]!# ])", r"\\\1", rel)


def is_python(project: Project) -> bool:
    """Whether the repo is a Python app, by the files git sees (tracked, or untracked and not
    ignored): it is when it has a .py file or a pyproject.toml, or no file of its own yet (a new
    project). AGENTS.md, CLAUDE.md and .gitignore are not its own, since init writes them, and neither
    are echtpy's store and log, which git ignores only once init has run."""
    repo = project.repo
    try:
        out = subprocess.run(["git", "-C", str(repo), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                             check=True, capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        # Not a git work tree, a tree git refuses to read, or no git: one line, as every user error.
        said = getattr(e, "stderr", b"").decode(errors="replace").strip() or str(e)
        raise SystemExit(f"echtpy: git cannot list the files of {repo}: {said.splitlines()[-1]}") from None
    paths = [p for p in out.decode(errors="surrogateescape").split("\0")
             if p and p not in ("CLAUDE.md", "AGENTS.md", ".gitignore") and not p.startswith(tuple(_ignored(project)))]
    return not paths or any(p.endswith(".py") or p.rsplit("/", 1)[-1] == "pyproject.toml" for p in paths)


def _agents_md(path: Path, python: bool) -> str | None:
    block_bytes = block(python).encode()
    if not path.exists():
        path.write_bytes(block_bytes + b"\n")
        return f"created {path.name} with the echtpy block"
    # Bytes throughout: the markers and block are ASCII, so line endings and a file in any
    # ASCII-compatible encoding (Latin-1, say) are kept as they are outside the markers.
    old = path.read_bytes()
    start = old.find(START.encode())
    if start == -1:
        # At the top, so the block stays inside the first 16 KiB, all of the file Devin reads.
        path.write_bytes(block_bytes + b"\n" + (b"\n" if old else b"") + old)
        return f"added the echtpy block to {path.name}"
    end = old.find(END.encode(), start)
    if end == -1:
        raise SystemExit(f"echtpy: {path} has {START} but no {END} after it; fix it by hand")
    new = old[:start] + block_bytes + old[end + len(END):]
    if new == old:
        return None
    path.write_bytes(new)
    return f"updated the echtpy block in {path.name}"


def _claude_import(claude: Path, agents: Path) -> str | None:
    """Make CLAUDE.md import AGENTS.md: Claude Code reads AGENTS.md on its own only when there is
    no CLAUDE.md. An old echtpy block already in CLAUDE.md is left for the owner to delete."""
    # One file through a symlink, either way round: it already holds the block, and an import
    # would make it import itself.
    if claude.exists() and claude.samefile(agents):
        return None
    if not claude.exists():
        claude.write_bytes(b"@AGENTS.md\n")
        return f"created {claude.name} importing {agents.name}"
    old = claude.read_bytes()
    if any(line.rstrip() == b"@AGENTS.md" for line in old.splitlines()):
        return None
    # On the line after the last one, which may lack its newline.
    sep = b"" if not old or old.endswith(b"\n") else b"\n"
    claude.write_bytes(old + sep + b"@AGENTS.md\n")
    return f"added @AGENTS.md to {claude.name}"


def _not_ignored(repo: Path, rels: list[str]) -> list[str]:
    """The folders git does not ignore, asked of git itself, so negations, nested .gitignore files
    and rule order count as git counts them. Only rules in .gitignore files count, as they travel
    with the repo: the user's own excludes file and the clone's .git/info/exclude are not the team's."""
    done = subprocess.run(["git", "-C", str(repo), "-c", f"core.excludesFile={os.devnull}",
                           "check-ignore", "-v", "-z", "--stdin", "--no-index"],
                          input=b"".join(os.fsencode(rel) + b"\0" for rel in rels), capture_output=True)
    if done.returncode > 1:
        said = done.stderr.decode(errors="replace").strip() or f"exit {done.returncode}"
        raise SystemExit(f"echtpy: git check-ignore failed: {said.splitlines()[-1]}")
    # Four fields a path: the file the rule is in, its line, the rule, the path. Some versions of git
    # also print a "!" rule that re-includes the path; that one does not ignore it.
    fields = os.fsdecode(done.stdout).split("\0")
    ignored = {fields[i + 3] for i in range(0, len(fields) - 3, 4)
               if Path(fields[i]).name == ".gitignore" and not fields[i + 2].startswith("!")}
    return [rel for rel in rels if rel not in ignored]


def _gitignore(project: Project) -> str | None:
    path = project.repo / ".gitignore"
    missing = _not_ignored(project.repo, _ignored(project))
    if not missing:
        return None
    existed = path.exists()
    # Bytes, as git reads it: a pattern in any encoding is left as it is.
    old = path.read_bytes() if existed else b""
    patterns = [_pattern(rel) for rel in missing]
    sep = b"\n" if old and not old.endswith(b"\n") else b""
    path.write_bytes(old + sep + "".join(p + "\n" for p in patterns).encode())
    # A line at the root overrides an earlier "!" there, but not a .gitignore further down.
    still = _not_ignored(project.repo, missing)
    if still:
        # Put back what was there: a refused run leaves no line behind, so the next one adds none twice.
        path.write_bytes(old) if existed else path.unlink()
        raise SystemExit(f"echtpy: {still[0]} is still not ignored by git: a .gitignore below the root re-includes it; "
                         "remove that rule")
    names = ", ".join(patterns)
    return f"added {names} to {path.name}" if existed else f"created {path.name} with {names}"


def _exposed(project: Project) -> list[str]:
    """Warnings for files in the store or log that git would commit: tracked ones, which an ignore
    rule does not drop, and untracked ones a negation such as "!.echtpy/keep" re-includes."""
    rels = _ignored(project)
    out = subprocess.run(["git", "--literal-pathspecs", "-C", str(project.repo), "-c", f"core.excludesFile={os.devnull}",
                          "ls-files", "-z", "-t", "--cached",
                          "--others", "--exclude-standard", "--", *(rel.rstrip("/") for rel in rels)],
                         check=True, capture_output=True).stdout
    tracked = dict.fromkeys(rels, 0)
    loose = dict.fromkeys(rels, 0)
    for entry in out.decode(errors="surrogateescape").split("\0"):
        if not entry:
            continue
        tag, file = entry.split(" ", 1)
        for rel in rels:
            if file.startswith(rel):
                (loose if tag == "?" else tracked)[rel] += 1
    return ([f"{n} file{'' if n == 1 else 's'} in {rel} {'is' if n == 1 else 'are'} tracked by git: "
             f"run git --literal-pathspecs rm -r --cached -- {shlex.quote(rel)}"
             for rel, n in tracked.items() if n]
            + [f"{n} file{'' if n == 1 else 's'} in {rel} {'is' if n == 1 else 'are'} not ignored by git: "
               f"a negation in a .gitignore re-includes {'it' if n == 1 else 'them'}"
               for rel, n in loose.items() if n])


def hook() -> bytes:
    """The hook for errors and log records, as shipped in the echtpy package."""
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
    """Write the echtpy block into AGENTS.md, which Codex, Antigravity and Devin read, and an
    @AGENTS.md line into CLAUDE.md, through which Claude Code reads it. Claude Code reads AGENTS.md
    on its own only when there is no CLAUDE.md, and not in every version, so the import is always
    written. Then ignore the store and log, and copy the hook to the repo root, where it finds
    the repo; one line per change. A repo with no Python file
    gets no hook and a block that says so, and every run then adds the line LEFT_OUT, a status
    rather than a change. Files in the store or log that git would commit add a warning line each."""
    # Every file in the repo would sit beside the store's tables and logs, and no ignore rule can split them.
    for name, path in (("store", project.store), ("log", project.log)):
        if path == project.repo:
            raise SystemExit(f"echtpy: the {name} cannot be the repo root {path}; give it a folder of its own")
    # Serialize concurrent init runs on the repo directory itself, so two custom-store runs cannot race on .gitignore.
    lock = os.open(project.repo, os.O_RDONLY) if project.repo.is_dir() else None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        # Decided before anything is written, so the hook this run writes cannot count.
        python = is_python(project)
        changes = [_agents_md(project.repo / "AGENTS.md", python),
                   _claude_import(project.repo / "CLAUDE.md", project.repo / "AGENTS.md"), _gitignore(project),
                   _hook(project.repo / HOOK) if python else LEFT_OUT] + _exposed(project)
        return [c for c in changes if c]
    finally:
        if lock is not None:
            os.close(lock)
