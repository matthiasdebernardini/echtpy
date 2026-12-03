"""echtpy why gives the same answer from the links file (Cypher) and from the tables alone (--sql)."""
import json
import subprocess

import pytest

import fixture
from echtpy import cli


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    # No real Claude Code history may be read: every path is given, and the default points nowhere.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    fixture.add_errors(fx)
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return fx


def answer(fx, capsys, target: str, *flags: str) -> dict:
    cli.main([*fx.args(), "why", target, "--json", *flags])
    a = json.loads(capsys.readouterr().out)
    assert a.pop("engine") == ("sql" if "--sql" in flags else "cypher")
    assert set(a.pop("ms")) == {"blame", "query", "total"}
    return a


def targets(fx) -> list[str]:
    """Every line of every tracked file, every commit, every error and every text target the fixture knows."""
    files = subprocess.run(["git", "-C", str(fx.repo), "ls-files"], capture_output=True, text=True,
                           check=True).stdout.split()
    lines = [f"{f}:{n}" for f in files for n in range(1, len((fx.repo / f).read_text().splitlines()) + 1)]
    errors = [*fixture.EXPECTED_WHY_ERRORS, "error", fixture.ERR_BLAMED[:-1]]
    return [*lines, *fx.commits.values(), *errors, *fixture.EXPECTED_WHY_TEXT, *fixture.EXPECTED_WHY_PROMPT_COMMITS]


def test_both_engines_give_the_same_answer(fx, capsys):
    every = targets(fx)
    assert len(every) > 40
    for target in every:
        assert answer(fx, capsys, target) == answer(fx, capsys, target, "--sql"), target
    # A line not committed yet: the runs that edited the file.
    with (fx.repo / "store.py").open("a") as f:
        f.write("# not committed\n")
    cypher = answer(fx, capsys, "store.py:7")
    assert cypher["edits"] and cypher == answer(fx, capsys, "store.py:7", "--sql")


def test_sql_needs_no_links_file(fx, capsys):
    every = targets(fx)
    want = {t: answer(fx, capsys, t) for t in every}
    (fx.store / "links.rl").unlink()
    for target in every:
        assert answer(fx, capsys, target, "--sql") == want[target], target


def test_sql_answers_errors_without_a_links_file(fx, capsys):
    errors = [*fixture.EXPECTED_WHY_ERRORS, "error"]
    want = {t: answer(fx, capsys, t) for t in errors}
    (fx.store / "links.rl").unlink()
    for target in errors:
        a = answer(fx, capsys, target, "--sql")
        assert a == want[target] and a["kind"] == "error", target
