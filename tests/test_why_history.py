"""echtpy why file:line --history: the earlier versions of a line, each with its commit, session
and prompt, against the invented project grown by a few commits, and against the committed demo."""
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

import fixture
from cc_records import Transcript, edit_result
from echtpy import cli, why

S5 = "11111111-0000-4000-8000-000000000005"
APP_V3 = fixture.APP_V2.replace('print("shop", ', 'print("shop:", ')
STORE_RENAMED = fixture.STORE_V2.replace("/ len(prices)", "/ max(len(prices), 1)")
DEMO = Path(__file__).resolve().parents[1] / "demo"


def commit(fx, files: dict[str, str | None], message: str, when: datetime) -> str:
    """A commit with no session: write (or, for None, delete) the files and commit them all."""
    for rel, text in files.items():
        if text is None:
            (fx.repo / rel).unlink()
        else:
            (fx.repo / rel).write_text(text)
    fixture._git(fx.repo, "add", "-A")
    fixture._git(fx.repo, "commit", "-q", "-m", message, when=when.strftime("%Y-%m-%dT%H:%M:%S+00:00"))
    return fixture._git(fx.repo, "rev-parse", "HEAD")


@pytest.fixture
def fx(tmp_path, monkeypatch, capsys):
    """The invented project, and after C5:

    C6  S5 rewrites app.py line 7 a second time (C1 wrote it, S2's C3 rewrote it)   S5 hash_in_output
    C7  renames store.py to shop_store.py and rewrites line 2, which S1's C2 wrote   no session
    C8  adds notes.txt: alpha one, beta two, gamma three                            no session
    C9  replaces all three with gamma three!, alpha one!, beta two!                 no session
    C10..C13  counter.txt's one line, n = 1 to n = 4                                no session
    """
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    fx = fixture.build(tmp_path)
    r = fixture.RECORDED_ROOT
    s5 = Transcript(S5, cwd=r, start=datetime(2026, 12, 9, 9, 0, 0))
    fx.runs["s5_prompt"] = s5.prompt("put a colon after shop")                            # 09:00:01
    s5.tool("Edit", {"file_path": f"{r}/app.py", "old_string": '"shop"', "new_string": '"shop:"'},
            "The file has been updated.", tool_use_result=edit_result(f"{r}/app.py"))   # :02-:03
    fx.commits["C6"] = commit(fx, {"app.py": APP_V3}, "colon", datetime(2026, 12, 9, 9, 0, 4))
    s5.bash_commit("git commit -qam colon", fx.commits["C6"][:7], "colon")              # :04-:05
    s5.write(fx.transcripts)
    fx.commits["C7"] = commit(fx, {"store.py": None, "shop_store.py": STORE_RENAMED}, "rename store",
                              datetime(2026, 12, 9, 10, 0, 0))
    fx.commits["C8"] = commit(fx, {"notes.txt": "alpha one\nbeta two\ngamma three\n"}, "notes",
                              datetime(2026, 12, 9, 11, 0, 0))
    fx.commits["C9"] = commit(fx, {"notes.txt": "gamma three!\nalpha one!\nbeta two!\n"}, "shout notes",
                              datetime(2026, 12, 9, 12, 0, 0))
    for n in range(1, 5):
        fx.commits[f"C{9 + n}"] = commit(fx, {"counter.txt": f"n = {n}\n"}, f"count {n}",
                                         datetime(2026, 12, 9, 13, n, 0))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    return fx


def run(fx, capsys, *args) -> tuple[int, str, str]:
    status = 0
    try:
        cli.main([*fx.args(), "why", *args])
    except SystemExit as e:
        status = e.code
    out = capsys.readouterr()
    return status, out.out, out.err


def history(fx, capsys, target: str, *flags: str) -> dict:
    status, out, _ = run(fx, capsys, target, "--history", "--json", *flags)
    assert status == 0
    return json.loads(out)


def chain(fx, a: dict) -> list[tuple]:
    """(commit name, path, number, text, session) per version, newest first."""
    names = {h: n for n, h in fx.commits.items()}
    return [(names[v["commit"]["hash"]], v["path"], v["number"], v["text"], v["session"] and v["session"]["id"])
            for v in a["history"]]


def comparable(a: dict) -> dict:
    return {k: v for k, v in a.items() if k not in ("engine", "ms")}


def test_a_line_rewritten_twice_across_sessions(fx, capsys):
    a = history(fx, capsys, "app.py:7")
    assert chain(fx, a) == [
        ("C6", "app.py", 7, '    print("shop:", total([float(a) for a in sys.argv[1:]]))', S5),
        ("C3", "app.py", 7, '    print("shop", total([float(a) for a in sys.argv[1:]]))', fixture.S2),
        ("C1", "app.py", 5, '    print("shop")', None),
    ]
    assert a["history_end"] == "new"
    assert [v["made_by"] and v["made_by"]["run_id"] for v in a["history"]] == [
        fx.runs["s5_prompt"], fx.runs["s2_prompt1"], None]
    assert comparable(a) == comparable(history(fx, capsys, "app.py:7", "--sql"))
    _, out, _ = run(fx, capsys, "app.py:7", "--history")
    lines = out.splitlines()
    c6, c3, c1 = (fx.commits[n][:7] for n in ("C6", "C3", "C1"))
    assert lines[0] == "Line 7 of app.py: 2 earlier versions"
    assert lines[1] == '  now  print("shop:", total([float(a) for a in sys.argv[1:]]))'
    assert lines[2] == f'  <- Commit {c6}  "colon"  2026-12-09 09:00 UTC'
    assert lines[3] == f"  <- Session {S5[:8]}  2026-12-09, 1 prompt  (rule: hash_in_output)"
    assert lines[4] == '  <- Prompt 1 of 1  "put a colon after shop"'
    assert lines[5] == '  was  print("shop", total([float(a) for a in sys.argv[1:]]))'
    assert lines[6] == f'  <- Commit {c3}  "show total"  2026-12-06 15:00 UTC'
    assert '  <- Prompt 1 of 2  "make the page show the total"' in lines
    assert lines[-5:] == ['  was  print("shop")', f'  <- Commit {c1}  "initial app"  2026-12-06 13:00 UTC',
                          "     no session in the store is tied to this commit", f"  new in {c1}: it replaced nothing",
                          lines[-1]]
    assert lines[-1].startswith(f"ids: commit={fx.commits['C6']} session={S5} run={fx.runs['s5_prompt']}; ")
    assert lines[-1].endswith(f"; commit={fx.commits['C1']}")


def test_a_line_never_rewritten(fx, capsys):
    a = history(fx, capsys, "shop_store.py:6")
    assert chain(fx, a) == [("C4", "store.py", 6, "    return len(items)", fixture.S3)]
    assert a["history_end"] == "new"
    _, out, _ = run(fx, capsys, "shop_store.py:6", "--history")
    assert out.splitlines()[0] == "Line 6 of shop_store.py: no earlier versions"
    assert "  (in store.py)" in out.splitlines()[1]


def test_an_uncommitted_line(fx, capsys):
    with (fx.repo / "app.py").open("a") as f:
        f.write("# not committed\n")
    a = history(fx, capsys, "app.py:12")
    assert a["history"] == [] and a["history_end"] == "uncommitted" and a["line"]["commit"] is None
    _, out, _ = run(fx, capsys, "app.py:12", "--history")
    assert out == "Line 12 of app.py: not committed yet, so it has no earlier version\n"


def test_a_commit_no_session_made(fx, capsys):
    a = history(fx, capsys, "README.md:3")
    assert chain(fx, a) == [("C5", "README.md", 3, "A tiny shop.", None)]
    assert a["history"][0]["made"] is None and a["history"][0]["prompts"] == []
    _, out, _ = run(fx, capsys, "README.md:3", "--history")
    assert "     no session in the store is tied to this commit" in out.splitlines()


def test_a_renamed_file(fx, capsys):
    a = history(fx, capsys, "shop_store.py:2")
    assert chain(fx, a) == [
        ("C7", "shop_store.py", 2, "    return sum(prices) / max(len(prices), 1)", None),
        ("C2", "store.py", 2, "    return sum(prices) / len(prices)", fixture.S1),
    ]
    assert a["history_end"] == "new"
    assert comparable(a) == comparable(history(fx, capsys, "shop_store.py:2", "--sql"))
    _, out, _ = run(fx, capsys, "shop_store.py:2", "--history")
    assert "  was  return sum(prices) / len(prices)  (in store.py)" in out.splitlines()


def test_several_replaced_lines_pick_the_most_similar(fx, capsys):
    for n, (text, was, number) in enumerate([("gamma three!", "gamma three", 3), ("alpha one!", "alpha one", 1),
                                              ("beta two!", "beta two", 2)], start=1):
        a = history(fx, capsys, f"notes.txt:{n}")
        assert chain(fx, a) == [("C9", "notes.txt", n, text, None), ("C8", "notes.txt", number, was, None)]


def test_a_line_unlike_what_it_replaced_is_new():
    assert why._earlier("DECIMALS = {", ["from decimal import Decimal"], ["a", "DECIMALS = {"], 1) is None
    assert why._earlier("DECIMALS = {", ["from decimal import Decimal"], ["DECIMALS = {"], 0) == 0  # one line for one line, however unlike
    assert why._earlier("same", ["same", "same"], ["a", "same"], 1) == 1  # a tie keeps the offset


def test_the_cap(fx, capsys, monkeypatch):
    a = history(fx, capsys, "counter.txt:1")
    assert [v["text"] for v in a["history"]] == ["n = 4", "n = 3", "n = 2", "n = 1"]
    assert a["history_end"] == "new"
    monkeypatch.setattr(why, "MAX_HISTORY", 2)
    a = history(fx, capsys, "counter.txt:1")
    assert [v["text"] for v in a["history"]] == ["n = 4", "n = 3"]
    assert a["history_end"] == "cap"
    _, out, _ = run(fx, capsys, "counter.txt:1", "--history")
    assert "  stopped after 2 versions; older versions are not followed" in out.splitlines()


@pytest.mark.parametrize("target", ["C2", "error", "add count"])
def test_history_needs_a_line(fx, capsys, target):
    status, out, err = run(fx, capsys, fx.commits.get(target, target), "--history")
    assert status == 2 and out == ""
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: --history needs a file:line target")


def test_json_shape(fx, capsys):
    a = history(fx, capsys, "app.py:7")
    plain = json.loads(run(fx, capsys, "app.py:7", "--json")[1])
    assert "history" not in plain and set(a) == set(plain) | {"history", "history_end"}
    for v in a["history"]:
        assert set(v) == {"path", "number", "text", "commit", "session", "made", "prompts", "made_by",
                          "continues", "changed", "tasks"}
    # Without --history the answer and its text are as before.
    assert {k: a[k] for k in plain if k != "ms"} == {k: plain[k] for k in plain if k != "ms"}


def test_the_committed_demo(tmp_path, monkeypatch, capsys):
    root = tmp_path / "clone"
    shutil.copytree(DEMO, root / "demo", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.chdir(root)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))

    def demo(*flags):
        cli.main(["demo", "why", "tally/invoice.py:101", "--history", *flags])
        return capsys.readouterr().out

    # The CSV line: written by the --csv session, then rewritten by the rounding session, each
    # for its own task from the kickoff call.
    a = json.loads(demo("--json"))
    assert [(v["commit"]["short"], v["number"], v["text"].strip()) for v in a["history"]] == [
        ("4a4f7e9", 100, "writer.writerow([customer, currency, round_total(amount, currency)])"),
        ("e5e94a1", 77, 'writer.writerow([customer, currency, amount.quantize(Decimal("0.01"))])'),
    ]
    assert [v["session"]["id"][:8] for v in a["history"]] == ["895b3fa1", "5d67fa87"]
    assert [v["made_by"]["index"] for v in a["history"]] == [1, 3]
    assert [[t["id"] for t in v["tasks"]] for v in a["history"]] == [["task_59ee4c9e"], ["task_630e1da7"]]
    assert a["history_end"] == "new"
    assert comparable(a) == comparable(json.loads(demo("--json", "--sql")))
    lines = demo().splitlines()
    assert lines[0] == "Line 101 of tally/invoice.py: 1 earlier version"
    assert lines[-2] == "  new in e5e94a1: it replaced nothing"


# Git C-quotes these names in blame and diff headers; the last also ends a quoted diff header
# with a tab, since it holds a space.
@pytest.mark.parametrize("name", ["café.py", 'a"b.py', 'q "é.py'])
def test_history_follows_quoted_file_names(fx, capsys, name):
    commit(fx, {name: "v = 1\n"}, "add", datetime(2026, 12, 10, 9, 0, 0))
    commit(fx, {name: "v = 2\n"}, "bump", datetime(2026, 12, 10, 10, 0, 0))
    cli.main([*fx.args(), "ingest", "--json"])
    capsys.readouterr()
    a = history(fx, capsys, f"{name}:1")
    assert [v["text"] for v in a["history"]] == ["v = 2", "v = 1"]
    assert all(v["path"] == name for v in a["history"])
    assert a["history_end"] == "new"
