"""The privacy gate: proof that a directory about to be published holds no secret and no private data.

Every file under the given paths is read in full and nothing is skipped silently: text line by
line, Parquet cell by cell (nested lists and structs walked), a Relate file property by property,
a git bundle object by object (every object in its pack, whether or not a ref reaches it: every
blob, every path name, checked as part of its whole path from the repo root, commit and tag
messages, authors and committers, ref names). The raw bytes of every Parquet, Relate and bundle
file are searched as well, for the credential formats, the exact secrets and the private words,
because bytes no reader returns (a deleted graph record, bytes slipped in before a Parquet footer)
are still published. A file the gate cannot read is itself a finding, "unscannable", because the
gate cannot vouch for it; data holding a NUL byte counts as binary, so UTF-16 text is unscannable
rather than misread, and a .bundle file that does not start with a git bundle header is
unscannable, since git would follow it elsewhere. Text is checked as written and again after each
pass of JSON string unescaping, until a pass changes nothing, since transcript lines hold JSON
inside JSON strings; an escaped surrogate pair decodes as one character. Every name is checked as
part of its whole path below the scan root, since demo/Users/alice is a home path although no one
name is.

A finding never carries what it found in full: a secret is shown as its kind and its length, never
a character of it, an exact secret only as the name of its variable, a private word only as its length. An
exact secret is the value of a variable named with --secret-env: any 20 characters in a row of it
count, so a key printed with its ends cut off is found too. Home
paths and emails are shown, because the reader needs them to fix the source, but with any secret or
private word inside them masked the same way, in every unescaped form of the text: a secret found
only after unescaping is also masked in the escaped characters it came from. File, column and ref
names are masked the same way, and control characters are printed as escapes. The command line
refuses to run (exit 2) when a variable named with --secret-env is unset or shorter than MIN_EXACT,
since it could not look for it, and when a path to scan does not exist.

Stated limits. A secret split across two lines (or across two values) is not found. A secret that
is base64, hex, compressed or otherwise encoded is not found, except that JSON string escapes are
undone. Inside a binary file, and in the raw-bytes pass, only the ASCII credential formats, the
exact secrets and the private words are looked for; home paths and emails only in what the readers
return. Compressed bytes are not unpacked, so the raw-bytes pass finds only what is stored plain.
A credential format is matched only where a word starts, so one glued to a letter or digit before
it is not found by its shape. The credential formats are the well-known ones listed in
SECRET_PATTERNS; a key with no known shape is found only when it is given as an exact secret
through its environment variable. A URL password with an unescaped / ? # " ' < > , { } [ ] ( )
or space in it is cut there, so its tail can show as an email.
"""
import bisect
import errno
import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import relate

from echtpy import store

# A key starts where a word starts: "task-" and "desk-" followed by an id are not keys.
START = r"(?<![A-Za-z0-9])"
# Built from pieces, so this file holds nothing a push scanner reads as a key.
SECRET_PATTERNS = [
    ("anthropic", START + r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    ("openai", START + r"sk-(?:(?:proj|svcacct|admin)-[A-Za-z0-9_\-]{20,}|[A-Za-z0-9]{32,})"),
    ("aws", r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])"),
    ("github", START + r"(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
    ("slack", START + r"xox[bpars]-[A-Za-z0-9\-]{10,}"),
    ("google", START + r"AIza[0-9A-Za-z_\-]{35}"),
    ("stripe", START + r"(?:sk|rk)_live_[0-9A-Za-z]{16,}"),
    ("private-key", "-{5}BEGIN[A-Z ]* PRIVATE" + r" KEY-{5}"),
    ("jwt", START + r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    # scheme://user:password@host, the password running to the last '@' of the authority. The user
    # may hold '@' (an address as user name). Nothing crosses a character that ends an authority
    # or a quoted value, so a later address on the line is not taken for the end of a password.
    # Without this rule the email rule would show the password.
    ("url-password", r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s/?#\"'<>,{}\[\]():]*:"
                     r"([^\s/?#\"'<>,{}\[\]()]+)@"),
    # As a header line, a JSON member or a Python dict item: "authorization": "bearer ...".
    # A token has a digit in it: "Bearer YOUR_TOKEN_HERE" in documentation is not one.
    ("bearer", r"(?i:authorization)[\"']?\s*[:=,]\s*[\"']?(?i:bearer)\s+"
               r"((?=[A-Za-z._~+/=\-]*[0-9])[A-Za-z0-9._~+/=\-]{16,})"),
]
SECRETS = [(name, re.compile(p)) for name, p in SECRET_PATTERNS]
SECRETS_BYTES = [(name, re.compile(p.encode())) for name, p in SECRET_PATTERNS]

HOME_PATHS = [
    re.compile(r"/Users/[A-Za-z0-9._\-]+"),
    re.compile(r"/home/(?!dev(?![A-Za-z0-9._\-]))[A-Za-z0-9._\-]+"),
    re.compile(r"[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/)[A-Za-z0-9._\-]+"),
    # A Claude Code transcript folder: the start directory with "/" and "." as "-". Not after a
    # word or a lone dash ("go-home-now", "--home-dir"), but after a drive ("C--Users-bob").
    re.compile(r"(?:(?<![A-Za-z0-9_\-])|(?<=[A-Za-z]-))-(?:Users|home(?!-dev(?![A-Za-z0-9_])))-[A-Za-z0-9_]+"),
]
# A dot-separated domain ending in letters: "name@1.2.3" and decorators are not addresses.
EMAIL = re.compile(r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@(?:[A-Za-z0-9\-]+\.)+[A-Za-z]{2,}(?![A-Za-z0-9\-])")
ALWAYS_ALLOWED_EMAILS = ["noreply@anthropic.com", "*@echtpy.invalid", "*@example.invalid",
                         "*@example.com", "*@example.org"]

# json.dumps writes a character outside the BMP as two \u escapes, a surrogate pair: the two are one
# escape, so they decode to one character and a private word holding an emoji is still found.
JSON_ESCAPE = re.compile(r'\\(u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|["\\/bfnrt])')
BUNDLE_HEADERS = (b"# v2 git bundle\n", b"# v3 git bundle\n")
MIN_EXACT = 16
EXACT_PART = 20  # Claude Code keeps the last 20 characters of a key as its id.

GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}


@dataclass(frozen=True)
class Finding:
    path: str
    where: str
    rule: str
    shown: str


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    scanned: dict[str, int] = field(default_factory=lambda: dict.fromkeys(
        ["files", "text_lines", "parquet_cells", "graph_values", "git_objects"], 0))


def mask(name: str, s: str | bytes) -> str:
    # Its kind and length, never a character of it: any prefix shows a short password whole.
    return f"{name}, {len(s)} characters"


def word_mask(s: str) -> str:
    # A private word is often short, so even its first 6 characters can be all of it.
    return f"{len(s)} characters"


CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def printable(s: str) -> str:
    """s with control characters and lone surrogates written as escapes: a file name with a
    newline in it could otherwise print a line that reads as the gate's own verdict."""
    return CONTROL.sub(lambda m: f"\\u{ord(m[0]):04x}", s)


def decode(data: bytes) -> str | None:
    """data as UTF-8 text, or None for binary. UTF-16 decodes as UTF-8 through its NUL bytes."""
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def unescaped(s: str) -> list[str]:
    """s, then s with its JSON string escapes undone, again and again until nothing changes.

    Each pass that changes the text makes it shorter, so the loop ends."""
    out = [s]
    while True:
        nxt = JSON_ESCAPE.sub(lambda m: json.loads(f'"{m[0]}"'), out[-1])
        if nxt == out[-1]:
            return out
        out.append(nxt)


def origins(s: str) -> list[tuple[int, int]]:
    """For each character of s unescaped once, the span of s it came from."""
    spans, pos = [], 0
    for m in JSON_ESCAPE.finditer(s):
        spans += [(i, i + 1) for i in range(pos, m.start())]
        spans.append(m.span())
        pos = m.end()
    return spans + [(i, i + 1) for i in range(pos, len(s))]


Span = tuple[int, int, str]


def spread(variants: list[str], found: list[list[Span]]) -> list[list[Span]]:
    """found, with each span also marked in every other variant: in the characters it came from in
    the less unescaped variants, and in those it became in the more unescaped ones."""
    maps = [origins(v) for v in variants[:-1]]
    starts = [[a for a, _ in m] for m in maps]
    ends = [[b for _, b in m] for m in maps]
    out = [list(f) for f in found]
    for i, spans in enumerate(found):
        for a, b, label in spans:
            x, y = a, b
            for j in range(i - 1, -1, -1):
                x, y = maps[j][x][0], maps[j][y - 1][1]
                out[j].append((x, y, label))
            x, y = a, b
            for j in range(i, len(maps)):
                x, y = bisect.bisect_right(ends[j], x), bisect.bisect_left(starts[j], y)
                if x >= y:
                    break
                out[j + 1].append((x, y, label))
    return out


def masked(s: str, spans: list[Span]) -> str:
    """s with each span replaced by its label; overlapping spans become one."""
    out, pos = [], 0
    for a, b, label in sorted(spans):
        if a >= pos:
            out += [s[pos:a], label]
        pos = max(pos, b)
    out.append(s[pos:])
    return "".join(out)


class Scanner:
    def __init__(self, allow_emails: list[str], secret_envs: list[str], words: Path | None):
        self.report = Report()
        self.seen: set[Finding] = set()
        self.allowed = [p.lower() for p in ALWAYS_ALLOWED_EMAILS + list(allow_emails)]
        # (variable name, needles): every run of 20 characters of the value, so a key shown with
        # its ends cut off is found as surely as a whole one.
        self.exact: list[tuple[str, list[str]]] = []
        for name in secret_envs:
            value = os.environ.get(name)
            if value and len(value) >= MIN_EXACT:
                n = min(EXACT_PART, len(value))
                self.exact.append((name, sorted({value[i:i + n] for i in range(len(value) - n + 1)})))
        self.words = None
        self.words_bytes = None
        if words is not None:
            ws = [w.strip() for w in words.read_text().splitlines()]
            ws = [w for w in ws if w and not w.startswith("#")]
            if ws:
                alt = "|".join(re.escape(w) for w in sorted(ws, key=len, reverse=True))
                self.words = re.compile(rf"(?<!\w)(?:{alt})(?!\w)", re.IGNORECASE)
                alt_b = b"|".join(re.escape(w.encode()) for w in sorted(ws, key=len, reverse=True))
                self.words_bytes = re.compile(rb"(?<!\w)(?:" + alt_b + rb")(?!\w)", re.IGNORECASE)

    def hits(self, v: str):
        """Every secret, exact secret and private word in v: (start, end, label, rule, shown)."""
        for name, rx in SECRETS:
            for m in rx.finditer(v):
                yield (*m.span(), f"<secret: {mask(name, m[0])}>", "secret", mask(name, m[m.lastindex or 0]))
        for name, needles in self.exact:
            for needle in needles:
                i = v.find(needle)
                while i != -1:
                    yield i, i + len(needle), f"<{name}>", "exact-secret", name
                    i = v.find(needle, i + 1)
        if self.words is not None:
            for m in self.words.finditer(v):
                yield (*m.span(), f"<private word, {word_mask(m[0])}>", "private-word", word_mask(m[0]))

    def marked(self, s: str) -> tuple[list[str], list[tuple[str, str]]]:
        """Every unescaped form of s with its secrets and private words masked, and the
        (rule, shown) of each one found. One found after unescaping is masked in the escaped
        characters it came from as well."""
        variants = unescaped(s)
        found: list[list[Span]] = []
        rules: list[tuple[str, str]] = []
        for v in variants:
            hits = list(self.hits(v))
            found.append([h[:3] for h in hits])
            rules += [h[3:] for h in hits]
        if any(found):
            found = spread(variants, found)
        return [masked(v, spans) for v, spans in zip(variants, found)], rules

    def redact(self, s: str) -> str:
        """s as it may be printed: a file or column name can itself be the secret."""
        return printable(self.marked(s)[0][0])

    def add(self, path: Path | str, where: str, rule: str, shown: str) -> None:
        f = Finding(self.redact(str(path)), self.redact(where), rule, printable(shown))
        if f not in self.seen:
            self.seen.add(f)
            self.report.findings.append(f)

    def text(self, s: str, path: Path | str, where: str) -> None:
        variants, rules = self.marked(s)
        for rule, shown in rules:
            self.add(path, where, rule, shown)
        # Home paths and emails are shown, so they are looked for only after every secret and
        # private word is masked in every variant: a token can be the user of a URL or the name of
        # a home, and an escape inside it hides it from the variant that shows the address.
        for v in variants:
            for rx in HOME_PATHS:
                for m in rx.finditer(v):
                    self.add(path, where, "home-path", re.sub(r"\\+", r"\\", m[0]))
            for m in EMAIL.finditer(v):
                if not any(fnmatch.fnmatchcase(m[0].lower(), p) for p in self.allowed):
                    self.add(path, where, "email", m[0])

    def lines(self, text: str, path: Path | str, where: str) -> int:
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
        for i, line in enumerate(lines, 1):
            self.text(line, path, f"{where}line {i}")
        return len(lines)

    def binary(self, data: bytes, path: Path | str, where: str) -> None:
        """Fail closed on bytes the gate cannot read, but still name any key inside them."""
        self.add(path, where or "file", "unscannable", "not UTF-8 text")
        self.raw(data, path, where or "file")

    def raw(self, data: bytes, path: Path | str, where: str) -> None:
        for name, rx in SECRETS_BYTES:
            for m in rx.finditer(data):
                self.add(path, where, "secret", mask(name, m[m.lastindex or 0]))
        for name, needles in self.exact:
            if any(needle.encode() in data for needle in needles):
                self.add(path, where, "exact-secret", name)
        if self.words_bytes is not None:
            for m in self.words_bytes.finditer(data):
                self.add(path, where, "private-word", word_mask(m[0].decode("utf-8", "replace")))

    def value(self, v, path: Path, where: str) -> int:
        """Scan one value from a table or graph, walking into lists and maps. Returns values seen."""
        if v is None:
            return 0
        if isinstance(v, dict):
            return sum(self.value(k, path, where) + self.value(x, path, where) for k, x in v.items())
        if isinstance(v, (list, tuple)):
            return sum(self.value(x, path, where) for x in v)
        if isinstance(v, (bytes, bytearray, memoryview)):
            b = bytes(v)
            t = decode(b)
            if t is None:
                self.binary(b, path, where)
            else:
                self.text(t, path, where)
            return 1
        self.text(str(v), path, where)
        return 1

    def file(self, path: Path) -> None:
        self.report.scanned["files"] += 1
        try:
            data = path.read_bytes()
        except OSError as e:
            return self.add(path, "file", "unscannable", f"could not be read: {type(e).__name__}")
        readers = {".parquet": self.parquet, ".rl": self.graph, ".bundle": self.bundle}
        if path.suffix in readers:
            self.raw(data, path, "raw bytes")
            if path.suffix == ".bundle" and not data.startswith(BUNDLE_HEADERS):
                # git clones a gitfile ("gitdir: ...") or a repository path from wherever it points.
                return self.add(path, "file", "unscannable", "not a git bundle")
            try:
                readers[path.suffix](path)
            except (duckdb.Error, relate.Error, subprocess.CalledProcessError, ValueError) as e:
                # Only the error's type: its message could quote the content.
                self.add(path, "file", "unscannable", f"could not be read: {type(e).__name__}")
            return
        text = decode(data)
        if text is None:
            return self.binary(data, path, "")
        self.report.scanned["text_lines"] += self.lines(text, path, "")

    def parquet(self, path: Path) -> None:
        # A copy under a plain name: DuckDB reads a name holding *, ? or [ as a pattern, which can
        # match other files and never this one.
        with tempfile.TemporaryDirectory(prefix="echtpy-gate-") as tmp:
            copy = Path(tmp) / "table.parquet"
            shutil.copyfile(path, copy)
            self.parquet_copy(copy, path)

    def parquet_copy(self, copy: Path, path: Path) -> None:
        con = duckdb.connect()
        try:
            name = store.literal(str(copy))
            src = f"read_parquet({name}, file_row_number=true)"
            cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet({name})").fetchall()]
            for k, v in con.execute(f"SELECT key, value FROM parquet_kv_metadata({name})").fetchall():
                self.report.scanned["parquet_cells"] += self.value([k, v], path, "file metadata")
            for col in cols:
                self.text(col, path, "column name")
                q = '"' + col.replace('"', '""') + '"'
                cur = con.execute(f"SELECT file_row_number, {q} FROM {src} WHERE {q} IS NOT NULL")
                while batch := cur.fetchmany(2048):
                    for row, v in batch:
                        self.report.scanned["parquet_cells"] += self.value(v, path, f"column {col} row {row + 1}")
        finally:
            con.close()

    def graph(self, path: Path) -> None:
        # A copy, so whatever opening does beside the file happens in a temporary directory.
        with tempfile.TemporaryDirectory(prefix="echtpy-gate-") as tmp:
            copy = Path(tmp) / path.name
            shutil.copyfile(path, copy)
            g = relate.connect(str(copy), read_only=True)
            try:
                for kind, q in [("node", "MATCH (n) RETURN elementId(n) AS id, labels(n) AS names, properties(n) AS p"),
                                ("relationship", "MATCH ()-[r]->() RETURN elementId(r) AS id, [type(r)] AS names, properties(r) AS p")]:
                    for r in g.execute(q):
                        where = f"{kind} {':'.join(r['names'])} {r['id']}"
                        for name in r["names"]:
                            self.text(name, path, where)
                        for key, v in r["p"].items():
                            self.text(key, path, f"{where} property name")
                            self.report.scanned["graph_values"] += self.value(v, path, f"{where} property {key}")
            finally:
                g.close()

    def bundle(self, path: Path) -> None:
        with tempfile.TemporaryDirectory(prefix="echtpy-gate-") as tmp:
            repo = Path(tmp) / "repo.git"
            env = {**os.environ, **GIT_ENV}
            subprocess.run(["git", "clone", "-q", "--mirror", str(path.resolve()), str(repo)],
                           env=env, check=True, capture_output=True)

            def git(*args: str, stdin: bytes | None = None) -> bytes:
                return subprocess.run(["git", *args], cwd=repo, env=env, input=stdin,
                                      check=True, capture_output=True).stdout

            for ref in git("for-each-ref", "--format=%(refname)").decode("utf-8", "replace").splitlines():
                self.text(ref, path, "ref")
            hash_len = 32 if git("rev-parse", "--show-object-format").strip() == b"sha256" else 20
            seen_at: dict[str, str] = {}
            for line in git("rev-list", "--objects", "--all").decode("utf-8", "replace").splitlines():
                sha, _, name = line.partition(" ")
                seen_at.setdefault(sha, name)
            # Every object in the pack, not only those a ref reaches: a bundle whose header leaves
            # out a ref still publishes that ref's objects.
            out = git("cat-file", "--batch", "--batch-all-objects")
            trees: dict[str, list[tuple[str, str]]] = {}
            pos = 0
            while pos < len(out):
                nl = out.index(b"\n", pos)
                sha, kind, size = out[pos:nl].decode().split()
                body = out[nl + 1:nl + 1 + int(size)]
                pos = nl + 1 + int(size) + 1
                self.report.scanned["git_objects"] += 1
                self.git_object(path, sha, kind, body, seen_at.get(sha, "(no ref reaches it)"), hash_len,
                                trees)
            # Each name is checked as part of its whole path, walked down from every tree no other
            # tree lists: commit trees, reachable or not, and any tree whose parent is not in the
            # pack. Git shares one subtree object between directories with the same content, so a
            # tree is visited once per path, not once per sha, or /Users/alice would hide behind
            # /x/alice.
            children = {c for entries in trees.values() for _, c in entries}
            stack = [(t, "") for t in trees if t not in children]
            done: set[tuple[str, str]] = set()
            while stack:
                t, pre = stack.pop()
                if (t, pre) in done:
                    continue
                done.add((t, pre))
                for name, child in trees[t]:
                    self.text(pre + "/" + name, path, f"tree {t[:12]} entry")
                    if child in trees:
                        stack.append((child, pre + "/" + name))

    def git_object(self, path: Path, sha: str, kind: str, body: bytes, name: str, hash_len: int,
                   trees: dict[str, list[tuple[str, str]]]) -> None:
        if kind == "tree":
            # Kept, not checked here: bundle() checks each name as part of its whole path.
            entries = []
            i = 0
            while i < len(body):
                nul = body.index(b"\0", i)
                entry = body[body.index(b" ", i) + 1:nul]
                entries.append((entry.decode("utf-8", "replace"), body[nul + 1:nul + 1 + hash_len].hex()))
                i = nul + 1 + hash_len
            trees[sha] = entries
        elif kind == "blob":
            where = f"blob {sha[:12]} at {name} "
            text = decode(body)
            if text is None:
                self.binary(body, path, where.rstrip())
            else:
                self.lines(text, path, where)
        else:
            # Commits and tags: author, committer, tagger, tag name and message. One written in
            # another encoding (git allows UTF-16 with an "encoding" header) cannot be read as
            # text, so it is unscannable like any binary.
            text = decode(body)
            if text is None:
                self.binary(body, path, f"{kind} {sha[:12]}")
            else:
                self.lines(text, path, f"{kind} {sha[:12]} ")

    def walk(self, root: Path) -> None:
        if not os.path.lexists(root):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(root))
        base = Path(os.path.abspath(root)).parent
        self.entry(root, base)
        if root.is_dir() and not root.is_symlink():
            for dirpath, dirnames, filenames in os.walk(root, onerror=self.walk_error):
                dirnames.sort()
                for name in dirnames + sorted(filenames):
                    self.entry(Path(dirpath) / name, base)

    def walk_error(self, e: OSError) -> None:
        self.add(e.filename, "directory", "unscannable", "could not be listed")

    def entry(self, p: Path, base: Path) -> None:
        # The path from the scan root's own name down, as it will be published.
        self.text("/" + Path(os.path.abspath(p)).relative_to(base).as_posix(), p, "path")
        if p.is_symlink():
            # A link can point anywhere, so it is not followed and cannot be vouched for.
            self.add(p, "name", "unscannable", "symbolic link")
            self.text(os.readlink(p), p, "link target")
        elif p.is_file():
            self.file(p)
        elif not p.is_dir():
            self.add(p, "name", "unscannable", "not a regular file")


def require_secrets(names: list[str]) -> None:
    """Refuse to vouch for a directory when a secret to look for is unknown: unset or too short."""
    for name in names:
        if len(os.environ.get(name, "")) < MIN_EXACT:
            raise SystemExit(f"echtpy gate: {name} is unset or shorter than {MIN_EXACT} characters, "
                             "so its value cannot be looked for; set it or name another with --secret-env")


def scan(paths: list[Path], allow_emails: list[str], secret_envs: list[str], words: Path | None) -> Report:
    """Scan every file under paths. A path that does not exist raises FileNotFoundError."""
    s = Scanner(allow_emails, secret_envs, words)
    for p in paths:
        s.walk(Path(p))
    return s.report


def render(report: Report) -> str:
    lines = [f"{f.path}: {f.where}: {f.rule}: {f.shown}" for f in report.findings]
    counts = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in report.scanned.items())
    verdict = "failed" if report.findings else "passed"
    lines.append(f"gate {verdict}: {len(report.findings)} findings; scanned {counts}")
    return "\n".join(lines)
