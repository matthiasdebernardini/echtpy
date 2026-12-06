"""The app's log records into the logs table, on the invented project's repo."""
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

import duckdb
import pytest

import fixture
from echtpy import errors, ingest, logs, project, schema, why

README = Path(__file__).resolve().parents[1] / "README.md"


@pytest.fixture
def fx(tmp_path):
    return fixture.build(tmp_path)


@pytest.fixture
def proj(fx):
    return project.resolve(repo=fx.repo, store=fx.store, log=fx.log, transcripts=fx.transcripts,
                           recorded_root=fx.recorded_root)


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute(schema.ddl("logs"))
    yield c
    c.close()


def rows(con) -> dict[str, dict]:
    cur = con.execute("SELECT * FROM logs")
    cols = [d[0] for d in cur.description]
    return {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}


def line(id, sha, file="store.py", n=2, text="return sum(prices) / len(prices)", **extra) -> str:
    return json.dumps({"id": id, "ts": "2026-12-07T09:00:00.000+00:00", "level": "INFO", "logger": "shop",
                       "message": "m", "exc": None, "file": file, "line": n, "function": "total", "text": text,
                       "sha": sha, "dirty": False, "launch": fixture.LAUNCH_A, "pid": fixture.PID_A, "seq": 1,
                       **extra})


def write(proj, lines: list[str]) -> None:
    proj.logs_log.write_text("".join(x + "\n" for x in lines), encoding="utf-8")


def test_the_fixture_records_load_as_rows_with_blame(fx, proj, con):
    fixture.add_logs(fx)
    logs.load(con, proj)
    got = rows(con)
    c = fx.commits
    assert {k: (r["file"], r["line"], r["git_sha"], r["blame_commit"], r["launch_id"], r["pid"], r["seq"],
                r["source_line"]) for k, r in got.items()} == {
        fixture.LOG_MAIN: ("app.py", 7, c["C4"], c["C3"], fixture.LAUNCH_A, fixture.PID_A, 7, 1),
        fixture.LOG_CHILD: ("store.py", 6, c["C4"], c["C4"], fixture.LAUNCH_A, fixture.PID_CHILD, 8, 2),
        fixture.LOG_TOTAL: ("store.py", 2, c["C4"], c["C2"], fixture.LAUNCH_A, fixture.PID_A, 8, 3),
        fixture.LOG_TOTAL_AGAIN: ("store.py", 2, c["C4"], c["C2"], fixture.LAUNCH_A, fixture.PID_A, 9, 4),
        fixture.LOG_AFTER: ("store.py", 6, c["C4"], c["C4"], fixture.LAUNCH_A, fixture.PID_A, 11, 5),
        fixture.LOG_LATER: ("app.py", 3, c["C5"], c["C3"], fixture.LAUNCH_B, 5150, 1, 6),
        fixture.LOG_NO_FILE: (None, None, c["C5"], None, fixture.LAUNCH_B, 5150, 2, 7),
    }
    assert list(got[fixture.LOG_TOTAL]) == schema.columns("logs")
    assert got[fixture.LOG_TOTAL] == {
        "log_id": fixture.LOG_TOTAL, "logged_at": datetime(2026, 12, 7, 9, 59, 58, 250000), "level": "INFO",
        "logger": "shop.store", "message": "summing 3 prices", "exc": None, "file": "store.py", "line": 2,
        "function": "total", "text": "return sum(prices) / len(prices)", "git_sha": c["C4"], "dirty": False,
        "launch_id": fixture.LAUNCH_A, "pid": fixture.PID_A, "seq": 8, "blame_commit": c["C2"], "source_line": 3}
    assert (got[fixture.LOG_NO_FILE]["function"], got[fixture.LOG_NO_FILE]["text"]) == (None, None)


def test_exc_and_a_seq_past_32_bits_load(fx, proj, con):
    write(proj, [line("log_0000000000000001", None, exc="KeyError: 'JPY'", seq=2**40), line("log_0000000000000002", None)])
    logs.load(con, proj)
    got = rows(con)
    assert (got["log_0000000000000001"]["exc"], got["log_0000000000000001"]["seq"]) == ("KeyError: 'JPY'", 2**40)
    assert got["log_0000000000000002"]["exc"] is None


def without(key: str) -> str:
    entry = json.loads(line("log_0000000000000009", None))
    del entry[key]
    return json.dumps(entry)


def test_a_line_whose_text_differs_at_that_sha_is_not_blamed(fx, proj, con):
    write(proj, [line("log_0000000000000001", fx.commits["C4"]),
                 line("log_0000000000000002", fx.commits["C4"], text="return 0"),
                 line("log_0000000000000003", fx.commits["C4"], n=99),
                 line("log_0000000000000004", None)])
    logs.load(con, proj)
    assert {k: r["blame_commit"] for k, r in rows(con).items()} == {
        "log_0000000000000001": fx.commits["C2"], "log_0000000000000002": None,
        "log_0000000000000003": None, "log_0000000000000004": None}


@pytest.mark.parametrize("bad", [
    "{not json", "[1]", json.dumps({"id": "log_0000000000000009"}),
    line("log_0000000000000009", None, dirty="no"), line("log_0000000000000009", None, message=None),
    line("log_0000000000000009", None, n="2"), line("log_0000000000000009", None, level=3),
    line("log_0000000000000009", None, ts="yesterday"), line("log_0000000000000009", None, pid=2**31),
    line("log_0000000000000009", None, seq=True), line("log_0000000000000009", None, exc=1),
    # The hook writes every key: a line without its place in a launch is not the hook's.
    without("exc"), without("launch"), without("pid"), without("seq"),
    line("log_0000000000000009", None, launch=None), line("log_0000000000000009", None, pid=None),
    line("log_0000000000000009", None, seq=None),
    # A file and its line come together or not at all: why would walk from half a place.
    line("log_0000000000000009", None, n=None), line("log_0000000000000009", None, file=None),
    line("log_0000000000000009", None, file=""),
])
def test_a_bad_line_is_skipped_and_reported(fx, proj, con, capsys, bad):
    write(proj, [bad, line("log_0000000000000001", fx.commits["C4"])])
    logs.load(con, proj)
    assert "echtpy: skipped 1 malformed line(s) in logs.jsonl" in capsys.readouterr().err
    assert list(rows(con)) == ["log_0000000000000001"]


@pytest.mark.parametrize("lid", ["log_", "log_0123456789abcdef0", "log_ABCD0123456789ab", "log_0000 0001",
                                 "l1", 7])
def test_a_log_id_not_log_and_1_to_16_lowercase_hex_is_a_bad_line(fx, proj, con, capsys, lid):
    """why takes only this shape as a log id, so a record stored under another could not be named."""
    write(proj, [line(lid, None), line("log_0123456789abcdef", None)])
    logs.load(con, proj)
    assert "echtpy: skipped 1 malformed line(s) in logs.jsonl" in capsys.readouterr().err
    assert list(rows(con)) == ["log_0123456789abcdef"]


def test_a_record_appended_to_a_cut_off_line_is_recovered(fx, proj, con, capsys):
    cut = line("log_0000000000000001", fx.commits["C4"])[:70]
    proj.logs_log.write_text(cut + line("log_0000000000000002", fx.commits["C4"]) + "\n", encoding="utf-8")
    logs.load(con, proj)
    assert "skipped 1 malformed" in capsys.readouterr().err
    assert {k: r["blame_commit"] for k, r in rows(con).items()} == {"log_0000000000000002": fx.commits["C2"]}


def test_a_compact_record_appended_to_a_cut_off_line_is_recovered(fx, proj, con, capsys):
    # Compact JSON, as an app in another language writes it.
    compact = lambda id: json.dumps(json.loads(line(id, fx.commits["C4"])), separators=(",", ":"))
    proj.logs_log.write_text(compact("log_0000000000000001")[:60] + compact("log_0000000000000002") + "\n",
                             encoding="utf-8")
    logs.load(con, proj)
    assert "skipped 1 malformed" in capsys.readouterr().err
    assert {k: r["blame_commit"] for k, r in rows(con).items()} == {"log_0000000000000002": fx.commits["C2"]}


def test_a_repeated_id_keeps_its_last_line(fx, proj, con):
    write(proj, [line("log_0000000000000001", fx.commits["C4"], message="first"),
                 line("log_0000000000000001", fx.commits["C4"], message="second")])
    logs.load(con, proj)
    assert [(r["message"], r["source_line"]) for r in rows(con).values()] == [("second", 2)]


def test_no_file_means_an_empty_table(proj, con):
    assert not proj.logs_log.exists()
    logs.load(con, proj)
    assert rows(con) == {}


def test_records_are_written_in_chunks_and_a_repeated_id_keeps_its_last_line(fx, proj, con, monkeypatch):
    monkeypatch.setattr(logs, "FLUSH_ROWS", 2)
    sent = []
    real = logs.store.upsert
    monkeypatch.setattr(logs.store, "upsert", lambda c, t, r: sent.append(len(list(r))) or real(c, t, r))
    sha = fx.commits["C4"]
    write(proj, [line("log_0000000000000001", sha, message="first"), line("log_0000000000000002", sha),
                 line("log_0000000000000003", sha), line("log_0000000000000001", sha, message="last"),
                 line("log_0000000000000004", sha)])
    logs.load(con, proj)
    assert sent == [2, 2, 1]
    got = rows(con)
    assert len(got) == 4 and (got["log_0000000000000001"]["message"], got["log_0000000000000001"]["source_line"]) == (
        "last", 4)
    assert {r["blame_commit"] for r in got.values()} == {fx.commits["C2"]}


def test_each_line_is_asked_of_git_once_across_chunks(fx, proj, con, monkeypatch):
    monkeypatch.setattr(logs, "FLUSH_ROWS", 3)
    calls = []
    real = errors.subprocess.run
    monkeypatch.setattr(errors.subprocess, "run", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    sha = fx.commits["C4"]
    # store.py:2 in every chunk, store.py:99 (past the end, a miss) in two, app.py:7 once.
    write(proj, [line(f"log_{i:016x}", sha) for i in range(1, 4)] + [
        line("log_0000000000000004", sha, n=99), line("log_0000000000000005", sha),
        line("log_0000000000000006", sha, n=99), line("log_0000000000000007", sha, n=99),
        line("log_0000000000000008", sha, file="app.py", n=7,
             text='print("shop", total([float(a) for a in sys.argv[1:]]))')])
    logs.load(con, proj)
    # One git call per line: the miss at store.py:99 is remembered, not asked again in the third chunk.
    asked = [(c[c.index("--") + 1], c[c.index("-L") + 1]) for c in calls]
    assert sorted(asked) == [("app.py", "7,7"), ("store.py", "2,2"), ("store.py", "99,99")]
    got = {k: r["blame_commit"] for k, r in rows(con).items()}
    assert got["log_0000000000000008"] == fx.commits["C3"] and got["log_0000000000000006"] is None


def test_the_blame_cache_across_chunks_keeps_gits_answer_not_a_rows_verdict(fx, proj, con, monkeypatch):
    monkeypatch.setattr(logs, "FLUSH_ROWS", 1)
    calls = []
    real = errors.subprocess.run
    monkeypatch.setattr(errors.subprocess, "run", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    sha = fx.commits["C4"]
    # One row per chunk, all on store.py:2 at C4, which C2 wrote:
    #   1: its text does not match the line at C4, so it is not blamed;
    #   2: dirty and no text, but the line at C4 is code, so it is blamed;
    #   3: clean and its text matches, so it is blamed, though the first row's verdict was "none".
    write(proj, [line("log_0000000000000001", sha, text="return 0"),
                 line("log_0000000000000002", sha, text=None, dirty=True),
                 line("log_0000000000000003", sha)])
    logs.load(con, proj)
    assert len(calls) == 1
    assert {k: r["blame_commit"] for k, r in rows(con).items()} == {
        "log_0000000000000001": None, "log_0000000000000002": fx.commits["C2"],
        "log_0000000000000003": fx.commits["C2"]}


# The TypeScript app the README's two lines come from: main.ts:2 calls toMinor, which logs at
# units.ts:4 and throws at units.ts:5.
MAIN_TS = 'export function main() {\n  toMinor(5, "XYZ");\n}\n'
UNITS_TS = """export function toMinor(amount: number, currency: string): number {
  const decimals = DECIMALS[currency];
  if (decimals === undefined) {
    logger.warn(`unknown currency ${currency}`);
    throw new Error(`unknown currency ${currency}`);
  }
  return Math.round(amount * 10 ** decimals);
}
"""


def test_readme_jsonl_examples_ingest_for_a_non_python_app(tmp_path):
    # The README promises this format to apps in other languages: its own example must load and blame.
    section = README.read_text(encoding="utf-8").split("\n### Other languages\n", 1)[1]
    error_line, log_line = re.search(r"```jsonl\n(.*?)```", section, re.S).group(1).strip().splitlines()
    repo = tmp_path / "app"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "main.ts").write_text(MAIN_TS, encoding="utf-8")
    (repo / "src" / "units.ts").write_text(UNITS_TS, encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=Dev", "-c", "user.email=dev@example.com"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "src"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "units"], check=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (repo / ".echtpy-log").mkdir()
    (repo / ".echtpy-log" / "errors.jsonl").write_text(error_line.replace('"SHA"', f'"{sha}"') + "\n")
    (repo / ".echtpy-log" / "logs.jsonl").write_text(log_line.replace('"SHA"', f'"{sha}"') + "\n")
    (tmp_path / "transcripts").mkdir()
    proj = project.resolve(repo=repo, transcripts=tmp_path / "transcripts")
    con = duckdb.connect()
    try:
        con.execute(schema.ddl("errors"))
        con.execute(schema.ddl("logs"))
        errors.load(con, proj)
        logs.load(con, proj)
        err = con.execute("SELECT error_id, file, line, blame_commit FROM errors").fetchall()
        log = con.execute("SELECT log_id, file, line, blame_commit FROM logs").fetchall()
    finally:
        con.close()
    assert err == [("err_a1b2c3d4e5", "src/units.ts", 5, sha)]
    assert log == [("log_9f8e7d6c5b4a3921", "src/units.ts", 4, sha)]
    ingest.run(proj)
    for engine in ("cypher", "sql"):
        before = why.answer(proj, "error", engine)["error"]["logged_before"]
        assert [r["id"] for r in before["records"]] == ["log_9f8e7d6c5b4a3921"], engine
