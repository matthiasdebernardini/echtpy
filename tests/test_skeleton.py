import json
import subprocess

import duckdb
import pytest
import relate

from echtpy import cli, schema, store


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "app"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "app.py").write_text("print('hi')\n")
    git(root, "add", "app.py")
    git(root, "commit", "-q", "-m", "first")
    # No real Claude Code history may be read by tests.
    empty = tmp_path / "claude"
    (empty / "projects").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(empty))
    monkeypatch.chdir(root)
    return root


def ingest_json(capsys):
    cli.main(["ingest", "--json"])
    out = json.loads(capsys.readouterr().out)
    del out["seconds"]
    return out


def test_ingest_on_empty_history(repo, capsys):
    first = ingest_json(capsys)
    store = repo / ".echtpy"

    assert set(first["tables"]) == set(schema.TABLE_NAMES)
    con = duckdb.connect()
    for t in schema.TABLE_NAMES:
        path = store / "tables" / f"{t}.parquet"
        cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM '{path}'").fetchall()]
        assert cols == schema.columns(t)
        assert con.execute(f"SELECT count(*) FROM '{path}'").fetchone()[0] == first["tables"][t]

    views = (store / "views.sql").read_text()
    assert "/Users/" not in views and str(repo) not in views
    con.execute(views)
    for t in [*schema.TABLE_NAMES, "file_choices"]:
        con.execute(f"SELECT count(*) FROM {t}").fetchone()

    g = relate.connect(str(store / "links.rl"), read_only=True)
    # No transcripts, but the fixture's one commit gives a Commit node and a File node.
    assert list(g.execute("MATCH (n) RETURN count(n) AS c"))[0]["c"] == 2
    g.close()

    assert not list(store.glob(".build-*"))
    assert ingest_json(capsys) == first
    assert not list(store.glob(".build-*"))


def test_stale_build_is_removed(repo, capsys):
    stale = store.new_build(repo / ".echtpy")
    unrelated = repo / ".echtpy" / ".build-other"
    unrelated.mkdir(parents=True)
    (unrelated / "keep.txt").write_text("keep")
    ingest_json(capsys)
    assert not stale.exists()
    # Unrelated .build-* directories in a shared custom store are never removed.
    assert (unrelated / "keep.txt").read_text() == "keep"


def test_ingest_refuses_store_at_repo_root(repo, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--repo", str(repo), "--store", str(repo), "ingest"])
    assert e.value.code == 2
    assert "cannot be the repo root" in capsys.readouterr().err


def test_help():
    out = subprocess.run(["echtpy", "--help"], capture_output=True, text=True, check=True).stdout
    assert "ingest" in out and "--recorded-root" in out


def test_apostrophes_in_repo_and_store_paths(tmp_path, monkeypatch, capsys):
    root = tmp_path / "bob's" / "app"
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "app.py").write_text("print('hi')\n")
    git(root, "add", "app.py")
    git(root, "commit", "-q", "-m", "first")
    empty = tmp_path / "claude"
    (empty / "projects").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(empty))
    monkeypatch.chdir(root)

    for where in (root / ".echtpy", root / "it's store"):
        cli.main(["--store", str(where), "ingest", "--json"])
        out = json.loads(capsys.readouterr().out)
        assert out["tables"]["commits"] == 1
        assert not list(where.glob(".build-*"))
        # views.sql is read from the directory that holds the store.
        con = duckdb.connect()
        con.execute((where / "views.sql").read_text())
        assert con.execute("SELECT count(*) FROM commits").fetchone()[0] == 1


def test_staging_runs_on_one_thread(tmp_path):
    # More threads raised peak memory on a large history and bought no speed.
    con = store.open_staging(store.new_build(tmp_path / "s"))
    assert con.execute("SELECT current_setting('threads')").fetchone()[0] == 1
