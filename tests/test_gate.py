"""The privacy gate's proof: it passes a clean demo-shaped directory and fails on every planted secret.

Every fake secret is built at run time from pieces, so no key-shaped literal is in this file.
"""
import base64
import json
import os
import random
import shutil
import string
import subprocess
import time
from pathlib import Path

import duckdb
import pytest
import relate

import fixture
from echtpy import cli, gate, store

ALNUM = string.ascii_letters + string.digits
ENV = "ECHTPY_GATE_TEST_SECRET"


def rand(n: int, alphabet: str = ALNUM, seed: int = 0) -> str:
    return "".join(random.Random(seed * 1000 + n).choices(alphabet, k=n))


def anthropic_key() -> str:
    return "sk-" + "ant-" + "api03-" + rand(90, string.ascii_letters, 1)


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "echtpy demo", "GIT_AUTHOR_EMAIL": "demo@echtpy.invalid",
           "GIT_COMMITTER_NAME": "echtpy demo", "GIT_COMMITTER_EMAIL": "demo@echtpy.invalid"}
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout


@pytest.fixture(scope="module")
def clean(tmp_path_factory) -> Path:
    """A demo/ directory laid out as it will be committed, built once from the invented fixture."""
    root = tmp_path_factory.mktemp("gate")
    fx = fixture.build(root / "src")
    demo = root / "demo"
    demo.mkdir()
    cli.main(["--repo", str(fx.repo), "--store", str(demo / ".echtpy"), "--log", str(fx.log),
              "--transcripts", str(fx.transcripts), "--recorded-root", fx.recorded_root, "ingest", "--json"])
    git(fx.repo, "bundle", "create", str(demo / "app.bundle"), "--all")
    shutil.copytree(fx.transcripts, demo / "transcripts")
    shutil.copytree(fx.log, demo / ".echtpy-log")
    (demo / "recorded.json").write_text(json.dumps({"recorded_root": "/work/tally"}) + "\n")
    return demo


@pytest.fixture
def demo(clean, tmp_path) -> Path:
    d = tmp_path / "demo"
    shutil.copytree(clean, d, symlinks=True)
    return d


def scan(*paths: Path, allow_emails=(), secret_envs=(), words=None) -> gate.Report:
    return gate.scan(list(paths), list(allow_emails), list(secret_envs), words)


def assert_found(report: gate.Report, rule: str, path: Path, *planted: str) -> None:
    """A finding with this rule names this path, and nothing the gate returns shows a planted value."""
    assert any(f.rule == rule and f.path == str(path) for f in report.findings), gate.render(report)
    text = gate.render(report) + "".join(f.path + f.where + f.rule + f.shown for f in report.findings)
    for p in planted:
        assert p not in text


def transcript(demo: Path) -> Path:
    return next(p for p in sorted((demo / "transcripts").glob("*/*.jsonl")))


def append(path: Path, line: str) -> None:
    with path.open("a") as f:
        f.write(line + "\n")


def rewrite_parquet(path: Path, select: str) -> None:
    tmp = path.with_suffix(".tmp")
    con = duckdb.connect()
    con.execute(f"COPY ({select.format(src=f'read_parquet({store.literal(str(path))})')}) "
                f"TO {store.literal(str(tmp))} (FORMAT parquet)")
    con.close()
    os.replace(tmp, path)


def rebundle(demo: Path, tmp_path: Path, change) -> None:
    """Clone the demo's bundle, let change() commit to it, and write the bundle back."""
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(demo / "app.bundle"), str(work))
    change(work)
    (demo / "app.bundle").unlink()
    git(work, "bundle", "create", str(demo / "app.bundle"), "--all")


def test_clean_demo_passes_and_every_kind_was_looked_at(demo):
    start = time.perf_counter()
    report = scan(demo)
    elapsed = time.perf_counter() - start
    assert report.findings == [], gate.render(report)
    assert all(n > 0 for n in report.scanned.values()), report.scanned
    assert gate.render(report).startswith("gate passed: 0 findings")
    print(f"fixture demo scanned in {elapsed:.3f} s: {report.scanned}")


def test_missing_path_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        scan(tmp_path / "nowhere")


def test_key_in_transcript_line(demo):
    key = anthropic_key()
    t = transcript(demo)
    append(t, json.dumps({"type": "user", "message": {"role": "user", "content": f"use {key}"}}))
    report = scan(demo)
    assert_found(report, "secret", t, key)
    assert f"secret: anthropic, {len(key)} characters" in gate.render(report)


def test_key_in_json_string_nested_in_json_string(demo):
    key = anthropic_key()
    # The first letter as a \u escape inside the inner JSON, so only unescaping reveals the key.
    inner = '{"text": "\\u0073' + key[1:] + '"}'
    t = transcript(demo)
    append(t, json.dumps({"type": "user", "toolUseResult": {"stdout": inner}}))
    assert key not in t.read_text()
    assert_found(scan(demo), "secret", t, key)


def test_key_in_error_log(demo):
    key = anthropic_key()
    log = demo / ".echtpy-log" / "errors.jsonl"
    append(log, json.dumps({"id": "err_00000000e5", "message": f"bad key {key}", "frames": []}))
    assert_found(scan(demo), "secret", log, key)


def test_key_in_parquet_cell(demo):
    key = anthropic_key()
    p = demo / ".echtpy" / "tables" / "agent_runs.parquet"
    rewrite_parquet(p, f"SELECT * REPLACE (prompt || ' ' || {store.literal(key)} AS prompt) FROM {{src}}")
    report = scan(demo)
    assert_found(report, "secret", p, key)
    assert any(f.where.startswith("column prompt row ") for f in report.findings)


def test_key_in_parquet_list_value(demo):
    key = anthropic_key()
    p = demo / ".echtpy" / "tables" / "commits.parquet"
    rewrite_parquet(p, f"SELECT * REPLACE (list_append(parents, {store.literal(key)}) AS parents) FROM {{src}}")
    report = scan(demo)
    assert_found(report, "secret", p, key)
    assert any(f.where.startswith("column parents row ") for f in report.findings)


@pytest.mark.parametrize("kind,query", [
    ("node", "MATCH (s:Session) WITH s LIMIT 1 SET s.note = $v"),
    ("relationship", "MATCH ()-[r:MADE]->() WITH r LIMIT 1 SET r.notes = [$v]"),
])
def test_key_in_links_property(demo, kind, query):
    key = anthropic_key()
    rl = demo / ".echtpy" / "links.rl"
    g = relate.connect(str(rl))
    g.execute(query, {"v": key})
    g.close()
    report = scan(demo)
    assert_found(report, "secret", rl, key)
    assert any(f.where.startswith(kind) for f in report.findings)


def test_key_in_bundle_file_deleted_by_next_commit(demo, tmp_path):
    key = anthropic_key()

    def change(work):
        (work / "config.py").write_text(f"KEY = '{key}'\n")
        git(work, "add", "config.py")
        git(work, "commit", "-qm", "add config")
        git(work, "rm", "-q", "config.py")
        git(work, "commit", "-qm", "remove config")

    rebundle(demo, tmp_path, change)
    report = scan(demo)
    assert_found(report, "secret", demo / "app.bundle", key)
    assert any(f.where.startswith("blob ") and "config.py" in f.where for f in report.findings)


def test_key_in_bundle_commit_message(demo, tmp_path):
    key = anthropic_key()
    rebundle(demo, tmp_path, lambda w: git(w, "commit", "-q", "--allow-empty", "-m", f"rotate {key}"))
    report = scan(demo)
    assert_found(report, "secret", demo / "app.bundle", key)
    assert any(f.where.startswith("commit ") for f in report.findings)


def test_private_author_email_in_bundle(demo, tmp_path):
    email = "jane.roe" + "@" + "acme-internal.net"
    rebundle(demo, tmp_path, lambda w: git(w, "-c", f"user.email={email}", "commit", "-q", "--allow-empty",
                                           f"--author=Jane Roe <{email}>", "-m", "tidy"))
    report = scan(demo)
    assert_found(report, "email", demo / "app.bundle")
    assert any(f.shown == email and f.where.startswith("commit ") for f in report.findings)


def test_key_in_bundle_file_name(demo, tmp_path):
    key = anthropic_key()

    def change(work):
        (work / f"{key}.txt").write_text("x\n")
        git(work, "add", ".")
        git(work, "commit", "-qm", "add notes")

    rebundle(demo, tmp_path, change)
    report = scan(demo)
    assert_found(report, "secret", demo / "app.bundle", key)
    assert any(f.where.startswith("tree ") for f in report.findings)


def test_key_in_file_name_on_disk(demo):
    key = anthropic_key()
    (demo / "transcripts" / key).mkdir()
    # The finding's path is the secret itself, so it names the directory with the key masked.
    assert_found(scan(demo), "secret", demo / "transcripts" / f"<secret: {gate.mask('anthropic', key)}>", key)


def test_exact_secret_from_environment(demo, monkeypatch):
    value = rand(40, ALNUM, 7)
    monkeypatch.setenv(ENV, value)
    p = demo / ".echtpy" / "tables" / "agent_runs.parquet"
    rewrite_parquet(p, f"SELECT * REPLACE (prompt || {store.literal(value)} AS prompt) FROM {{src}}")
    notes = demo / "notes.txt"
    notes.write_text(f"key id {value[-20:]}\n")
    report = scan(demo, secret_envs=[ENV, "ECHTPY_GATE_TEST_UNSET"])
    assert_found(report, "exact-secret", p, value, value[:20], value[-20:])
    assert_found(report, "exact-secret", notes, value, value[:20], value[-20:])
    assert {f.shown for f in report.findings if f.rule == "exact-secret"} == {ENV}
    # Without the variable named, a key of no known shape is not found.
    assert scan(demo).findings == []


def test_home_paths(demo):
    notes = demo / "notes.txt"
    notes.write_text("cwd /home/dev/tally is the container's\n")
    assert scan(demo).findings == []
    notes.write_text("ran in /Users/alice/code and /home/bob/tally\n")
    report = scan(demo)
    assert {f.shown for f in report.findings if f.rule == "home-path"} == {"/Users/alice", "/home/bob"}
    assert_found(report, "home-path", notes)


def test_home_path_with_escaped_slashes(demo):
    t = transcript(demo)
    append(t, json.dumps({"cwd": "\\/Users\\/alice\\/code"}))
    report = scan(demo)
    assert_found(report, "home-path", t)
    assert any(f.shown == "/Users/alice" for f in report.findings)


def test_emails(demo):
    notes = demo / "notes.txt"
    ok = ["noreply" + "@anthropic.com", "demo" + "@echtpy.invalid", "a" + "@example.invalid",
          "b" + "@example.com", "c" + "@example.org", "dave" + "@partner.test"]
    notes.write_text("\n".join(ok) + "\n@property\nrelate-db@1.5.0\nself.x @dataclass\n")
    assert scan(demo, allow_emails=["*@PARTNER.test"]).findings == []
    assert_found(scan(demo), "email", notes)
    bad = "carol" + "@acme-widgets.net"
    append(notes, f"from {bad}")
    report = scan(demo, allow_emails=["*@partner.test"])
    assert [f.shown for f in report.findings] == [bad]
    assert_found(report, "email", notes)


def test_private_word(demo, tmp_path):
    words = tmp_path / "words.txt"
    words.write_text("# private names\n\nzanzibarco\n")
    t = transcript(demo)
    append(t, json.dumps({"content": "deploy Zanzibarco now"}))
    append(t, json.dumps({"content": "zanzibarcoish is another word"}))
    report = scan(demo, words=words)
    assert_found(report, "private-word", t, "Zanzibarco", "zanzibarco")
    assert [f.shown for f in report.findings] == ["10 characters"]


@pytest.mark.parametrize("levels", [1, 2])
def test_private_word_with_escaped_surrogate_pair(tmp_path, levels):
    # json.dumps writes the emoji as a surrogate pair, two \u escapes: they are one character.
    word = "Zoë\U0001F600"
    words = tmp_path / "words.txt"
    words.write_text(word + "\n", encoding="utf-8")
    text = json.dumps({"m": f"met {word}"})
    if levels == 2:
        text = json.dumps(text)
    assert "ud83d" in text and "ude00" in text
    published = tmp_path / "out"
    published.mkdir()
    (published / "log.jsonl").write_text(text + "\n")
    report = scan(published, words=words)
    assert [(f.rule, f.shown) for f in report.findings] == [("private-word", "4 characters")]
    escaped = gate.Scanner([], [], words).marked(text)[0][0]
    assert "<private word, 4 characters>" in escaped
    assert "ud83d" not in escaped
    # A lone high surrogate has no pair to join: it decodes alone, as before.
    lone = "\\ud83d x"
    variants, found = gate.Scanner([], [], words).marked(lone)
    assert (variants[-1], found) == ("\ud83d x", [])


def test_unknown_binary_is_unscannable(demo):
    b = demo / "image.bin"
    b.write_bytes(bytes([0xFF, 0xFE, 0x00, 0x01, 0x80]))
    report = scan(demo)
    assert [(f.rule, f.path) for f in report.findings] == [("unscannable", str(b))]


def test_key_in_binary_bytes(demo):
    key = anthropic_key()
    b = demo / "cache.bin"
    b.write_bytes(b"\xff\x00" + key.encode() + b"\x00\x80")
    report = scan(demo)
    assert_found(report, "unscannable", b, key)
    assert_found(report, "secret", b, key)


def jwt() -> str:
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part({'sub': 'demo', 'n': 1})}.{rand(43, ALNUM, 3)}"


# Each credential format, built from pieces at run time; the whole value must never be shown.
FORMATS = {
    "anthropic": lambda: anthropic_key(),
    "openai": lambda: "sk-" + rand(48),
    "openai-project": lambda: "sk-" + "proj-" + rand(64),
    "openai-service-account": lambda: "sk-" + "svcacct-" + rand(60),
    "openai-admin": lambda: "sk-" + "admin-" + rand(60),
    "aws-akia": lambda: "AK" + "IA" + rand(16, string.ascii_uppercase + string.digits),
    "aws-asia": lambda: "AS" + "IA" + rand(16, string.ascii_uppercase + string.digits),
    "github-ghp": lambda: "gh" + "p_" + rand(36),
    "github-gho": lambda: "gh" + "o_" + rand(36),
    "github-ghu": lambda: "gh" + "u_" + rand(36),
    "github-ghs": lambda: "gh" + "s_" + rand(36),
    "github-ghr": lambda: "gh" + "r_" + rand(36),
    "github-pat": lambda: "github" + "_pat_" + rand(22) + "_" + rand(59),
    "slack-xoxb": lambda: "xo" + "xb-" + rand(12, string.digits) + "-" + rand(24),
    "slack-xoxp": lambda: "xo" + "xp-" + rand(12, string.digits) + "-" + rand(24),
    "slack-xoxa": lambda: "xo" + "xa-" + rand(12, string.digits) + "-" + rand(24),
    "slack-xoxr": lambda: "xo" + "xr-" + rand(12, string.digits) + "-" + rand(24),
    "slack-xoxs": lambda: "xo" + "xs-" + rand(12, string.digits) + "-" + rand(24),
    "google": lambda: "AI" + "za" + rand(35),
    "stripe-secret": lambda: "sk" + "_live_" + rand(24),
    "stripe-restricted": lambda: "rk" + "_live_" + rand(24),
    "private-key-block": lambda: "-" * 5 + "BEGIN " + "RSA PRIVATE" + " KEY" + "-" * 5,
    "jwt": jwt,
}


@pytest.mark.parametrize("name", sorted(FORMATS))
def test_credential_format(tmp_path, name):
    secret = FORMATS[name]()
    f = tmp_path / "notes.txt"
    f.write_text(f"value: {secret}\n")
    assert_found(scan(f), "secret", f, secret)


def test_credential_format_bearer(tmp_path):
    token = rand(40, ALNUM, 5)
    f = tmp_path / "notes.txt"
    f.write_text(f"curl -H 'Authorization: Bearer {token}' https://api.example.com\n")
    report = scan(f)
    assert_found(report, "secret", f, token)
    assert [x.shown for x in report.findings] == ["bearer, 40 characters"]


@pytest.mark.parametrize("password", ["Z", "q7", "s3cr3t", "hunter2hunter2", "p@ss", "longpass@word"])
def test_a_finding_never_shows_a_character_of_a_password(tmp_path, password):
    # Any prefix of a short password is the whole password.
    f = tmp_path / "notes.txt"
    f.write_text("DATABASE_URL=postgres://app:" + password + "@db.example.com/shop\n")
    report = scan(f)
    assert_found(report, "secret", f, password, password[:4])
    assert [x.shown for x in report.findings] == [f"url-password, {len(password)} characters"]
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe postgres://app:" + password.encode() + b"@db.example.com/shop")
    report = scan(tmp_path / "blob.bin")
    assert_found(report, "secret", tmp_path / "blob.bin", password, password[:4])


@pytest.mark.parametrize("line, shown", [
    ('{"url":"https://u:p@a.com","email":"alice@corp.com"}',
     ["url-password, 1 characters", "alice@corp.com"]),
    ("https://u:p@a.com?to=alice@corp.com", ["url-password, 1 characters", "alice@corp.com"]),
    ('{"url":"http://localhost:8080","email":"alice@corp.com"}', ["alice@corp.com"]),
    ("http://localhost:80?u=sam@echtpy.invalid", []),
])
def test_url_password_stays_inside_the_authority(tmp_path, line, shown):
    # A later address on the same line is not part of the password, and a port is not one.
    f = tmp_path / "notes.txt"
    f.write_text(line + "\n")
    assert [x.shown for x in scan(f).findings] == shown


def test_url_password_after_a_user_name_with_an_at(tmp_path):
    # The user name is an address: the password is still masked, never shown as an email.
    f = tmp_path / "notes.txt"
    f.write_text("https://alice@corp.com:s3cr3tPass@api.corp.com/v1\n")
    report = scan(f, allow_emails=["*@corp.com"])
    assert_found(report, "secret", f, "s3cr3tPass", "s3cr3")
    assert [x.shown for x in report.findings] == ["url-password, 10 characters"]


@pytest.mark.parametrize("template", [
    '{{"headers": {{"Authorization": "Bearer {token}"}}}}',
    "headers = {{'authorization': 'bearer {token}'}}",
])
def test_credential_format_bearer_in_json_and_dict(tmp_path, template):
    token = rand(40, ALNUM, 5)
    f = tmp_path / "notes.txt"
    f.write_text(template.format(token=token) + "\n")
    assert_found(scan(f), "secret", f, token)


def github_server_token() -> str:
    return "gh" + "s_" + rand(36, ALNUM, 11)


def aws_key() -> str:
    return "AK" + "IA" + rand(16, string.ascii_uppercase + string.digits, 12)


def slack_token() -> str:
    return "xo" + "xb-" + rand(12, string.digits, 13) + "-" + rand(24, ALNUM, 13)


# A secret inside an email or a home path: the finding that shows the address must not show the secret.
# Each is (the secret, or None for the exact secret from the environment; the line around it).
EMBEDDED = {
    "github-url-user": (github_server_token, "git clone https://x-access-token:{}@github.com/o/r"),
    "aws-url-user": (aws_key, "fetch https://{}@corp-mail.com/x"),
    "slack-email-local": (slack_token, "mail {}@corp-mail.com"),
    "anthropic-home-user": (anthropic_key, "cd /Users/{}/code"),
    "bearer-email-local": (lambda: "ab/" + rand(40, ALNUM, 14), "Authorization: Bearer {}@corp-mail.com"),
    "exact-home-user": (None, "cd /home/{}/code"),
    "exact-email-local": (None, "mail {}@corp-mail.com"),
}


@pytest.mark.parametrize("name", sorted(EMBEDDED))
def test_secret_inside_email_or_home_path_is_masked(tmp_path, monkeypatch, name):
    make, line = EMBEDDED[name]
    exact = rand(40, ALNUM, 15)
    monkeypatch.setenv(ENV, exact)
    secret = make() if make else exact
    f = tmp_path / "notes.txt"
    f.write_text(line.format(secret) + "\n")
    report = scan(f, secret_envs=[ENV])
    if make:
        assert_found(report, "secret", f, secret, secret[6:])
    else:
        assert_found(report, "exact-secret", f, exact, exact[:20], exact[-20:])


def drop_ref(bundle: Path, ref: str) -> None:
    """Remove one ref line from a bundle's header, leaving its objects in the pack."""
    data = bundle.read_bytes()
    end = data.index(b"\n\n")
    header = [line for line in data[:end].split(b"\n") if not line.endswith(b" " + ref.encode())]
    bundle.write_bytes(b"\n".join(header) + data[end:])


def test_key_in_bundle_object_no_ref_reaches(demo, tmp_path):
    key = anthropic_key()

    def change(work):
        git(work, "checkout", "-q", "-b", "side")
        (work / "config.py").write_text(f"KEY = '{key}'\n")
        git(work, "add", "config.py")
        git(work, "commit", "-qm", "add config")
        git(work, "checkout", "-q", "-")

    rebundle(demo, tmp_path, change)
    drop_ref(demo / "app.bundle", "refs/heads/side")
    assert b"refs/heads/side" not in (demo / "app.bundle").read_bytes()
    git(tmp_path, "clone", "-q", str(demo / "app.bundle"), str(tmp_path / "check"))
    report = scan(demo)
    assert_found(report, "secret", demo / "app.bundle", key)
    assert any(f.where.startswith("blob ") and "no ref reaches it" in f.where for f in report.findings)


def test_home_path_in_bundle_tree_path(demo, tmp_path):
    # The same content under A/, Users/ and z/ makes alice one shared subtree object, with a decoy
    # sorting on each side of Users: a walk that visits each tree once, by sha, misses /Users/alice.
    def change(work):
        for top in ["A", "Users", "z"]:
            (work / top / "alice").mkdir(parents=True)
            (work / top / "alice" / "f").write_text("hi\n")
        git(work, "add", ".")
        git(work, "commit", "-qm", "add notes")

    rebundle(demo, tmp_path, change)
    report = scan(demo)
    assert_found(report, "home-path", demo / "app.bundle")
    assert any(f.shown == "/Users/alice" and f.where.startswith("tree ") for f in report.findings)


def test_home_path_in_bundle_tree_no_ref_reaches(demo, tmp_path):
    def change(work):
        git(work, "checkout", "-q", "-b", "side")
        (work / "Users" / "alice").mkdir(parents=True)
        (work / "Users" / "alice" / "note.txt").write_text("hi\n")
        git(work, "add", ".")
        git(work, "commit", "-qm", "add note")
        git(work, "checkout", "-q", "-")

    rebundle(demo, tmp_path, change)
    drop_ref(demo / "app.bundle", "refs/heads/side")
    report = scan(demo)
    assert_found(report, "home-path", demo / "app.bundle")
    assert any(f.shown == "/Users/alice" and f.where.startswith("tree ") for f in report.findings)


@pytest.mark.parametrize("queries", [
    ["CREATE (:Tmp {v: $v})", "MATCH (n:Tmp) DETACH DELETE n"],
    ["MATCH (s:Session) WITH s LIMIT 1 SET s.tmp = $v", "MATCH (s:Session) REMOVE s.tmp"],
], ids=["deleted-node", "removed-property"])
def test_key_left_in_links_bytes(demo, queries):
    key = anthropic_key()
    rl = demo / ".echtpy" / "links.rl"
    g = relate.connect(str(rl))
    g.execute(queries[0], {"v": key})
    g.execute(queries[1])
    g.close()
    report = scan(demo)
    assert_found(report, "secret", rl, key)
    assert {f.where for f in report.findings} == {"raw bytes"}


def test_key_hidden_before_parquet_footer(demo):
    key = anthropic_key()
    p = demo / ".echtpy" / "tables" / "agent_runs.parquet"
    con = duckdb.connect()
    rows = con.execute(f"SELECT count(*) FROM read_parquet({store.literal(str(p))})").fetchone()[0]
    data = p.read_bytes()
    footer = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    p.write_bytes(data[:footer] + key.encode() + data[footer:])
    assert con.execute(f"SELECT count(*) FROM read_parquet({store.literal(str(p))})").fetchone()[0] == rows
    con.close()
    report = scan(demo)
    assert_found(report, "secret", p, key)
    assert {f.where for f in report.findings} == {"raw bytes"}


def test_utf16_text_is_unscannable(demo, tmp_path):
    key = anthropic_key()
    notes = demo / "notes.txt"
    notes.write_bytes(f"KEY = '{key}'\n".encode("utf-16-le"))

    def change(work):
        (work / "config.txt").write_bytes(f"KEY = '{key}'\n".encode("utf-16-le"))
        git(work, "add", "config.txt")
        git(work, "commit", "-qm", "add config")

    rebundle(demo, tmp_path, change)
    report = scan(demo)
    assert_found(report, "unscannable", notes, key)
    assert_found(report, "unscannable", demo / "app.bundle", key)
    assert any(f.where.startswith("blob ") and "config.txt" in f.where for f in report.findings)


def test_short_private_word_is_shown_as_its_length(demo, tmp_path):
    words = tmp_path / "words.txt"
    words.write_text("acme\n")
    notes = demo / "notes.txt"
    notes.write_text("built for Acme\n")
    report = scan(notes, words=words)
    assert_found(report, "private-word", notes, "acme", "Acme")
    assert [f.shown for f in report.findings] == ["4 characters"]


def gate_cli(capsys, *args: str) -> tuple[int, str, str]:
    try:
        cli.main(["gate", *args])
    except SystemExit as e:
        out = capsys.readouterr()
        return e.code, out.out, out.err
    raise AssertionError("echtpy gate did not exit")


@pytest.mark.parametrize("value", [None, rand(12, ALNUM, 16)], ids=["unset", "short"])
def test_gate_refuses_an_unknown_secret(demo, capsys, monkeypatch, value):
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)
    status, out, err = gate_cli(capsys, str(demo), "--secret-env", ENV)
    assert status == 2 and out == "" and ENV in err
    if value is not None:
        assert value not in err


def test_gate_default_secret_must_be_set(demo, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    status, _, err = gate_cli(capsys, str(demo))
    assert status == 2 and "ANTHROPIC_API_KEY" in err
    monkeypatch.setenv("ANTHROPIC_API_KEY", rand(40, ALNUM, 17))
    status, out, _ = gate_cli(capsys, str(demo))
    assert status == 0 and out.startswith("gate passed: 0 findings")


@pytest.mark.parametrize("name", ["[ab]", "a*"])
def test_parquet_named_like_a_pattern_is_read_itself(tmp_path, name):
    import pyarrow as pa
    import pyarrow.parquet as pq
    key = anthropic_key()
    email = "jane.roe" + "@" + "corp-mail.io"
    pq.write_table(pa.table({"v": ["clean"]}), tmp_path / "a.parquet")
    planted = tmp_path / f"{name}.parquet"
    # Compressed and without dictionary or statistics, so only reading the cells finds the values.
    pq.write_table(pa.table({"v": [key, email, "/home/" + "alice/x"]}), planted, compression="zstd",
                   use_dictionary=False, write_statistics=False, column_encoding={"v": "DELTA_BYTE_ARRAY"})
    report = scan(tmp_path)
    assert_found(report, "secret", planted, key)
    assert {(f.rule, f.shown) for f in report.findings if f.where.startswith("column v ")} >= {
        ("email", email), ("home-path", "/home/alice")}


def longest_run(text: str, secret: str) -> int:
    """The length of the longest piece of secret that appears in text."""
    best = 0
    for i in range(len(secret)):
        while i + best < len(secret) and secret[i:i + best + 1] in text:
            best += 1
    return best


def escaped_at(secret: str, *positions: int) -> str:
    return "".join("\\u%04x" % ord(c) if i in positions else c for i, c in enumerate(secret))


@pytest.mark.parametrize("which", ["anthropic", "exact"])
def test_escaped_secret_inside_home_path_and_email_is_masked(demo, monkeypatch, which):
    exact = rand(40, ALNUM, 18)
    monkeypatch.setenv(ENV, exact)
    secret, positions = (anthropic_key(), (20, 60)) if which == "anthropic" else (exact, (19, 20))
    t = transcript(demo)
    append(t, '{"cwd": "/Users/' + escaped_at(secret, *positions) + "@" + 'corp-mail.io"}')
    report = scan(demo, secret_envs=[ENV])
    assert_found(report, "secret" if which == "anthropic" else "exact-secret", t, secret)
    text = gate.render(report) + "".join(f.path + f.where + f.shown for f in report.findings)
    # The mask shows a key's first 6 characters, and nothing more of it may show anywhere.
    assert longest_run(text, secret) <= (6 if which == "anthropic" else 4), text


def test_key_escaped_many_levels_deep(demo):
    key = anthropic_key()
    s = escaped_at(key, 0)
    for _ in range(9):
        s = json.dumps(s)[1:-1]
    t = transcript(demo)
    append(t, '{"text": "' + s + '"}')
    assert_found(scan(demo), "secret", t, key)


@pytest.mark.parametrize("plant", ["folder", "text", "windows-text", "directory-chain"])
def test_claude_code_folder_names_and_path_chains_are_home_paths(demo, plant):
    t = transcript(demo)
    if plant == "folder":
        where = demo / "transcripts" / "-Users-alice-Projects-app"
        where.mkdir()
    elif plant == "text":
        where = t
        append(t, json.dumps({"cwd": "-Users-alice-Projects-secretapp"}))
    elif plant == "windows-text":
        where = t
        append(t, json.dumps({"cwd": "C--Users-alice-Projects-app"}))
    else:
        where = demo / "Users" / "alice"
        where.mkdir(parents=True)
    report = scan(demo)
    assert_found(report, "home-path", where)
    assert all(f.rule == "home-path" for f in report.findings), gate.render(report)


def test_dashed_words_and_the_container_home_are_not_home_paths(demo):
    notes = demo / "notes.txt"
    notes.write_text("-home-dev-tally and -work-tally, run --home-dir, go-home-now, my-Users-list\n")
    assert scan(demo).findings == []


def test_bundle_that_is_not_a_bundle_is_unscannable(demo, tmp_path):
    other = tmp_path / "Users" / "alice" / "clean.git"
    other.mkdir(parents=True)
    git(other, "init", "-q", "--bare")
    fake = demo / "other.bundle"
    fake.write_text(f"gitdir: {other}\n")
    report = scan(demo)
    assert [(f.path, f.rule, f.shown) for f in report.findings] == [
        (str(fake), "unscannable", "not a git bundle")]


def test_unreadable_file_is_unscannable(demo):
    locked = demo / "k.txt"
    locked.write_text("x\n")
    locked.chmod(0)
    try:
        report = scan(demo)
    finally:
        locked.chmod(0o644)
    assert [(f.path, f.rule) for f in report.findings] == [(str(locked), "unscannable")]


def test_gate_missing_path_exits_2(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", rand(40, ALNUM, 19))
    status, out, err = gate_cli(capsys, str(tmp_path / "nowhere"))
    assert status == 2 and out == "" and "no such file or directory" in err and "nowhere" in err


def test_key_in_a_commit_message_that_is_not_utf8_text(demo, tmp_path):
    key = anthropic_key()

    def change(work):
        # git allows any encoding named in the commit's header. UTF-16 has a NUL in every
        # character, so the message is not text to a reader that expects UTF-8.
        tree = git(work, "rev-parse", "HEAD^{tree}").strip()
        parent = git(work, "rev-parse", "HEAD").strip()
        who = "echtpy demo <demo@echtpy.invalid> 1796565600 +0000"
        raw = (f"tree {tree}\nparent {parent}\nauthor {who}\ncommitter {who}\nencoding UTF-16LE\n\n".encode()
               + f"use {key}\n".encode("utf-16-le"))
        new = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin", "--literally"], cwd=work,
                             input=raw, check=True, capture_output=True).stdout.decode().strip()
        git(work, "update-ref", "HEAD", new)

    rebundle(demo, tmp_path, change)
    report = scan(demo)
    assert_found(report, "unscannable", demo / "app.bundle", key)
    # Its bytes are not text either, so the format cannot be matched; the gate fails all the same.
    assert gate.render(report).splitlines()[-1].startswith("gate failed")


@pytest.mark.parametrize("which", ["anthropic", "exact"])
def test_secret_as_an_escaped_file_or_column_name_is_masked(demo, monkeypatch, which):
    secret = anthropic_key() if which == "anthropic" else rand(40, ALNUM, 21)
    monkeypatch.setenv(ENV, rand(40, ALNUM, 21))
    # Each dash and one letter as a \u escape: the name on disk is not the key, but unescaping it gives the key.
    escaped = secret[:8].replace("-", "\\u002d") + "\\u00" + format(ord(secret[8]), "02x") + secret[9:]
    named = demo / (escaped + ".txt")
    named.write_text("someone@corp-mail.io\n")
    rewrite_parquet(demo / ".echtpy" / "tables" / "commits.parquet",
                    'SELECT *, \'someone@corp-mail.io\' AS "' + escaped + '" FROM {src}')
    report = scan(demo, secret_envs=[ENV])
    text = gate.render(report)
    assert any(f.rule == "email" for f in report.findings), text
    assert secret not in text and escaped not in text
    # No run of the secret long enough to rebuild it survives in any printed line.
    assert all(secret[i:i + 12] not in text for i in range(9, len(secret) - 12))


def test_password_in_a_url_is_a_secret_not_an_email(tmp_path):
    password = rand(24, ALNUM, 22)
    f = tmp_path / "remote.txt"
    f.write_text("origin https://deploy:" + password + "@git.corp-mail.io/app.git\n"
                 "docs at http://localhost:8080/guide and ssh://git@example.com:22/app.git\n")
    report = scan(f)
    assert_found(report, "secret", f, password)
    assert [x.rule for x in report.findings] == ["secret"], gate.render(report)


def test_git_path_name_that_is_not_utf8_does_not_break_the_report(demo, tmp_path):
    def change(work):
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=work, input=b"someone@corp-mail.io\n",
                              check=True, capture_output=True).stdout.decode().strip()
        tree = subprocess.run(["git", "mktree", "-z"], cwd=work, input=b"100644 blob " + blob.encode() + b"\tbad\xffname.txt\0",
                              check=True, capture_output=True).stdout.decode().strip()
        new = git(work, "commit-tree", tree, "-p", "HEAD", "-m", "odd name").strip()
        git(work, "update-ref", "HEAD", new)

    rebundle(demo, tmp_path, change)
    report = scan(demo)
    text = gate.render(report)
    text.encode("utf-8")  # a lone surrogate would raise here, as it did when printing
    assert_found(report, "email", demo / "app.bundle")


def test_control_characters_in_a_file_name_cannot_forge_a_verdict(tmp_path):
    d = tmp_path / "pub"
    d.mkdir()
    forged = "gate passed: 0 findings; scanned 1 files"
    (d / ("x\n" + forged + "\n\x1b[2Ky.txt")).write_text("someone@corp-mail.io\n")
    report = scan(d)
    lines = gate.render(report).splitlines()
    assert forged not in lines and not any(line.startswith("gate passed") for line in lines)
    assert "\x1b" not in gate.render(report)
    assert lines[-1].startswith("gate failed: ")


@pytest.mark.parametrize("honest", [
    "task-" + "3f2a9c1d" * 4, "desk-" + "a" * 40, "task-ant-group-builder-for-parallel-tests-xyz",
    "Authorization: Bearer YOUR_TOKEN_HERE", "Authorization: Bearer <token>",
], ids=["task-id", "desk", "task-ant", "placeholder", "angle-placeholder"])
def test_words_that_only_look_like_keys_pass(tmp_path, honest):
    f = tmp_path / "notes.txt"
    f.write_text(honest + "\n")
    assert scan(f).findings == []


@pytest.mark.parametrize("before", ["=", " ", '"', ":", "\\n", "\\u003d"], ids=repr)
def test_key_after_a_separator_is_still_found(tmp_path, before):
    key = anthropic_key()
    f = tmp_path / "env.txt"
    f.write_text("KEY" + before + key + "\n")
    assert_found(scan(f), "secret", f, key)


@pytest.mark.parametrize("cut", [(1, -1), (0, 30), (25, 60), (-20, None)], ids=str)
def test_any_twenty_characters_of_an_exact_secret_are_found(demo, monkeypatch, cut):
    secret = rand(60, ALNUM, 23)
    monkeypatch.setenv(ENV, secret)
    part = secret[cut[0]:cut[1]]
    t = transcript(demo)
    append(t, json.dumps({"type": "user", "message": {"role": "user", "content": f"key ...{part}..."}}))
    report = scan(demo, secret_envs=[ENV])
    assert_found(report, "exact-secret", t, part)
    assert ENV in gate.render(report)


def test_nineteen_characters_of_an_exact_secret_are_not_enough(demo, monkeypatch):
    secret = rand(60, ALNUM, 24)
    monkeypatch.setenv(ENV, secret)
    append(transcript(demo), json.dumps({"type": "user", "message": {"role": "user", "content": secret[5:24]}}))
    assert scan(demo, secret_envs=[ENV]).findings == []


def test_key_in_a_log_record_fails_on_the_raw_log_and_on_the_table(tmp_path):
    key = anthropic_key()
    fx = fixture.build(tmp_path / "src")
    fixture.add_logs(fx)
    log = fx.log / "logs.jsonl"
    append(log, json.dumps({"id": "log_00000000000000e5", "ts": "2026-12-08T12:00:00+00:00", "level": "WARNING",
                            "logger": "shop", "message": f"retrying with key {key}", "exc": None, "file": None, "line": None,
                            "function": None, "text": None, "sha": None, "dirty": False, "launch": fixture.LAUNCH_B,
                            "pid": fixture.PID_A, "seq": 99}))
    assert_found(scan(log), "secret", log, key)
    out = tmp_path / ".echtpy"
    cli.main(["--repo", str(fx.repo), "--store", str(out), "--log", str(fx.log), "--transcripts", str(fx.transcripts),
              "--recorded-root", fx.recorded_root, "ingest", "--json"])
    report = scan(out)
    assert_found(report, "secret", out / "tables" / "logs.parquet", key)
    assert any(f.where.startswith("column message row ") for f in report.findings)
