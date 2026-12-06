"""Claude Code transcripts into sessions, session_bridges, agent_runs, agents,
agent_traces, api_calls, tool_calls and file_touches.

A session file and the subagent and workflow-agent files beside it are read
together, turned into rows and flushed before the next session is read, so
memory holds one session at a time. Keys are Claude Code's own string ids,
which is what makes a second load write the same rows.
"""
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from echtpy import schema, store
from echtpy.project import Project

TABLES = ["sessions", "session_bridges", "agent_runs", "agents", "agent_traces", "api_calls",
          "tool_calls", "file_touches"]
FLUSH_ROWS = 20_000

HUMAN_SOURCES = {"typed", "queued", "suggestion_accepted", "sdk"}
# Older records have no promptSource; these openings mark a user record as machine-made.
MACHINE_PREFIXES = ("<task-notification>", "<local-command-stdout>", "<local-command-caveat>",
                    "<bash-stdout>", "<bash-stderr>", "<system-reminder>", "[Request interrupted",
                    "<command-message>", "Caveat:", "This session is being continued")
FILE_TOOLS = {"Read": "read", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit", "Write": "write"}
SPAWN_TOOLS = {"Agent", "Task", "Workflow"}
SUMMARY_CHARS = 2000
# "[main 3f2a9c1] subject", "[main (root-commit) 3f2a9c1] subject", "[detached HEAD 3f2a9c1] subject"
COMMIT_LINE = re.compile(r"^\[[^\]\n]+ ([0-9a-f]{7,64})\] ", re.M)
# A shell word: unquoted characters and quoted strings, which may hold spaces.
SHELL_WORD = r"""(?:"[^"]*"|'[^']*'|[^\s"'])+"""
# "git commit", also with git's own options before it: "git -C app commit", "git -Capp commit",
# "git -c user.name="A B" commit", "git --no-pager commit"; not "git commit-tree" or "git commit-graph".
# A mention inside quotes ('echo "git commit -m x"') still matches: telling it apart needs a shell parser.
GIT_COMMIT = re.compile(rf"""git(?:\s+(?:-[Cc]\s*{SHELL_WORD}|--{SHELL_WORD}))*\s+commit(?![^\s;&|)])""")
# Shell words that move a commit command elsewhere than the call's cwd.
CHDIR_WORDS = {"cd", "pushd", "popd"}
GIT_ELSEWHERE = ("--git-dir", "--work-tree", "GIT_DIR", "GIT_WORK_TREE")
# Worktrees made directly inside the repo; a path through one names the same repo file.
IN_REPO_WORKTREE = re.compile(r"^/(?:\.claude/worktrees|\.worktrees)/[^/]+(?=/|$)")
DATE_SUFFIX = re.compile(r"-\d{8}$")

# USD per million tokens: (input, 5-minute cache write, 1-hour cache write, cache read, output).
# List prices from platform.claude.com/docs/en/about-claude/pricing, read 2026-12-02.
# Fast mode and the US-only 1.1x multiplier are not applied: the results are estimates.
PRICE_SOURCE = "list_price_2026-12-02"
PRICES = {
    "claude-fable-5-2": (8, 10, 16, 0.20, 40),
    "claude-mythos-5-2": (8, 10, 16, 0.20, 40),
    "claude-fable-5-1": (10, 12.50, 20, 0.25, 50),
    "claude-mythos-5-1": (10, 12.50, 20, 0.25, 50),
    "claude-fable-5": (10, 12.50, 20, 1, 50),
    "claude-mythos-5": (10, 12.50, 20, 1, 50),
    "claude-opus-5-5": (4, 5, 8, 0.20, 20),
    "claude-opus-5": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4-8": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4-7": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4-6": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4-5": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4-1": (15, 18.75, 30, 1.50, 75),
    "claude-opus-4": (15, 18.75, 30, 1.50, 75),
    "claude-sonnet-5-5": (2, 2.50, 4, 0.10, 10),
    "claude-sonnet-5": (2, 2.50, 4, 0.20, 10),
    "claude-sonnet-4-6": (3, 3.75, 6, 0.30, 15),
    "claude-sonnet-4-5": (3, 3.75, 6, 0.30, 15),
    "claude-sonnet-4": (3, 3.75, 6, 0.30, 15),
    "claude-haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50),
    "claude-haiku-4-5": (1, 1.25, 2, 0.10, 5),
}
# Haiku 5.5 requests whose whole prompt (cache reads and writes included) exceeds the threshold.
LONG_PROMPT = {"claude-haiku-5-5": (100_000, (0.50, 0.625, 1, 0.05, 2.50))}


def ts(s: str | None) -> datetime | None:
    if not s:
        return None
    d = datetime.fromisoformat(s)
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") if b.get("type") == "text" else f"[{b.get('type')}]"
                         for b in content if isinstance(b, dict))
    return ""


def prompt_kind(r: dict) -> str | None:
    """The kind of human prompt a top-level user record is, or None when it is not one."""
    if r.get("type") != "user" or r.get("isMeta") or r.get("isCompactSummary") or r.get("isSidechain"):
        return None
    content = (r.get("message") or {}).get("content")
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return None
    txt = text_of(content).lstrip()
    src = r.get("promptSource")
    if src in HUMAN_SOURCES:
        return "system_tag" if txt.startswith("<system-reminder>") else src
    if src is not None:  # "system": task notifications, auto-continuation
        return None
    if txt.startswith("<command-name>"):
        return "slash"
    if not txt or txt.startswith(MACHINE_PREFIXES) or txt.startswith("<"):
        return None
    return "untagged"


def estimate_cost(model: str | None, inp: int, cc5: int, cc1h: int, cr: int, out: int) -> float | None:
    if not model:
        return None
    model = DATE_SUFFIX.sub("", model)
    rates = PRICES.get(model)
    if rates is None:
        return None
    long = LONG_PROMPT.get(model)
    if long and inp + cc5 + cc1h + cr > long[0]:
        rates = long[1]
    return sum(n * rate for n, rate in zip((inp, cc5, cc1h, cr, out), rates)) / 1e6


def read_jsonl(path: Path):
    """Yield (line number, record) for every line that is not blank; the record is None
    when the line is not a JSON object."""
    with open(path, errors="replace") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                r = None
            yield n, r if isinstance(r, dict) else None


# Fields the loader keys on or writes to VARCHAR columns: absent, null or a string.
RECORD_STRINGS = ("uuid", "parentUuid", "sessionId", "cwd", "timestamp", "gitBranch", "version", "entrypoint",
                  "requestId")
MESSAGE_STRINGS = ("id", "model", "stop_reason")


def _strings(d: dict, keys: tuple[str, ...]) -> None:
    for k in keys:
        if not isinstance(d.get(k), (str, type(None))):
            raise TypeError(k)


# The field of each content block type that the loader joins or looks up.
BLOCK_STRINGS = {"text": "text", "thinking": "thinking", "redacted_thinking": "thinking", "tool_use": "name"}


def _block(b: dict) -> None:
    """Raise TypeError when a field the loader joins or looks up is present and not a string (null too)."""
    t = b.get("type")
    k = BLOCK_STRINGS.get(t) if isinstance(t, str) else None
    if k and k in b and not isinstance(b[k], str):
        raise TypeError(k)


def check(r: dict) -> None:
    """Raise KeyError, ValueError, TypeError or AttributeError when a record lacks a field the
    loader needs or holds one of the wrong type, so it is skipped before any of it is kept."""
    _strings(r, RECORD_STRINGS)
    ts(r.get("timestamp"))
    m = r.get("message")
    if r.get("type") not in ("user", "assistant") or not isinstance(m, dict):
        return
    if not isinstance(r["uuid"], str) or ts(r["timestamp"]) is None:
        raise ValueError("uuid or timestamp")
    _strings(m, MESSAGE_STRINGS)
    content = m.get("content")
    if not isinstance(content, (str, list, type(None))):
        raise TypeError("content")
    for b in content if isinstance(content, list) else ():
        if not isinstance(b, dict):
            continue
        _block(b)
        if b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            for i in b["content"]:
                if isinstance(i, dict):
                    _block(i)
        if b.get("type") == "tool_use" and not (isinstance(b["id"], str) and isinstance(b.get("input") or {}, dict)):
            raise TypeError("tool_use")
        if b.get("type") == "tool_result" and not isinstance(b["tool_use_id"], str):
            raise TypeError("tool_result")
    u = m.get("usage") or {}
    nums = [u.get(k) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                               "output_tokens")]
    nums.append((u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens"))
    if not all(isinstance(v, (int, type(None))) for v in nums):
        raise TypeError("usage")
    tur = r.get("toolUseResult")
    if isinstance(tur, dict):
        _strings(tur, ("agentId", "transcriptDir", "runId"))


def readable(r: dict | None) -> bool:
    """Whether a line from read_jsonl is a record the loader can use."""
    if r is None:
        return False
    try:
        check(r)
    except (KeyError, ValueError, TypeError, AttributeError):  # the record's own shape
        return False
    return True


def read_meta(path: Path) -> dict | None:
    """An agent's .meta.json: {} when there is none, None when it cannot be read."""
    if not path.exists():
        return {}
    try:
        meta = json.loads(path.read_text())
    except ValueError:  # bad JSON or bad UTF-8
        return None
    if not isinstance(meta, dict) or not isinstance(meta.get("spawnDepth"), (int, type(None))):
        return None
    try:
        _strings(meta, ("toolUseId", "parentAgentId", "agentType", "model"))
    except TypeError:
        return None
    return meta


def _git(repo: Path, *args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    return out.stdout.splitlines() if out.returncode == 0 else []


class RepoIndex:
    """What the repo's own git knows, read once and only when a question needs it."""

    def __init__(self, repo: Path):
        self.repo = repo
        self._paths: set[str] | None = None
        self._commits: dict[str, list[str]] | None = None
        self._worktrees: set[str] | None = None

    def paths(self) -> set[str]:
        if self._paths is None:
            history = _git(self.repo, "log", "--all", "--name-only", "--no-renames", "--format=")
            self._paths = {p for p in history if p} | set(_git(self.repo, "ls-tree", "-r", "--name-only", "HEAD"))
        return self._paths

    def has_commit(self, short: str) -> bool:
        if self._commits is None:
            self._commits = {}
            for h in _git(self.repo, "log", "--all", "--format=%H"):
                self._commits.setdefault(h[:7], []).append(h)
        return any(h.startswith(short) for h in self._commits.get(short[:7], ()))

    def top(self) -> str:
        """The live repo's own top level, as a real path."""
        return os.path.realpath(next(iter(_git(self.repo, "rev-parse", "--show-toplevel")), self.repo))

    def common_dir(self, at: str) -> str | None:
        """The git common dir of the checkout at `at`, as a real path, or None if it is none."""
        out = _git(self.repo, "-C", at, "rev-parse", "--path-format=absolute", "--git-common-dir")
        return os.path.realpath(out[0]) if out else None

    def worktrees(self) -> set[str]:
        """The other worktrees git lists: the main one too when the repo is a linked worktree,
        as git lists the main worktree first wherever it is asked from. Git keeps listing a
        worktree deleted by hand until it is pruned, and another project may live at that path
        since, so a path counts only while git there still answers with this repo's common dir."""
        if self._worktrees is None:
            listed: dict[str, bool] = {}  # path -> whether git still finds its folder
            for line in _git(self.repo, "worktree", "list", "--porcelain"):
                if line.startswith("worktree "):
                    last = os.path.normpath(line[len("worktree "):])
                    listed[last] = True
                elif line.startswith("prunable"):  # always follows its own worktree line
                    listed[last] = False
            top, common = self.top(), self.common_dir(str(self.repo))
            self._worktrees = {w for w, live in listed.items()
                               if live and common is not None and os.path.realpath(w) != top
                               and self.common_dir(w) == common}
        return self._worktrees


class PathMap:
    """Maps recorded paths to repo-relative ones through recorded_root, the worktrees git lists
    and the siblings a session's own commit proved checkouts."""

    def __init__(self, recorded_root: Path, index: RepoIndex):
        self.root = os.path.normpath(str(recorded_root))
        self.parent = os.path.dirname(self.root).rstrip("/")
        self.name = os.path.basename(self.root)
        self.index = index
        self._worktrees: set[str] | None = None

    def worktrees(self) -> set[str]:
        """The worktrees git lists, besides the repo's own. They are this machine's: they count only
        when the transcripts were recorded at the live repo, not for a history recorded elsewhere."""
        if self._worktrees is None:
            self._worktrees = self.index.worktrees() if self.index.top() == self.root else set()
        return self._worktrees

    def normalise(self, path: str, cwd: str | None) -> str:
        p = os.path.normpath(path if os.path.isabs(path) else os.path.join(cwd or self.root, path))
        prefix = self.root.rstrip("/") + "/"
        if p.startswith(prefix):
            return self.root.rstrip("/") + IN_REPO_WORKTREE.sub("", p[len(prefix) - 1:]) or "/"
        return p

    def inside(self, p: str) -> bool:
        return p == self.root or p.startswith(self.root + "/")

    def above(self, p: str) -> bool:
        """Whether p is a directory the repo lies inside, such as its parent folder."""
        return self.root.startswith(p.rstrip("/") + "/")

    def ancestors(self) -> list[str]:
        """Every directory the repo lies inside, nearest first, up to /."""
        out, p = [], self.root
        while (up := os.path.dirname(p)) not in (p, ""):
            out.append(up)
            p = up
        return out

    def sibling(self, p: str) -> str | None:
        """The sibling directory p lies in, named like the repo plus a suffix, or None.
        Such a directory may be a worktree of the repo or a separate project."""
        if not p.startswith(self.parent + "/"):
            return None
        first = p[len(self.parent) + 1:].split("/", 1)[0]
        if first != self.name and first.startswith(self.name):
            return f"{self.parent}/{first}"
        return None

    def checkout(self, p: str, proven: set[str]) -> str | None:
        """The checkout of this repo p lies in, or None: a worktree git lists, at any path,
        matched by its own path (the innermost, if one holds another); failing that, the
        sibling directory named like the repo, if it is in proven, the siblings where the
        session's own git commit printed a commit of this repo. A folder that only holds a
        worktree is not a checkout."""
        listed = [w for w in self.worktrees() if p == w or p.startswith(w + "/")]
        if listed:
            return max(listed, key=len)
        sib = self.sibling(p)
        return sib if sib in proven else None

    def rel_path(self, path: str | None, cwd: str | None, proven: set[str]) -> str | None:
        if not path:
            return None
        p = self.normalise(path, cwd)
        root = self.checkout(p, proven)
        # The innermost checkout wins: a worktree inside the repo, or the repo inside one.
        if self.inside(p) and (root is None or len(root) < len(self.root)):
            root = self.root
        if root is None or p == root:
            return None
        rest = p[len(root) + 1:]
        if root == self.root or root in self.worktrees():  # a whole checkout
            return rest
        # A proven sibling may be a folder that held the worktree, one level up.
        known = self.index.paths()
        if rest in known:
            return rest
        tail = rest.partition("/")[2]
        return tail if tail in known else None

    def commit_dir(self, command: str | None, cwd: str) -> str | None:
        """The directory a git commit command ran in: cwd, moved by each cd or pushd earlier in
        the command and by git's own -C. None when that cannot be told for sure: a directory
        that is a variable, ~, a glob or a subshell's output, popd, cd with no directory or an
        option, git told another repo (--git-dir, GIT_DIR), or quoting a parse cannot follow."""
        m = GIT_COMMIT.search(command) if isinstance(command, str) else None
        if m is None or any(w in command for w in GIT_ELSEWHERE):
            return None
        try:
            before, options = (list(_shell_words(s)) for s in (command[:m.start()], m.group(0)))
        except ValueError:  # an unclosed quote: the commit may sit inside a string
            return None
        dirs = []
        for i, w in enumerate(before):
            if w in CHDIR_WORDS:
                dirs.append(before[i + 1] if w != "popd" and i + 1 < len(before) else None)
        words = iter(options[1:-1])
        for o in words:
            if o == "-c":
                next(words, None)
            elif o.startswith("-C"):
                dirs.append(o[2:] or next(words, None))
        where = cwd
        for d in dirs:
            if not d or d[0] in "-~();<>|&" or any(ch in d for ch in "$`*?"):
                return None
            where = self.normalise(d, where)
        return where


def _shell_words(command: str) -> shlex.shlex:
    """The words of a shell command, quotes removed, with ;, &&, | and parentheses words of their own."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    return lex


def _contains(path: Path, needles: tuple[bytes, ...]) -> bool:
    """Whether the file's bytes hold any of needles, read in chunks that overlap by the
    longest needle's length - 1."""
    keep = max(map(len, needles)) - 1
    tail = b""
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            buf = tail + chunk
            if any(n in buf for n in needles):
                return True
            tail = buf[len(buf) - keep:]
    return False


def folder_name(cwd: str) -> str:
    """The transcript folder Claude Code names after the directory a session starts in:
    every character that is not an ASCII letter or digit becomes "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


# A byte that can go on a file or folder name: after the repo's path it names a longer-named
# neighbour (app-tools, appIntake, app.bak), not the repo. Bytes from 0x80 are UTF-8 letters.
NAME_GOES_ON = rb"(?![A-Za-z0-9._+@~\x2d\x80-\xff])"


def _names_path(path: Path, full: bytes) -> bool:
    """Whether the file's bytes hold full as a whole path: followed by a byte that cannot go on
    a name ("/", a quote, a space, the backslash of a JSON escape such as \\n) or by the end."""
    pattern = re.compile(re.escape(full) + NAME_GOES_ON)
    keep = len(full)
    tail = b""
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            buf = tail + chunk
            # A match at the end of a chunk is decided by the next one, or by the end of the file.
            if any(m.end() < len(buf) or not chunk for m in pattern.finditer(buf)):
                return True
            if not chunk:
                return False
            tail = buf[len(buf) - keep:]


def _place(path: Path, paths: PathMap, needles: tuple[bytes, ...],
           names: tuple[bytes, ...]) -> tuple[str, str | None, bool] | None:
    """Where a session file worked, as (start time, origin, entered), or None.

    origin is None when the first cwd is inside recorded_root, else that first cwd.
    entered says whether some record's cwd lay inside recorded_root or in a worktree git
    lists, wherever it is: a sibling named like the repo may be a separate project, and a
    folder that holds a worktree may hold other projects too, so a cwd there is not entering.
    (A sibling proven a checkout by the session's own commit needs no entering: that
    commit is evidence on its own.) A session that never entered is still a candidate when
    its cwd was in a sibling, when it started above the repo, in a directory the repo lies
    inside, or when its file holds one of names, the absolute paths of the repo and of the
    worktrees git lists, as a whole path (_names_path), not as the start of a longer-named
    neighbour's: from above, beside or anywhere else it can edit and commit the repo by a
    path ("cd /home/dev/app && git commit", "cd app && git commit") without its cwd entering it.

    load() keeps a session that started outside recorded_root only when belongs() finds
    evidence: passing through the repo, working beside it or naming it is not working on it.
    Every line this needs holds one of needles, so other lines need no parse.
    """
    start, origin, above, beside = None, None, False, False
    if not _contains(path, needles):  # most files are other projects': skip them unparsed
        return None
    with open(path, "rb") as fh:
        for line in fh:
            if start is not None and not any(n in line for n in needles):
                continue
            try:
                r = json.loads(line)
            except ValueError:  # bad JSON or bad UTF-8
                continue
            cwd = r.get("cwd") if isinstance(r, dict) else None
            if not isinstance(cwd, str) or not cwd:
                continue
            cwd = paths.normalise(cwd, None)
            if start is None:
                raw_ts = r.get("timestamp")
                start = raw_ts if isinstance(raw_ts, str) else ""
                if paths.inside(cwd):
                    return start, None, True
                origin = cwd
                above = paths.above(cwd)
            if paths.inside(cwd) or paths.checkout(cwd, set()) is not None:
                return start, origin, True
            beside = beside or paths.sibling(cwd) is not None
    if start is None:
        return None
    return (start, origin, False) if beside or above or any(_names_path(path, n) for n in names) else None


def candidates(project: Project, paths: PathMap) -> list[tuple[Path, str | None, bool]]:
    """Session files with a working directory in the repo, a sibling of it or a worktree git
    lists, or that started in a directory the repo lies inside, or that hold the repo's
    absolute path, oldest first.

    The second item is None for a session that started inside recorded_root, else the
    directory it started in. The third says whether its cwd entered the repo or a worktree
    git lists, wherever that worktree is (see _place).
    """
    def enc(s: str) -> bytes:  # as JSON writes it in a record
        return json.dumps(s, ensure_ascii=False)[1:-1].encode()

    # A cwd inside recorded_root or a sibling of it starts with this, and so does an absolute
    # path into the repo written from anywhere.
    full = enc(f"{paths.parent}/{paths.name}")
    # A session that started above the repo can name it relative to where it ran
    # ("cd app", "app/x.py"), so in the folders of those directories, and only there,
    # the needle is the repo's own name.
    name = enc(paths.name)
    above = {folder_name(a) for a in paths.ancestors()}
    # A listed worktree not named like the repo holds neither: its own path is a needle too.
    worktrees = tuple(enc(w) for w in sorted(paths.worktrees()))
    extra = tuple(e for e in worktrees if not e.startswith(full))
    found = []
    for f in project.transcripts.glob("*/*.jsonl"):
        place = _place(f, paths, ((name if f.parent.name in above else full),) + extra, (full,) + worktrees)
        if place is not None:
            found.append((place[0], str(f), f, place[1], place[2]))
    # Oldest first, so a resumed session's copies of earlier records are the ones skipped.
    return [(f, origin, entered) for _, _, f, origin, entered in sorted(found)]


class Session:
    """The rows of one session file and its agent files."""

    def __init__(self, project: Project, paths: PathMap, seen: set[str]):
        self.project = project
        self.paths = paths
        self.seen = seen          # uuids kept by earlier sessions
        self.new: set[str] = set()
        self.sessions: dict[str, dict] = {}
        self.bridges: set[tuple[str, str]] = set()
        self.runs: dict[str, dict] = {}
        self.msgs: dict[str, dict] = {}
        self.tools: dict[str, dict] = {}
        self.results: dict[str, tuple] = {}
        self.agents: dict[str, dict] = {}
        self.spawn: dict[str, str] = {}         # Agent/Task/Workflow tool_use id -> run_id
        self.agent_run: dict[str, str] = {}     # agentId from an Agent tool result -> run_id
        self.workflow_run: dict[str, str] = {}  # workflow folder name or runId -> run_id
        self.run_starts: list[tuple[datetime, str]] = []
        self.ts_by_uuid: dict[str, str] = {}
        self.proven: set[str] = set()           # sibling directories proven checkouts by a commit
        self.skipped: dict[str, int] = {}       # source file -> malformed lines skipped

    def source(self, path: Path) -> str:
        return path.relative_to(self.project.transcripts).as_posix()

    def skip(self, src: str) -> None:
        self.skipped[src] = self.skipped.get(src, 0) + 1

    def records(self, path: Path, run_of, agent_id: str | None) -> None:
        src = self.source(path)
        for line, r in read_jsonl(path):
            if not readable(r):
                self.skip(src)
                continue
            t = r.get("type")
            stamp = r.get("timestamp")
            if r.get("uuid") and stamp:
                self.ts_by_uuid.setdefault(r["uuid"], stamp)
            sid = r.get("sessionId")
            if stamp and sid:
                self.note_session(sid, r, src, top=agent_id is None)
            if t == "bridge-session" and sid and r.get("bridgeSessionId"):
                self.bridges.add((sid, r["bridgeSessionId"]))
            if t not in ("user", "assistant") or not isinstance(r.get("message"), dict):
                continue
            u = r.get("uuid")
            if u in self.seen or u in self.new:
                continue
            self.new.add(u)
            run_id = run_of(r, src, line)
            if run_id is None:
                continue
            if t == "assistant":
                self.assistant(r, run_id, agent_id, src, line)
            else:
                self.user(r)

    def note_session(self, sid: str, r: dict, src: str, top: bool) -> None:
        s = self.sessions.get(sid)
        if s is None:
            if not top:
                return
            s = self.sessions[sid] = dict(session_id=sid, started_at=None, ended_at=None, cwd=None,
                                          git_branch=None, cc_version=None, entrypoint=None, source_file=src)
        when = ts(r["timestamp"])
        if s["started_at"] is None or when < s["started_at"]:
            s["started_at"] = when
        if s["ended_at"] is None or when > s["ended_at"]:
            s["ended_at"] = when
        if top:
            for col, field in (("cwd", "cwd"), ("git_branch", "gitBranch"), ("cc_version", "version"),
                               ("entrypoint", "entrypoint")):
                if s[col] is None and r.get(field):
                    s[col] = r[field]

    def assistant(self, r: dict, run_id: str, agent_id: str | None, src: str, line: int) -> None:
        m = r["message"]
        mid = m.get("id") or f"synthetic:{r['uuid']}"
        a = self.msgs.get(mid)
        if a is None:
            a = self.msgs[mid] = dict(id=mid, run_id=run_id, ts=r["timestamp"], session_id=r.get("sessionId"),
                                      agent_id=agent_id, sidechain=r.get("isSidechain"), uuid=r["uuid"],
                                      parent=r.get("parentUuid"), cwd=r.get("cwd"), branch=r.get("gitBranch"),
                                      model=m.get("model"), request_id=r.get("requestId"), usage={},
                                      stop=None, text=[], thinking=[], tools=[], error=None, records=0,
                                      source_file=src, source_line=line)
        a["records"] += 1
        u = m.get("usage") or {}
        # Usage repeats on every record of a message and early records can be partial: keep the largest.
        flat = {k: u.get(k) for k in ("input_tokens", "cache_creation_input_tokens",
                                      "cache_read_input_tokens", "output_tokens")}
        flat["cache_1h"] = (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens")
        for k, v in flat.items():
            if v is not None:
                a["usage"][k] = max(v, a["usage"].get(k, 0))
        a["stop"] = m.get("stop_reason") or a["stop"]
        if r.get("isApiErrorMessage"):
            a["error"] = f"{r.get('error') or 'api_error'}:{r.get('apiErrorStatus')}"
        for b in m.get("content") or []:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text":
                a["text"].append(b.get("text", ""))
            elif bt in ("thinking", "redacted_thinking"):
                a["thinking"].append(b.get("thinking", ""))
            elif bt == "tool_use":
                a["tools"].append(b)
                self.tools[b["id"]] = dict(id=b["id"], run_id=run_id, tool_name=b.get("name"),
                                           input=b.get("input") or {}, started_at=r["timestamp"],
                                           message_id=mid, session_id=r.get("sessionId"), agent_id=agent_id,
                                           cwd=r.get("cwd"), source_file=src, source_line=line)
                if b.get("name") in SPAWN_TOOLS:
                    self.spawn[b["id"]] = run_id

    def user(self, r: dict) -> None:
        content = r["message"].get("content")
        if not isinstance(content, list):
            return
        tur = r.get("toolUseResult")
        tur = tur if isinstance(tur, dict) else None
        for b in content:
            if not isinstance(b, dict) or b.get("type") != "tool_result":
                continue
            self.results[b["tool_use_id"]] = (r, b, tur)
            run = self.spawn.get(b["tool_use_id"])
            if run and tur:
                if tur.get("agentId"):
                    self.agent_run[tur["agentId"]] = run
                if tur.get("transcriptDir"):
                    self.workflow_run[os.path.basename(tur["transcriptDir"].rstrip("/"))] = run
                if tur.get("runId"):
                    self.workflow_run[tur["runId"]] = run

    def top(self, path: Path) -> None:
        current: dict[str, str | None] = {}

        def run_of(r, src, line):
            sid = r.get("sessionId")
            kind = prompt_kind(r)
            if kind or sid not in current:
                # Records before the first prompt (resumed or compacted sessions) go to one
                # synthetic preamble run per session, so nothing is dropped.
                run_id = r["uuid"] if kind else f"{sid}:preamble"
                self.runs[run_id] = dict(
                    run_id=run_id, session_id=sid, prompt=text_of(r["message"].get("content")) if kind else None,
                    prompt_kind=kind or "preamble", prompt_uuid=r["uuid"] if kind else None,
                    started_at=ts(r["timestamp"]), cwd=r.get("cwd"), git_branch=r.get("gitBranch"),
                    cc_version=r.get("version"), entrypoint=r.get("entrypoint"), source="claude_code",
                    source_file=src, source_line=line)
                self.run_starts.append((ts(r["timestamp"]), run_id))
                current[sid] = run_id
            return current[sid]

        self.records(path, run_of, None)

    def agent(self, path: Path, meta: dict, workflow_dir: str | None) -> None:
        agent_id = path.name[len("agent-"):-len(".jsonl")]
        first = next((r for _, r in read_jsonl(path)
                      if readable(r) and r.get("sessionId") and r.get("timestamp")), None)
        if first is None:
            return
        if meta.get("toolUseId") in self.spawn:
            run, how = self.spawn[meta["toolUseId"]], "meta.toolUseId"
        elif agent_id in self.agent_run:
            run, how = self.agent_run[agent_id], "toolUseResult.agentId"
        elif meta.get("parentAgentId") in self.agents:
            run, how = self.agents[meta["parentAgentId"]]["run_id"], "meta.parentAgentId"
        elif workflow_dir and workflow_dir in self.workflow_run:
            run, how = self.workflow_run[workflow_dir], "toolUseResult.transcriptDir"
        else:
            when = ts(first["timestamp"])
            earlier = [run_id for start, run_id in sorted(self.run_starts) if start <= when]
            run, how = (earlier[-1] if earlier else None), "time_fallback"
        if run is None:
            return
        self.agents[agent_id] = dict(agent_id=agent_id, session_id=first["sessionId"], run_id=run,
                                     agent_type=meta.get("agentType"), spawn_depth=meta.get("spawnDepth"),
                                     parent_agent_id=meta.get("parentAgentId"),
                                     spawn_tool_use_id=meta.get("toolUseId"), workflow_dir=workflow_dir,
                                     model=meta.get("model"), attach_method=how, first_at=ts(first["timestamp"]))
        self.records(path, lambda r, src, line: run, agent_id)

    def load(self, path: Path) -> None:
        self.top(path)
        subs = []
        folder = path.with_suffix("") / "subagents"
        for p in folder.rglob("agent-*.jsonl"):
            meta_path = p.with_name(p.name[:-len(".jsonl")] + ".meta.json")
            meta = read_meta(meta_path)
            if meta is None:  # unreadable: the agent is attached without it
                self.skip(self.source(meta_path))
                meta = {}
            parts = p.relative_to(folder).parts
            wf = parts[1] if parts[0] == "workflows" and len(parts) > 2 else None
            subs.append((meta.get("spawnDepth") or 0, str(p), p, meta, wf))
        # Parents before children, so a nested agent finds the run of the agent that spawned it.
        for _, _, p, meta, wf in sorted(subs):
            self.agent(p, meta, wf)

    def rows(self) -> dict[str, list[dict]]:
        traces, apis, touches = [], [], []
        for a in self.msgs.values():
            u = a["usage"]
            cc = u.get("cache_creation_input_tokens", 0)
            cc1h = u.get("cache_1h", 0)
            prev = self.ts_by_uuid.get(a["parent"])
            first_tool = a["tools"][0] if a["tools"] else None
            traces.append(dict(
                id=a["id"], run_id=a["run_id"], timestamp=ts(a["ts"]),
                action="tool_use" if a["tools"] else ("error" if a["error"] else "respond"),
                tool_input=json.dumps(first_tool.get("input")) if first_tool else None,
                claude_response="\n".join(a["text"]) or None,
                tool_calls=json.dumps([{"id": t["id"], "name": t.get("name")} for t in a["tools"]]),
                tool_name=first_tool.get("name") if first_tool else None,
                thinking="\n".join(a["thinking"]) or None, session_id=a["session_id"], agent_id=a["agent_id"],
                is_sidechain=a["sidechain"], uuid=a["uuid"], parent_uuid=a["parent"], cwd=a["cwd"],
                git_branch=a["branch"], source_file=a["source_file"], source_line=a["source_line"]))
            if a["model"] == "<synthetic>":  # written by Claude Code itself, not a model request
                continue
            usd = estimate_cost(a["model"], u.get("input_tokens", 0), cc - cc1h, cc1h,
                                u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0))
            apis.append(dict(
                id=a["id"], run_id=a["run_id"], started_at=ts(a["ts"]),
                latency_ms=int((ts(a["ts"]) - ts(prev)).total_seconds() * 1000) if prev else None,
                model=a["model"], request_id=a["request_id"], stop_reason=a["stop"],
                input_tokens=u.get("input_tokens"), cache_creation_input_tokens=u.get("cache_creation_input_tokens"),
                cache_creation_1h_tokens=u.get("cache_1h"), cache_read_input_tokens=u.get("cache_read_input_tokens"),
                output_tokens=u.get("output_tokens"), estimated_cost_usd=usd,
                price_source=PRICE_SOURCE if usd is not None else None, error=a["error"],
                session_id=a["session_id"], agent_id=a["agent_id"], records=a["records"]))
        tcalls = [self.tool_row(t) for t in self.tools.values()]
        # A commit can come late in a session, so sibling checkouts are known only now.
        self.proven = self.proven_checkouts(tcalls)
        for t, call in zip(self.tools.values(), tcalls):
            call["in_repo"] = self.in_repo(call["cwd"])
            touch = self.touch_row(t, call)
            if touch:
                touches.append(touch)
        sessions = list(self.sessions.values())
        bridges = [dict(session_id=s, bridge_id=b) for s, b in sorted(self.bridges)]
        return dict(sessions=sessions, session_bridges=bridges, agent_runs=list(self.runs.values()),
                    agents=list(self.agents.values()), agent_traces=traces, api_calls=apis,
                    tool_calls=tcalls, file_touches=touches)

    def proven_checkouts(self, calls: list[dict]) -> set[str]:
        """Sibling directories where a git commit call of this session printed a commit of
        this repo: checkouts of it, even when git no longer lists them as worktrees. The
        commit must have run in the sibling (PathMap.commit_dir), not only been started from it."""
        index, found = self.paths.index, set()
        for c in calls:
            if c["cwd"] and any(index.has_commit(h) for h in c["commit_hashes"] or ()):
                cwd = self.paths.normalise(c["cwd"], None)
                sib = self.paths.sibling(cwd)
                where = self.paths.commit_dir(json.loads(c["tool_input"]).get("command"), cwd)
                if sib is not None and where is not None and self.paths.sibling(where) == sib:
                    found.add(sib)
        return found

    def in_repo(self, cwd: str | None) -> bool:
        """Whether a call ran inside the repo or a checkout of it beside it (see PathMap.checkout)."""
        if not cwd:
            return False
        p = self.paths.normalise(cwd, None)
        return self.paths.inside(p) or self.paths.checkout(p, self.proven) is not None

    def tool_row(self, t: dict) -> dict:
        """The tool_calls row, without in_repo, which rows() sets once the session's checkouts are known."""
        command = t["input"].get("command") if t["tool_name"] == "Bash" else None
        is_commit = isinstance(command, str) and GIT_COMMIT.search(command) is not None
        row = dict(id=t["id"], run_id=t["run_id"], tool_name=t["tool_name"], tool_call_id=t["id"],
                   tool_input=json.dumps(t["input"]), started_at=ts(t["started_at"]),
                   message_id=t["message_id"], session_id=t["session_id"], agent_id=t["agent_id"],
                   cwd=t["cwd"], is_git_commit=is_commit,
                   commit_hashes=[] if is_commit else None,
                   source_file=t["source_file"], source_line=t["source_line"], has_result=False)
        res = self.results.get(t["id"])
        if res is None:
            return row
        rec, blk, tur = res
        body = result_text(blk.get("content"))
        ended = ts(rec.get("timestamp"))
        row.update(has_result=True, ended_at=ended, success=not blk.get("is_error"), result_chars=len(body),
                   output_summary=body[:SUMMARY_CHARS],
                   duration_ms=int((ended - row["started_at"]).total_seconds() * 1000) if ended else None,
                   truncated=bool(tur and (tur.get("truncated") or tur.get("persistedOutputPath"))))
        if tur and isinstance(tur.get("file"), dict) and tur["file"].get("numLines") is not None:
            row["output_rows"] = tur["file"]["numLines"]
        if blk.get("is_error"):
            row["error_type"] = rec.get("toolDenialKind") or ("interrupted" if tur and tur.get("interrupted")
                                                              else "tool_error")
            row["error"] = body[:SUMMARY_CHARS]
        if is_commit:
            stdout = tur.get("stdout") if tur else None
            found = COMMIT_LINE.findall(body) + COMMIT_LINE.findall(stdout if isinstance(stdout, str) else "")
            row["commit_hashes"] = list(dict.fromkeys(found))
        return row

    def touch_row(self, t: dict, call: dict) -> dict | None:
        kind = FILE_TOOLS.get(t["tool_name"])
        path = (t["input"].get("file_path") or t["input"].get("notebook_path")) if kind else None
        if not isinstance(path, str) or not path:
            return None
        res = self.results.get(t["id"])
        tur = res[2] if res else None
        return dict(tool_call_id=t["id"], file_path=path,
                    rel_path=self.paths.rel_path(path, t["cwd"], self.proven), kind=kind,
                    write_type=tur.get("type") if tur and kind == "write" else None,
                    run_id=t["run_id"], session_id=t["session_id"], agent_id=t["agent_id"],
                    started_at=call["started_at"], success=call.get("success"))

    def belongs(self, origin: str, entered: bool, rows: dict[str, list[dict]]) -> bool:
        """Whether a session started outside recorded_root worked on this repo, not a neighbour
        or other work that only passed through it. A sibling directory named like the repo is
        evidence only as a checkout (PathMap.checkout); a file name it shares with the repo is not.

        A session whose cwd never entered the repo or a checkout of it worked from somewhere
        else (above it, beside it in a sibling that is not a checkout, or anywhere), where it
        may have worked on any project: only a
        change to the repo is evidence, a successful edit-tool write to one of its files or a commit
        of it printed by its own git commit. Reading a file of the repo, or naming it, is not."""
        index = self.paths.index
        if self.paths.checkout(origin, self.proven) is not None:
            return True
        if any(t["success"] is True and t["rel_path"] is not None and (entered or t["kind"] != "read")
               for t in rows["file_touches"]):
            return True
        return any(index.has_commit(h) for c in rows["tool_calls"] for h in c["commit_hashes"] or ())


def load(con: duckdb.DuckDBPyConnection, project: Project) -> None:
    """Fill the transcript tables from every session under project.transcripts that worked on the repo.

    Streams one session file at a time, together with its subagent files, and
    flushes its rows with store.upsert, so memory stays bounded. Run-level and
    session-level numbers are left to ingest's SQL step. A malformed line or meta file
    is skipped, and the count of them is reported in one line on stderr.
    """
    if not project.transcripts.is_dir():
        return
    paths = PathMap(project.recorded_root, RepoIndex(project.repo))
    seen: set[str] = set()
    # Each INSERT costs milliseconds whatever its size, so sessions are pooled up to
    # FLUSH_ROWS rows. Keyed by primary key: a later session's row replaces an earlier one,
    # as INSERT OR REPLACE would, and no batch holds a key twice.
    pending: dict[str, dict[tuple, dict]] = {t: {} for t in TABLES}
    held = 0
    skipped: dict[str, int] = {}
    for path, origin, entered in candidates(project, paths):
        s = Session(project, paths, seen)
        s.load(path)
        rows = s.rows()
        if origin is not None and not s.belongs(origin, entered, rows):
            continue
        seen |= s.new
        skipped.update(s.skipped)
        for table, batch in rows.items():
            key = schema.key(table)
            for r in batch:
                pending[table][tuple(r.get(k) for k in key)] = r
            held += len(batch)
        if held >= FLUSH_ROWS:
            flush(con, pending)
            held = 0
    flush(con, pending)
    if skipped:
        print(f"echtpy: skipped {sum(skipped.values())} malformed line(s) in {len(skipped)} transcript file(s)",
              file=sys.stderr)


def flush(con: duckdb.DuckDBPyConnection, pending: dict[str, dict[tuple, dict]]) -> None:
    for table, batch in pending.items():
        store.upsert(con, table, batch.values())
        batch.clear()
