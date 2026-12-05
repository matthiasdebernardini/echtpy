"""demo/record/publish.py: what a recording keeps when it is copied into demo/."""
import importlib.util
import json
import sys
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "publish", Path(__file__).parents[1] / "demo" / "record" / "publish.py")
publish = importlib.util.module_from_spec(SPEC)
# No bytecode cache beside the script: demo/ holds only what is published, and the gate reads all of it.
_write, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    SPEC.loader.exec_module(publish)
finally:
    sys.dont_write_bytecode = _write


def line(type: str, **extra) -> str:
    return json.dumps({"type": type, **extra}) + "\n"


def test_publish_keeps_user_and_assistant_records_whole_and_outlines_the_rest(tmp_path):
    out, demo = tmp_path / "out", tmp_path / "demo"
    folder = out / "projects" / "-work-tally"
    sub = folder / "s1" / "subagents"
    sub.mkdir(parents=True)
    (out / "app.bundle").write_bytes(b"# v2 git bundle\n")
    (out / "errors.jsonl").write_text('{"id": "err_0000000001"}\n')
    (out / "claude-version.txt").write_text("9.9.9 (Claude Code)\n")
    whole = [line("user", uuid="u1"), line("assistant", uuid="a1"), line("user", uuid="u2")]
    full = [line("attachment", uuid="x1", parentUuid="u1", timestamp="2026-12-06T10:00:00Z", sessionId="s1",
                 cwd="/work/tally", rendered=["the system prompt"]),
            line("api-request", id="r1", timestamp="2026-12-06T10:00:01Z", sessionId="s1", params={"tools": ["Bash"]})]
    outline = [line("attachment", uuid="x1", parentUuid="u1", timestamp="2026-12-06T10:00:00Z", sessionId="s1",
                    cwd="/work/tally"),
               line("api-request", timestamp="2026-12-06T10:00:01Z", sessionId="s1")]
    (folder / "s1.jsonl").write_text(whole[0] + full[0] + whole[1] + full[1] + "\n" + whole[2])
    (sub / "agent-a.jsonl").write_text(line("assistant", uuid="a2") + line("system", note="x"))
    (sub / "agent-a.meta.json").write_text('{"toolUseId": "toolu_1"}')
    # An earlier recording's transcripts must not survive beside the new ones.
    (demo / "transcripts" / "-old").mkdir(parents=True)
    (demo / "transcripts" / "-old" / "gone.jsonl").write_text(line("user"))

    recorded = publish.publish(out, demo)

    published = (demo / "transcripts" / "-work-tally" / "s1.jsonl").read_text()
    # The same number of lines in the same order, so a line number means the same in both copies.
    assert published.splitlines(keepends=True) == [whole[0], line(**json.loads(outline[0])), whole[1],
                                                   line(**json.loads(outline[1])), "{}\n", whole[2]]
    assert "system prompt" not in published and "Bash" not in published
    assert (demo / "transcripts" / "-work-tally" / "s1" / "subagents" / "agent-a.jsonl").read_text() == (
        line("assistant", uuid="a2") + line("system"))
    assert json.loads((demo / "transcripts" / "-work-tally" / "s1" / "subagents" / "agent-a.meta.json").read_text()) == {"toolUseId": "toolu_1"}
    assert not (demo / "transcripts" / "-old").exists()
    assert (demo / "app.bundle").read_bytes() == b"# v2 git bundle\n"
    assert (demo / ".echtpy-log" / "errors.jsonl").read_text() == '{"id": "err_0000000001"}\n'
    assert recorded == json.loads((demo / "recorded.json").read_text())
    assert recorded["recorded_root"] == "/work/tally"
    assert recorded["claude_code"] == "9.9.9 (Claude Code)"
    assert recorded["transcript_records_whole"] == {"assistant": 2, "user": 2}
    assert recorded["transcript_records_outlined"] == {"?": 1, "api-request": 1, "attachment": 1, "system": 1}
    sizes = sum(f.stat().st_size for f in (demo / "transcripts").rglob("*.jsonl"))
    assert recorded["transcript_bytes_published"] == sizes
    full_size = sum(f.stat().st_size for f in (out / "projects").rglob("*.jsonl"))
    assert recorded["transcript_bytes_left_out"] == full_size - sizes


def bare_recording(out: Path) -> None:
    """An out folder with only what every recording has."""
    (out / "projects").mkdir(parents=True)
    (out / "app.bundle").write_bytes(b"# v2 git bundle\n")
    (out / "errors.jsonl").write_text('{"id": "err_0000000001"}\n')
    (out / "claude-version.txt").write_text("9.9.9 (Claude Code)\n")


def test_publish_copies_and_counts_the_meetings_and_tasks(tmp_path):
    out, demo = tmp_path / "out", tmp_path / "demo"
    bare_recording(out)
    (out / "meetings").mkdir()
    (out / "meetings" / "shopcall-2026-12-01.json").write_text('{"id": "shopcall-2026-12-01"}')
    tasks = '{"id": "task_1a2b3c4d"}\n{"id": "task_2b3c4d5e"}\n'
    (out / "tasks.jsonl").write_text(tasks)

    recorded = publish.publish(out, demo)

    log = demo / ".echtpy-log"
    assert (log / "meetings" / "shopcall-2026-12-01.json").read_text() == '{"id": "shopcall-2026-12-01"}'
    assert (log / "tasks.jsonl").read_text() == tasks
    assert recorded["meetings"] == 1 and recorded["tasks"] == 2
    assert recorded == json.loads((demo / "recorded.json").read_text())


def test_publish_removes_the_meetings_and_tasks_of_an_older_recording(tmp_path):
    out, demo = tmp_path / "out", tmp_path / "demo"
    bare_recording(out)
    (out / "meetings").mkdir()
    (out / "meetings" / "new.json").write_text("{}")
    (out / "tasks.jsonl").write_text('{"id": "task_1a2b3c4d"}\n')
    (demo / ".echtpy-log" / "meetings").mkdir(parents=True)
    (demo / ".echtpy-log" / "meetings" / "old.json").write_text("{}")
    (demo / ".echtpy-log" / "tasks.jsonl").write_text('{"id": "task_0old0old"}\n{"id": "task_1old1old"}\n')

    recorded = publish.publish(out, demo)

    assert sorted(p.name for p in (demo / ".echtpy-log" / "meetings").iterdir()) == ["new.json"]
    assert (demo / ".echtpy-log" / "tasks.jsonl").read_text() == '{"id": "task_1a2b3c4d"}\n'
    assert recorded["meetings"] == 1 and recorded["tasks"] == 1


def test_publish_without_meetings_or_tasks_leaves_none_and_counts_zero(tmp_path):
    out, demo = tmp_path / "out", tmp_path / "demo"
    bare_recording(out)
    (demo / ".echtpy-log" / "meetings").mkdir(parents=True)
    (demo / ".echtpy-log" / "meetings" / "old.json").write_text("{}")
    (demo / ".echtpy-log" / "tasks.jsonl").write_text('{"id": "task_0old0old"}\n')

    recorded = publish.publish(out, demo)

    assert not (demo / ".echtpy-log" / "meetings").exists()
    assert not (demo / ".echtpy-log" / "tasks.jsonl").exists()
    assert recorded["meetings"] == 0 and recorded["tasks"] == 0


def test_publish_removes_the_ask_runs_of_an_older_recording(tmp_path):
    out, demo = tmp_path / "out", tmp_path / "demo"
    bare_recording(out)
    (demo / ".echtpy-log" / "asks").mkdir(parents=True)
    (demo / ".echtpy-log" / "asks" / "0123456789ab.jsonl").write_text("{}\n")

    publish.publish(out, demo)

    assert not (demo / ".echtpy-log" / "asks").exists()
    assert (demo / ".echtpy-log" / "errors.jsonl").exists()


def test_publish_copies_the_log_records_and_removes_an_older_recordings(tmp_path):
    out, demo = tmp_path / "out", tmp_path / "demo"
    bare_recording(out)
    (demo / ".echtpy-log").mkdir(parents=True)
    (demo / ".echtpy-log" / "logs.jsonl").write_text('{"id": "log_000000000000000a"}\n')

    publish.publish(out, demo)
    assert not (demo / ".echtpy-log" / "logs.jsonl").exists()

    (out / "logs.jsonl").write_text('{"id": "log_000000000000000b"}\n')
    publish.publish(out, demo)
    assert (demo / ".echtpy-log" / "logs.jsonl").read_text() == '{"id": "log_000000000000000b"}\n'
