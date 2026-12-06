"""echtpy why gives the same answer from the links file (Cypher) and from the tables alone (--sql)."""
import json
import subprocess

import pytest

import fixture
from echtpy import cli


UNIQUE_LOG = "log_c0ffee0000000001"


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    # No real Claude Code history may be read: every path is given, and the default points nowhere.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    fixture.add_errors(fx)
    fixture.add_logs(fx)
    # Every fixture log id shares its first 15 hex digits with another: one record with a unique prefix.
    with (fx.log / "logs.jsonl").open("a") as f:
        f.write(json.dumps({"id": UNIQUE_LOG, "ts": "2026-12-08T14:05:00.000+00:00", "level": "INFO", "logger": "shop",
                            "message": "late record", "exc": None, "file": "app.py", "line": 3, "function": "<module>",
                            "text": "from store import total", "sha": fx.commits["C5"], "dirty": False,
                            "launch": "launch_0000000000e3", "pid": 77, "seq": 1}) + "\n")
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
    """Every line of every tracked file, every commit, every error, every log record and every text target
    the fixture knows."""
    files = subprocess.run(["git", "-C", str(fx.repo), "ls-files"], capture_output=True, text=True,
                           check=True).stdout.split()
    lines = [f"{f}:{n}" for f in files for n in range(1, len((fx.repo / f).read_text().splitlines()) + 1)]
    errors = [*fixture.EXPECTED_WHY_ERRORS, "error", fixture.ERR_BLAMED[:-1]]
    logs = [getattr(fixture, n) for n in dir(fixture) if n.startswith("LOG_")]
    logs += ["log", UNIQUE_LOG, UNIQUE_LOG[:10], "counting", "s"]
    return [*lines, *fx.commits.values(), *errors, *logs, *fixture.EXPECTED_WHY_TEXT,
            *fixture.EXPECTED_WHY_PROMPT_COMMITS]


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


def test_errors_in_the_same_millisecond_newest_is_the_later_line(fx, capsys):
    # Three errors in one millisecond, the last line's id neither the smallest nor the largest,
    # so neither id order picks it by luck.
    with (fx.log / "errors.jsonl").open("a") as f:
        for id_ in ("err_00000000e1", "err_00000000ff", "err_00000000e7"):
            f.write(json.dumps({"id": id_, "ts": "2026-12-09T10:00:00.123+00:00", "type": "ValueError",
                                "message": f"tie {id_}", "sha": fx.commits["C5"], "dirty": False,
                                "frames": []}) + "\n")
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    assert answer(fx, capsys, "error")["error"]["id"] == "err_00000000e7"
    assert answer(fx, capsys, "error", "--sql")["error"]["id"] == "err_00000000e7"
