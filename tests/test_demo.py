"""echtpy demo through the command line, against a demo directory built from the invented project."""
import json
import shutil
import subprocess

import pytest

import fixture
from echtpy import cli, demo


def git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def clone(tmp_path, monkeypatch, capsys):
    """A git repo shaped like a clone of echtpy, whose demo/ holds the fixture as the demo is committed."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path / "recording")
    root = tmp_path / "echtpy"
    d = root / "demo"
    d.mkdir(parents=True)
    git(root, "init", "-q")
    git(fx.repo, "bundle", "create", "-q", str(d / "app.bundle"), "--all")
    shutil.copytree(fx.transcripts, d / "transcripts")
    shutil.copytree(fx.log, d / ".echtpy-log")
    (d / "recorded.json").write_text(json.dumps({"recorded_root": fx.recorded_root}))
    cli.main(["--repo", str(fx.repo), "--store", str(d / ".echtpy"), "--log", str(d / ".echtpy-log"),
              "--transcripts", str(d / "transcripts"), "--recorded-root", fx.recorded_root, "ingest", "--json"])
    capsys.readouterr()
    (root / "docs").mkdir()
    monkeypatch.chdir(root)
    return fx, root


def run(capsys, *args) -> tuple[int, str, str]:
    status = 0
    try:
        cli.main(list(args))
    except SystemExit as e:
        status = e.code
    out = capsys.readouterr()
    return status, out.out, out.err


def user_error(capsys, *args) -> str:
    status, out, err = run(capsys, *args)
    assert status == 2 and out == ""
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: ")
    return err


def test_unpacks_once_and_answers_the_latest_error(clone, capsys):
    fx, root = clone
    status, out, err = run(capsys, "demo")
    assert status == 0
    assert err.splitlines() == [f"echtpy: unpacked the demo's git history into {root.resolve() / 'demo-app'}"]
    assert fixture.EXPECTED_WHY_LATEST in out
    assert git(root / "demo-app", "rev-parse", "HEAD") == git(fx.repo, "rev-parse", "HEAD")

    status, again, err = run(capsys, "demo")
    assert status == 0 and err == "" and again == out

    # Only the bare command explains itself; a named command prints the answer alone.
    status, named, _ = run(capsys, "demo", "why", "error")
    assert status == 0 and out == demo.INTRO + "\n\n" + named

    status, out, _ = run(capsys, "demo", "why", "error", "--json")
    assert status == 0 and json.loads(out)["error"]["id"] == fixture.EXPECTED_WHY_LATEST


def test_why_line(clone, capsys):
    fx, _ = clone
    status, out, _ = run(capsys, "demo", "why", "store.py:2", "--json")
    assert status == 0
    a = json.loads(out)
    assert a["line"]["commit"] == fx.commits["C2"]
    assert a["session"]["id"] == fixture.EXPECTED_WHY_COMMITS["C2"][0]


def test_ingest_rebuilds_the_store(clone, capsys):
    status, out, _ = run(capsys, "demo", "ingest", "--json")
    assert status == 0
    summary = json.loads(out)
    assert summary["tables"] == fixture.EXPECTED_TABLES
    assert summary["nodes"] == fixture.EXPECTED_NODES
    assert summary["relationships"] == fixture.EXPECTED_RELATIONSHIPS


def test_from_a_subdirectory(clone, capsys, monkeypatch):
    fx, root = clone
    monkeypatch.chdir(root / "docs")
    status, out, _ = run(capsys, "demo", "why", "store.py:2", "--json")
    assert status == 0 and json.loads(out)["line"]["commit"] == fx.commits["C2"]


def test_outside_a_clone(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert "clone of echtpy" in user_error(capsys, "demo")
    git(tmp_path, "init", "-q")
    assert "clone of echtpy" in user_error(capsys, "demo")


@pytest.mark.parametrize("args", [
    ["--repo", ".", "demo"],
    ["--store", "s", "demo", "why", "error"],
    ["--recorded-root", "/r", "demo"],
    ["demo", "--transcripts", "t", "why", "error"],
    ["demo", "--log", "l", "ingest"],
])
def test_refuses_global_options(clone, capsys, args):
    _, root = clone
    assert "leave out --repo" in user_error(capsys, *args)
    assert not (root / "demo-app").exists()


@pytest.mark.parametrize("args", [
    ["demo", "gate", "demo"],
    ["demo", "gate", "README.md"],
    ["demo", "demo"],
    ["demo", "init"],
    ["demo", "meetings", "add", "meeting.json"],
    ["demo", "tasks", "add", "--from", "seg_1", "A task"],
])
def test_refuses_demo_and_gate(clone, capsys, args):
    _, root = clone
    assert "run echtpy gate demo" in user_error(capsys, *args)
    assert not (root / "demo-app").exists()


@pytest.mark.parametrize("case", ["empty", "stale", "broken-link", "side-branch", "shallow"])
def test_refuses_a_demo_app_that_is_not_the_bundle(clone, capsys, case):
    _, root = clone
    app = root / "demo-app"
    if case == "empty":
        app.mkdir()
    elif case == "broken-link":
        app.symlink_to(root / "gone")
    elif case == "shallow":
        full = root / "full-app"
        git(root, "clone", "-q", str(root / "demo" / "app.bundle"), str(full))
        git(root, "clone", "-q", "--depth", "1", f"file://{full}", str(app))
    else:
        assert run(capsys, "demo")[0] == 0
        if case == "stale":
            git(app, "reset", "-q", "--hard", "HEAD~1")
        else:
            # HEAD stays at the bundle's, but ingest reads every ref and would publish this commit.
            git(app, "-c", f"user.name={fixture.AUTHOR[0]}", "-c", f"user.email={fixture.AUTHOR[1]}",
                "commit", "-q", "--allow-empty", "-m", "Not in the bundle", "--no-verify")
            git(app, "update-ref", "refs/heads/side", "HEAD")
            git(app, "reset", "-q", "--hard", "HEAD~1")
    store = root / "demo" / ".echtpy"
    before = {p: p.read_bytes() for p in store.rglob("*") if p.is_file()}
    err = user_error(capsys, "demo", "ingest", "--json")
    assert "demo-app" in err and "delete it" in err
    assert {p: p.read_bytes() for p in store.rglob("*") if p.is_file()} == before
