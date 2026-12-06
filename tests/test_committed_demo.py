"""The demo that is committed under demo/: it passes the privacy gate, a planted key fails the
gate, its store rebuilds to the same rows from its raw files, and its recorded evaluation
replays with no model key."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest
import relate

from echtpy import ask, cli, demo, evaluate, schema

DEMO = Path(__file__).resolve().parents[1] / "demo"
README = DEMO.parent / "README.md"
SECRET_ENV = "ECHTPY_TEST_SECRET"
SECRET = "hunt-for-this-value-0123456789-abcdefghij"  # stands in for the model key
KEY_SHAPED = "sk-ant-api03-" + "Zq7x" * 24  # the shape of a key, and not one


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A copy of the committed demo inside an empty git repository, as a fresh clone has it."""
    root = tmp_path / "clone"
    shutil.copytree(DEMO, root / "demo", ignore=shutil.ignore_patterns("__pycache__"))  # git ignores it too
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.chdir(root)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    monkeypatch.setenv(SECRET_ENV, SECRET)
    return root


def run(capsys, *args) -> tuple[int, str, str]:
    status = 0
    try:
        cli.main(list(args))
    except SystemExit as e:
        status = e.code or 0
    out = capsys.readouterr()
    return status, out.out, out.err


def table_rows(store: Path) -> dict[str, list[str]]:
    con = duckdb.connect()
    try:
        return {t: sorted(map(repr, con.execute(f"SELECT * FROM '{store / 'tables' / f'{t}.parquet'}'").fetchall()))
                for t in schema.TABLE_NAMES}
    finally:
        con.close()


def graph_counts(store: Path) -> dict[str, int]:
    g = relate.connect(str(store / "links.rl"), read_only=True)
    try:
        nodes = g.execute("MATCH (n) RETURN labels(n)[0] AS k, count(*) AS n").fetchall()
        rels = g.execute("MATCH ()-[r]->() RETURN type(r) AS k, count(*) AS n").fetchall()
        return {r["k"]: r["n"] for r in [*nodes, *rels]}
    finally:
        g.close()


def test_the_committed_demo_passes_the_gate(clone, capsys):
    status, out, _ = run(capsys, "gate", "demo", "--secret-env", SECRET_ENV)
    assert status == 0, out
    assert out.splitlines()[-1].startswith("gate passed: 0 findings; scanned ")


@pytest.mark.parametrize("planted, rule", [(SECRET[5:30], "exact-secret"), (KEY_SHAPED, "secret")])
def test_a_planted_key_fails_the_gate(clone, capsys, planted, rule):
    transcript = sorted((clone / "demo" / "transcripts").rglob("*.jsonl"))[0]
    with transcript.open("a") as f:
        f.write(json.dumps({"type": "user", "message": {"role": "user", "content": f"use {planted} for now"}}) + "\n")
    status, out, _ = run(capsys, "gate", "demo", "--secret-env", SECRET_ENV)
    assert status == 1
    assert f": {rule}: " in out and planted not in out  # found, and not printed back
    assert "gate failed: " in out.splitlines()[-1]


def test_the_store_rebuilds_to_the_same_rows(clone, capsys):
    store = clone / "demo" / ".echtpy"
    committed, committed_graph = table_rows(store), graph_counts(store)
    views = (store / "views.sql").read_text(encoding="utf-8")
    assert committed["sessions"] and committed["commits"] and committed["errors"]
    shutil.rmtree(store)
    status, _, _ = run(capsys, "demo", "ingest", "--json")
    assert status == 0
    rebuilt = table_rows(store)
    for table in schema.TABLE_NAMES:
        assert rebuilt[table] == committed[table], table
    assert graph_counts(store) == committed_graph
    # A view changed in schema.py and not rebuilt here would leave the published store behind the code.
    assert (store / "views.sql").read_text(encoding="utf-8") == views


def test_the_latest_error_reaches_the_clients_sentence_and_exact_edit(clone, capsys):
    status, out, _ = run(capsys, "demo")
    assert status == 0
    lines = out.splitlines()
    assert lines[:2] == [demo.INTRO, ""]
    lines = lines[2:]
    assert lines[0].startswith("Error err_") and "InvoiceError" in lines[0]
    assert [line.strip().split()[1] for line in lines[2:7]] == ["Commit", "Session", "Prompt", "Task", "Meeting"]
    assert 'Dana: "Dollars and euros, two decimals each. Any other currency: stop, never guess its decimals."' in lines[6]
    assert "exact edit: found (Edit, tool call " in lines[7]


def test_an_untied_commit_shows_its_message(clone, capsys):
    status, out, _ = run(capsys, "demo", "why", "a9b5f88")
    assert status == 0
    lines = out.splitlines()
    assert "     no session in the store is tied to this commit" in lines and "in the history made" not in out
    at = lines.index("Commit message below the subject:")
    assert lines[at + 1].startswith("  python3 -m tally invoices.json")
    bodies = []
    for engine in ([], ["--sql"]):
        status, out, _ = run(capsys, "demo", "why", "a9b5f88", "--json", *engine)
        assert status == 0
        bodies.append(json.loads(out)["commit"]["body"])
    assert bodies[0] == bodies[1] and bodies[0].startswith("python3 -m tally")
    # The body is read only for untied commits, so the error's walk keeps the six queries README shows.
    status, out, _ = run(capsys, "demo", "why", "error", "--show-query")
    assert status == 0
    assert sum(line.startswith("query (") for line in out.splitlines()) == 6


def test_every_question_has_a_truth_and_no_truth_value_is_wrong(clone):
    questions = evaluate.load_questions(clone / "demo" / demo.QUESTIONS)
    expected = evaluate.answers(demo.project(clone / "demo"), questions)
    for q in questions:
        truth, wrong = expected[q["id"]]
        assert truth and not set(truth) & set(wrong), q["id"]
        assert evaluate.grade(" and ".join(truth), truth, wrong), q["id"]


def test_the_recorded_evaluation_replays_with_no_key(clone, capsys):
    questions = json.loads((clone / "demo" / "questions.json").read_text())
    status, out, _ = run(capsys, "demo", "eval", "--json")
    assert status == 0
    rep = json.loads(out)
    # Every question has a recorded run on both toolsets, and every recorded query still gives
    # the result the model saw.
    assert [r["recorded"] for r in rep["runs"]] == [True] * (len(questions) * len(ask.TOOLSETS))
    assert rep["replay"]["queries"] > 0 and rep["replay"]["same"] == rep["replay"]["queries"]
    assert {s["missing"] for s in rep["by_toolset"].values()} == {0}


def test_the_readme_forward_query_gives_the_two_commits():
    # The README prints this query's rows: they must be what the committed store gives.
    readme = README.read_text(encoding="utf-8")
    block = re.search(r'```\nrelate query --database demo/\.echtpy/links\.rl --read-only "([^"]*task_59ee4c9e[^"]*)"\n```',
                      readme)
    assert block, "no forward query in README.md"
    g = relate.connect(str(DEMO / ".echtpy" / "links.rl"), read_only=True)
    try:
        rows = g.execute(block.group(1)).fetchall()
    finally:
        g.close()
    assert rows == [
        {"speaker": "Dana", "second": 23.0, "commit": "4a4f7e9", "session": "895b3fa1", "rule": "commit_call_window",
         "files": ["invoices.json", "tally/invoice.py", "tests/test_invoice.py"], "errors": 2},
        {"speaker": "Dana", "second": 23.0, "commit": "5e5844c", "session": "aedda6d9", "rule": "commit_call_window",
         "files": ["tally/invoice.py", "tests/test_invoice.py"], "errors": 0}]
    for r in rows:
        # As the relate command line prints a row.
        printed = ",".join([*(str(v) for v in list(r.values())[:5]), json.dumps(r["files"], separators=(",", ":")),
                            str(r["errors"])])
        assert f"\n  {printed}\n" in readme, printed


def test_the_readme_says_the_demo_has_no_log_records():
    # A guard on a published claim: if a new recording brings log records, the README must change too.
    con = duckdb.connect()
    try:
        rows = con.execute(f"SELECT count(*) FROM '{DEMO / '.echtpy/tables/logs.parquet'}'").fetchall()[0][0]
    finally:
        con.close()
    assert rows == 0 and "The committed demo holds no log records" in README.read_text(encoding="utf-8")


def test_evaluation_states_the_gates_counts_on_the_demo(clone, capsys):
    # EVALUATION.md prints what the gate scans on the committed demo: the counts must be today's.
    status, out, _ = run(capsys, "gate", "demo", "--secret-env", SECRET_ENV)
    assert status == 0, out
    m = re.search(r"scanned (\d+) files, (\d+) text lines, (\d+) parquet cells, (\d+) graph values, (\d+) git objects",
                  out.splitlines()[-1])
    assert m, out
    files, lines, cells, values, objects = (int(n) for n in m.groups())
    said = (f"the gate reads {files:,} files: {lines:,} lines of text, {cells:,} Parquet cells, "
            f"{values:,} graph values and {objects:,} git objects.")
    assert said in (README.parent / "EVALUATION.md").read_text(encoding="utf-8"), said
