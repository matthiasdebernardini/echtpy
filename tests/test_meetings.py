"""A meeting transcript as a source, tasks made from one of its sentences, and the prompts and
commits that name a task. Every transcript here is invented."""
import json
from datetime import datetime
from pathlib import Path

import duckdb
import pytest
import relate

import fixture
from cc_records import Transcript, text_block, write_result
from echtpy import cli, meetings, schema, why

S5 = "11111111-0000-4000-8000-000000000005"
S6 = "11111111-0000-4000-8000-000000000006"
MEETING_ID = "mtg-2026-12-01-kickoff"
PREFIX = "seg_mtg-2026"
PLANTED = ["ana.private@example.invalid", "PRIVATE-NOTE-PLANTED-42", "SUMMARY-PLANTED-77",
           "INDEXED-PLANTED-9", "EXTRA-PLANTED-5", "WORD-PLANTED-3", "123456"]
MEETING = {
    "id": MEETING_ID,
    "datetime": "2026-12-01T15:00:00-06:00",
    "title": "Kickoff with the shop owner",
    "speakers": [{"number": 0, "name": "Ana"}, {"number": 1, "name": "Ben"}],  # speaker 2 has no name
    "attendees": [{"name": "Ana", "email": "ana.private@example.invalid"}],
    "summary": "SUMMARY-PLANTED-77",
    "privateNotes": "PRIVATE-NOTE-PLANTED-42",
    "indexedSpeakerNames": ["INDEXED-PLANTED-9"],
    "durationMs": 123456,
    "extraKey": "EXTRA-PLANTED-5",
    "segments": [
        {"text": " The export button", "start": 1.0, "end": 2.0, "speaker": 0, "words": [{"w": "WORD-PLANTED-3"}]},
        {"text": "is broken on Safari.", "start": 2.0, "end": 4.5, "speaker": 0},
        {"text": "I will look at it.", "start": 65.2, "end": 67.0, "speaker": 1},
        {"text": "Thanks.", "start": 67.5, "end": 68.0, "speaker": 2},
        {"text": "Also the totals", "start": 70, "end": 71, "speaker": 0},
        {"text": "round wrong.", "start": 71, "end": 72.5, "speaker": 0},
    ],
}
SEG = {"text": "x", "start": 1, "end": 2, "speaker": 0}
ONE_SEG = json.dumps({**MEETING, "segments": [SEG]})
TURNS = [
    {"idx": 1, "speaker": "Ana", "start": 1.0, "end": 4.5, "text": "The export button is broken on Safari."},
    {"idx": 2, "speaker": "Ben", "start": 65.2, "end": 67.0, "text": "I will look at it."},
    {"idx": 3, "speaker": "Speaker 2", "start": 67.5, "end": 68.0, "text": "Thanks."},
    {"idx": 4, "speaker": "Ana", "start": 70.0, "end": 72.5, "text": "Also the totals round wrong."},
]


@pytest.fixture
def fx(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    return fixture.build(tmp_path)


def run(fx, capsys, *args) -> tuple[int, str, str]:
    status = 0
    try:
        cli.main([*fx.args(), *args])
    except SystemExit as e:
        status = e.code or 0
    out = capsys.readouterr()
    return status, out.out, out.err


def ok(fx, capsys, *args) -> str:
    status, out, err = run(fx, capsys, *args)
    assert status == 0, err
    return out


def user_error(fx, capsys, *args) -> str:
    status, out, err = run(fx, capsys, *args)
    assert (status, out) == (2, "")
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: ")
    return err


def write_meeting(fx, meeting=MEETING, name="meeting.json"):
    path = fx.root / name
    path.write_text(json.dumps(meeting))
    return path


def rows(fx, sql: str) -> list[tuple]:
    con = duckdb.connect()
    for t in schema.TABLE_NAMES:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM '{fx.store / 'tables' / f'{t}.parquet'}'")
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def cypher(fx, query: str) -> list[dict]:
    g = relate.connect(str(fx.store / "links.rl"), read_only=True)
    try:
        return [dict(r) for r in g.execute(query)]
    finally:
        g.close()


def test_add_keeps_only_the_allowlist_and_joins_turns(fx, capsys):
    out = ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    stored = fx.log / "meetings" / f"{MEETING_ID}.json"
    assert out == f"added meeting {MEETING_ID} (Kickoff with the shop owner) with 4 turns to {stored}\n"
    kept = json.loads(stored.read_text())
    assert kept == {"id": MEETING_ID, "title": "Kickoff with the shop owner",
                    "datetime": "2026-12-01T15:00:00-06:00", "turns": TURNS}
    text = stored.read_text()
    for value in PLANTED:
        assert value not in text
    # Adding it again rewrites the same file.
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    assert stored.read_text() == text and len(list(stored.parent.iterdir())) == 1


@pytest.mark.parametrize("change", [
    "not json", [], {"segments": []},
    {**MEETING, "id": "../evil"}, {**MEETING, "id": "a b"}, {**MEETING, "id": 7},
    {**MEETING, "datetime": "yesterday"},
    {**MEETING, "segments": [{"text": "x", "start": "1", "end": 2, "speaker": 0}]},
    {**MEETING, "segments": [{"text": "x", "start": 1, "end": 2, "speaker": True}]},
    {**MEETING, "segments": [{"text": None, "start": 1, "end": 2, "speaker": 0}]},
    {**MEETING, "speakers": "Ana"},
    # An offset must be a number of seconds from 0 to one week: NaN, infinity, a negative, a
    # float past BIGINT once in milliseconds, and an int too big for float() are refused.
    *(ONE_SEG.replace('"start": 1', f'"start": {v}')
      for v in ["Infinity", "NaN", "-Infinity", "1e400", "1e300", "-1", "1" + "0" * 400]),
    ONE_SEG.replace('"end": 2', '"end": Infinity'),
])
def test_a_bad_file_is_a_user_error(fx, capsys, change):
    path = fx.root / "bad.json"
    path.write_text(change if isinstance(change, str) else json.dumps(change))
    user_error(fx, capsys, "meetings", "add", str(path))
    user_error(fx, capsys, "meetings", "add", str(fx.root / "missing.json"))
    assert not (fx.log / "meetings").exists()


def test_a_stored_meeting_with_a_bad_offset_is_skipped(fx, capsys):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    turn = '{"idx": 1, "speaker": "A", "start": %s, "end": %s, "text": "Safari t"}'
    for name, start, end in [("x", "Infinity", "1"), ("y", "1" + "0" * 400, "1"), ("z", "1", "NaN")]:
        (fx.log / "meetings" / f"{name}.json").write_text(
            f'{{"id": "{name}", "title": "t", "datetime": "2026-12-01T00:00:00Z", "turns": [{turn % (start, end)}]}}')
    status, _, err = run(fx, capsys, "ingest")
    assert status == 0
    for name in "xyz":
        assert f"echtpy: skipped meetings/{name}.json: not an offset" in err
    assert "The export button is broken on Safari." in ok(fx, capsys, "why", "Safari")


def test_segment_ids_that_would_collide_are_refused(fx, capsys):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    other = {**MEETING, "id": "mtg-2026-12-08-review"}
    err = user_error(fx, capsys, "meetings", "add", str(write_meeting(fx, other, "other.json")))
    assert "mtg-2026-12-01-kickoff" in err
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx, {**MEETING, "id": "mtg2-2026"}, "other.json")))


def test_re_adding_a_meeting_cannot_change_a_cited_sentence(fx, capsys):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    task_id = ok(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_4", "round totals right").strip()
    stored = fx.log / "meetings" / f"{MEETING_ID}.json"
    before = stored.read_bytes()
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    # A new first turn moves every later one: turn 4 would become "Thanks.".
    first = {"text": "Hi.", "start": 0, "end": 0.5, "speaker": 1}
    err = user_error(fx, capsys, "meetings", "add",
                     str(write_meeting(fx, {**MEETING, "segments": [first, *MEETING["segments"]]})))
    assert task_id in err and f"{PREFIX}_4" in err
    assert stored.read_bytes() == before
    user_error(fx, capsys, "meetings", "add", str(write_meeting(fx, {**MEETING, "segments": MEETING["segments"][:-2]})))
    assert stored.read_bytes() == before
    # Naming a speaker, renaming the cited turn's speaker, or moving the times keeps the text.
    named = {**MEETING, "speakers": [*MEETING["speakers"], {"number": 2, "name": "Cleo"}]}
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx, named)))
    renamed = {**MEETING, "speakers": [{"number": 0, "name": "Anna"}, MEETING["speakers"][1]]}
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx, renamed)))
    assert json.loads(stored.read_text())["turns"][3]["speaker"] == "Anna"
    moved = [{**s, "start": s["start"] + 0.1, "end": s["end"] + 0.1} for s in MEETING["segments"]]
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx, {**MEETING, "segments": moved})))


@pytest.mark.parametrize("spoil", [
    lambda text: text[:-5],                                            # not JSON any more
    lambda text: text.replace('"start": 70.0', '"start": 1e300'),     # an offset today's reader refuses
])
def test_a_kept_meeting_that_cannot_be_read_is_not_overwritten_under_a_task(fx, capsys, spoil):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    stored = fx.log / "meetings" / f"{MEETING_ID}.json"
    stored.write_text(spoil(stored.read_text()))
    before = stored.read_bytes()
    # With no task made from it there is nothing to protect.
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    stored.write_bytes(before)
    task_id = f"task_{'0' * 8}"
    (fx.log / "tasks.jsonl").write_text(json.dumps(
        {"id": task_id, "ts": "2026-12-01T22:00:00+00:00", "title": "t", "segment_id": f"{PREFIX}_4"}) + "\n")
    first = {"text": "Hi.", "start": 0, "end": 0.5, "speaker": 1}
    err = user_error(fx, capsys, "meetings", "add",
                     str(write_meeting(fx, {**MEETING, "segments": [first, *MEETING["segments"]]})))
    assert str(stored) in err and task_id in err
    assert stored.read_bytes() == before


def test_tasks_add_and_its_refusal(fx, capsys):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    task_id = ok(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_1", "fix the export button").strip()
    assert task_id.startswith("task_") and len(task_id) == 13 and int(task_id[5:], 16) >= 0
    (line,) = (fx.log / "tasks.jsonl").read_text().splitlines()
    got = json.loads(line)
    assert datetime.fromisoformat(got.pop("ts")).utcoffset().total_seconds() == 0
    assert got == {"id": task_id, "title": "fix the export button", "segment_id": f"{PREFIX}_1"}
    user_error(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_5", "no such turn")
    user_error(fx, capsys, "tasks", "add", "--from", "seg_nothing_1", "no such meeting")
    assert len((fx.log / "tasks.jsonl").read_text().splitlines()) == 1


def build_linked(fx, capsys) -> str:
    """A meeting, a task from its first turn, a session whose prompts name the task (once as a
    whole token, once not), and two commits (one naming it in the body, one not as a token)."""
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    task_id = ok(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_1", "fix the export button").strip()
    s5 = Transcript(S5, cwd=fixture.RECORDED_ROOT, start=datetime(2026, 12, 9, 9, 0, 0))
    fx.runs["s5_cites"] = s5.prompt(f"work on {task_id}: the export button")
    s5.assistant([text_block("On it.")])
    fx.runs["s5_not_token"] = s5.prompt(f"look at {task_id}0 and x{task_id}")
    s5.assistant([text_block("Done.")])
    s5.write(fx.transcripts)
    fx.commits["C6"] = fixture._commit(fx.repo, {"export.py": "x = 1\n"}, f"fix export\n\nFor {task_id}.",
                                       datetime(2026, 12, 9, 10, 0, 0))
    fixture._commit(fx.repo, {"export.py": "x = 2\n"}, f"tidy {task_id}_old", datetime(2026, 12, 9, 11, 0, 0))
    return task_id


def test_ingest_links_meeting_task_prompt_and_commit(fx, capsys):
    task_id = build_linked(fx, capsys)
    # A malformed meeting file and malformed task lines are skipped with one warning each.
    (fx.log / "meetings" / "broken.json").write_text(json.dumps(
        {"id": "broken", "title": "x", "datetime": "2026-12-01T00:00:00Z",
         "turns": [{"idx": 1, "speaker": "A", "start": "zero", "end": 1, "text": "t"}]}))
    with (fx.log / "tasks.jsonl").open("a") as f:
        f.write("not json\n")
        f.write(json.dumps({"id": "task_zz", "ts": "2026-12-09T00:00:00Z", "title": "t", "segment_id": "s"}) + "\n")
        f.write(json.dumps({"id": "task_0000aaaa", "ts": 5, "title": "t", "segment_id": "s"}) + "\n")
    status, out, err = run(fx, capsys, "ingest", "--json")
    assert status == 0
    assert err.splitlines() == ["echtpy: skipped meetings/broken.json: not a number: 'zero'",
                                "echtpy: skipped 3 malformed line(s) in tasks.jsonl"]
    summary = json.loads(out)
    assert {t: summary["tables"][t] for t in ("meetings", "segments", "tasks", "task_refs")} == \
        {"meetings": 1, "segments": 4, "tasks": 1, "task_refs": 2}
    assert rows(fx, "SELECT * FROM meetings") == [
        (MEETING_ID, "Kickoff with the shop owner", datetime(2026, 12, 1, 21, 0), 4, f"meetings/{MEETING_ID}.json")]
    assert rows(fx, "SELECT * FROM segments ORDER BY idx") == [
        (f"{PREFIX}_{t['idx']}", MEETING_ID, t["idx"], t["speaker"], t["start"], t["end"], t["text"]) for t in TURNS]
    assert rows(fx, "SELECT task_id, title, segment_id, source_line FROM tasks") == [
        (task_id, "fix the export button", f"{PREFIX}_1", 1)]
    assert sorted(rows(fx, "SELECT * FROM task_refs")) == [
        (task_id, "commit", fx.commits["C6"]), (task_id, "run", fx.runs["s5_cites"])]

    assert summary["nodes"] == {**fixture.EXPECTED_NODES, "Commit": 7, "File": 5, "Run": 8, "Session": 4,
                                     "Meeting": 1, "Segment": 4, "Task": 1}
    for rel, n in {"SAID": 4, "FROM": 1, "CITES": 1, "FOR": 1}.items():
        assert summary["relationships"][rel] == n
    path = cypher(fx, """
        MATCH (c:Commit)-[:FOR]->(t:Task)-[:FROM]->(s:Segment)<-[:SAID]-(m:Meeting), (u:Run)-[:CITES]->(t)
        RETURN c.hash AS commit, t.id AS task, t.title AS title, s.id AS segment, s.idx AS idx,
               s.speaker AS speaker, s.start_s AS start_s, s.text AS text, m.id AS meeting, m.title AS mtitle,
               m.ms AS ms, u.id AS run""")
    assert path == [{"commit": fx.commits["C6"], "task": task_id, "title": "fix the export button",
                     "segment": f"{PREFIX}_1", "idx": 1, "speaker": "Ana", "start_s": 1.0,
                     "text": "The export button is broken on Safari.", "meeting": MEETING_ID,
                     "mtitle": "Kickoff with the shop owner",
                     "ms": int(datetime.fromisoformat(MEETING["datetime"]).timestamp() * 1000),
                     "run": fx.runs["s5_cites"]}]

    # A second ingest gives the same rows.
    before = {t: sorted(map(repr, rows(fx, f"SELECT * FROM {t}"))) for t in schema.TABLE_NAMES}
    run(fx, capsys, "ingest", "--json")
    assert {t: sorted(map(repr, rows(fx, f"SELECT * FROM {t}"))) for t in schema.TABLE_NAMES} == before


def test_the_listing_commands(fx, capsys):
    task_id = build_linked(fx, capsys)
    ok(fx, capsys, "ingest")
    assert ok(fx, capsys, "meetings") == f"{MEETING_ID}  2026-12-01 21:00     4 turns  Kickoff with the shop owner\n"
    assert json.loads(ok(fx, capsys, "meetings", "--json")) == {"meetings": [
        {"id": MEETING_ID, "title": "Kickoff with the shop owner", "started_at": "2026-12-01T21:00:00", "turns": 4}]}
    show = ok(fx, capsys, "meetings", "show", "mtg-2026")
    assert show == (f"Meeting {MEETING_ID}  2026-12-01 21:00  Kickoff with the shop owner\n"
                    f"{PREFIX}_1  [00:01] Ana: The export button is broken on Safari.\n"
                    f"{PREFIX}_2  [01:05] Ben: I will look at it.\n"
                    f"{PREFIX}_3  [01:07] Speaker 2: Thanks.\n"
                    f"{PREFIX}_4  [01:10] Ana: Also the totals round wrong.\n")
    got = json.loads(ok(fx, capsys, "meetings", "show", MEETING_ID, "--json"))
    assert got["id"] == MEETING_ID and [t["segment_id"] for t in got["turns"]] == [f"{PREFIX}_{i}" for i in range(1, 5)]
    assert got["turns"][0] == {"segment_id": f"{PREFIX}_1", "idx": 1, "speaker": "Ana", "start_s": 1.0,
                               "end_s": 4.5, "text": "The export button is broken on Safari."}
    user_error(fx, capsys, "meetings", "show", "nope")

    short = fx.commits["C6"][:7]
    assert ok(fx, capsys, "tasks") == (
        f"{task_id}  fix the export button\n"
        f"  from {PREFIX}_1  [00:01] Ana: The export button is broken on Safari.  (Kickoff with the shop owner)\n"
        f"  prompts: {fx.runs['s5_cites']}\n"
        f"  commits: {short}\n")
    (t,) = json.loads(ok(fx, capsys, "tasks", "--json"))["tasks"]
    assert t["id"] == task_id and t["runs"] == [fx.runs["s5_cites"]]
    assert t["commits"] == [{"hash": fx.commits["C6"], "short": short, "via": "commit"}]
    assert t["sentence"] == {"segment_id": f"{PREFIX}_1", "meeting_id": MEETING_ID,
                             "meeting_title": "Kickoff with the shop owner", "speaker": "Ana", "start_s": 1.0,
                             "text": "The export button is broken on Safari."}


def build_cited_earlier(fx, capsys) -> tuple[str, str]:
    """build_linked, a second task from turn 4, and a session that cites task 1 in prompt 1,
    commits C7 in prompt 2 without naming it, cites task 2 in prompt 3, after C7, and commits C8
    naming task 2 in prompt 4."""
    task_1 = build_linked(fx, capsys)
    task_2 = ok(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_4", "round totals right").strip()
    r = fixture.RECORDED_ROOT
    s6 = Transcript(S6, cwd=r, start=datetime(2026, 12, 9, 12, 0, 0))
    fx.runs["s6_1"] = s6.prompt(f"make export work on Safari, see {task_1}")
    s6.tool("Write", {"file_path": f"{r}/safari.py", "content": "y = 1\n"}, "File created.",
            tool_use_result=write_result(f"{r}/safari.py", "y = 1\n"))
    fx.runs["s6_2"] = s6.prompt("commit it")
    c7 = fx.commits["C7"] = fixture._commit(fx.repo, {"safari.py": "y = 1\n"}, "export on Safari",
                                            datetime(2026, 12, 9, 12, 0, 5))
    s6.bash_commit("git commit -qm 'export on Safari'", c7[:7], "export on Safari")
    fx.runs["s6_3"] = s6.prompt(f"next, {task_2}")
    s6.tool("Write", {"file_path": f"{r}/totals.py", "content": "z = 1\n"}, "File created.",
            tool_use_result=write_result(f"{r}/totals.py", "z = 1\n"))
    fx.runs["s6_4"] = s6.prompt("commit it")
    c8 = fx.commits["C8"] = fixture._commit(fx.repo, {"totals.py": "z = 1\n"}, f"round totals\n\nFor {task_2}.",
                                            datetime(2026, 12, 9, 12, 0, 11))
    s6.bash_commit("git commit -qm 'round totals'", c8[:7], "round totals")
    s6.write(fx.transcripts)
    ok(fx, capsys, "ingest")
    return task_1, task_2


def test_tasks_list_commits_made_after_a_prompt_that_cites_them(fx, capsys):
    task_1, task_2 = build_cited_earlier(fx, capsys)
    c6, c7, c8 = fx.commits["C6"], fx.commits["C7"], fx.commits["C8"]
    got = {t["id"]: t for t in json.loads(ok(fx, capsys, "tasks", "--json"))["tasks"]}
    assert got[task_1]["commits"] == [{"hash": c6, "short": c6[:7], "via": "commit"},
                                      {"hash": c7, "short": c7[:7], "via": "prompt"},
                                      {"hash": c8, "short": c8[:7], "via": "prompt"}]
    assert got[task_2]["commits"] == [{"hash": c8, "short": c8[:7], "via": "both"}]
    text = ok(fx, capsys, "tasks").splitlines()
    commits_line = {line.split()[0]: text[i + 3] for i, line in enumerate(text) if line.startswith("task_")}
    assert commits_line == {task_1: f"  commits: {c6[:7]}, {c7[:7]} (after a prompt), {c8[:7]} (after a prompt)",
                            task_2: f"  commits: {c8[:7]}"}
    # echtpy tasks and echtpy why task_<id> give the same commits, by the same rule.
    for task_id, t in got.items():
        for engine in ([], ["--sql"]):
            made_for = json.loads(ok(fx, capsys, "why", task_id, "--json", *engine))["made_for"]
            assert made_for["count"] <= why.MAX_HITS
            assert {(c["id"], c["via"]) for c in made_for["commits"]} == \
                {(c["hash"], c["via"]) for c in t["commits"]}


def test_tasks_needs_the_store(fx, capsys):
    for args in (["tasks"],):
        assert "run echtpy ingest first" in user_error(fx, capsys, *args)


def test_add_then_show_needs_no_ingest(fx, capsys):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    assert ok(fx, capsys, "meetings", "show", "mtg-2026") == (
        f"Meeting {MEETING_ID}  2026-12-01 21:00  Kickoff with the shop owner\n"
        f"{PREFIX}_1  [00:01] Ana: The export button is broken on Safari.\n"
        f"{PREFIX}_2  [01:05] Ben: I will look at it.\n"
        f"{PREFIX}_3  [01:07] Speaker 2: Thanks.\n"
        f"{PREFIX}_4  [01:10] Ana: Also the totals round wrong.\n")
    listed = ok(fx, capsys, "meetings", "--json")
    shown = ok(fx, capsys, "meetings", "show", MEETING_ID, "--json")
    assert ok(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_1", "x").startswith("task_")
    # The kept file and the tables it is ingested into give the same answer.
    ok(fx, capsys, "ingest")
    assert [{"id": i, "title": t, "started_at": s.isoformat(), "turns": n} for i, t, s, n in rows(
        fx, "SELECT meeting_id, title, started_at, turns FROM meetings ORDER BY started_at, meeting_id")] \
        == json.loads(listed)["meetings"]
    cols = ["segment_id", "idx", "speaker", "start_s", "end_s", "text"]
    assert [dict(zip(cols, r)) for r in rows(fx, f"SELECT {', '.join(cols)} FROM segments ORDER BY idx")] \
        == json.loads(shown)["turns"]
    # A meeting added after an ingest is not hidden by the older store.
    later = {**MEETING, "id": "rev-2026-12-08", "datetime": "2026-12-08T15:00:00-06:00"}
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx, later, "later.json")))
    assert ok(fx, capsys, "meetings", "show", "rev-2026-12-08").startswith("Meeting rev-2026-12-08  ")
    assert len(json.loads(ok(fx, capsys, "meetings", "--json"))["meetings"]) == 2


def test_a_turn_without_a_speaker_is_kept(fx, capsys):
    segments = [dict(s) for s in MEETING["segments"]]
    segments[0]["speaker"] = None
    del segments[1]["speaker"]
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx, {**MEETING, "segments": segments})))
    kept = json.loads((fx.log / "meetings" / f"{MEETING_ID}.json").read_text())
    assert [(t["idx"], t["speaker"], t["text"]) for t in kept["turns"]] == [
        (1, "Unknown speaker", "The export button"), (2, "Unknown speaker", "is broken on Safari."),
        (3, "Ben", "I will look at it."), (4, "Speaker 2", "Thanks."), (5, "Ana", "Also the totals round wrong.")]
    ok(fx, capsys, "ingest")
    show = ok(fx, capsys, "meetings", "show", MEETING_ID).splitlines()
    assert show[1:3] == [f"{PREFIX}_1  [00:01] Unknown speaker: The export button",
                         f"{PREFIX}_2  [00:02] Unknown speaker: is broken on Safari."]


def test_speaker_roster_entry_without_number_is_ignored():
    raw = {**MEETING, "speakers": [{"name": "NoNumber"}, *MEETING["speakers"]]}
    turns = meetings.turns(raw)
    assert turns[0]["speaker"] == "Ana"


def test_missing_kept_file_refuses_readd_when_tasks_cite_it(fx, capsys):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    task_id = ok(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_1", "fix export").strip()
    (fx.log / "meetings" / f"{MEETING_ID}.json").unlink()
    changed = {**MEETING, "segments": [{"speaker": 0, "start": 1.0, "end": 2.0, "text": "Different words."}]}
    err = user_error(fx, capsys, "meetings", "add", str(write_meeting(fx, changed, "changed.json")))
    assert task_id in err and "missing" in err
    assert not (fx.log / "meetings" / f"{MEETING_ID}.json").exists()


def test_lone_surrogate_fails_cleanly_without_losing_previous_meeting(fx, capsys, tmp_path):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    kept_path = fx.log / "meetings" / f"{MEETING_ID}.json"
    before = kept_path.read_bytes()
    bad_file = tmp_path / "surrogate.json"
    # Raw JSON escape for a lone UTF-16 surrogate in the title.
    bad_file.write_text(json.dumps(MEETING).replace("Kickoff", r"\ud800"), encoding="utf-8")
    err = user_error(fx, capsys, "meetings", "add", str(bad_file))
    assert "not a Superwhisper meeting transcript" in err
    assert kept_path.read_bytes() == before


def test_duplicate_meeting_files_drop_extra_turns_from_earlier_file(fx, capsys):
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx)))
    folder = fx.log / "meetings"
    kept = json.loads((folder / f"{MEETING_ID}.json").read_text())
    shorter = {**kept, "turns": kept["turns"][:1]}
    (folder / "a_first.json").write_text(json.dumps(kept))
    (folder / "z_last.json").write_text(json.dumps(shorter))
    (folder / f"{MEETING_ID}.json").unlink()
    # add_task follows the same last-sorted rule: a turn only in the losing file cannot be cited.
    err = user_error(fx, capsys, "tasks", "add", "--from", f"{PREFIX}_2", "dangling")
    assert f"no segment {PREFIX}_2" in err
    ok(fx, capsys, "ingest")
    assert rows(fx, "SELECT turns FROM meetings") == [(1,)]
    assert rows(fx, "SELECT idx FROM segments ORDER BY idx") == [(1,)]


def test_long_legal_meeting_id_adds_cleanly(fx, capsys):
    long_id = "m" * 245
    ok(fx, capsys, "meetings", "add", str(write_meeting(fx, {**MEETING, "id": long_id}, "long.json")))
    assert (fx.log / "meetings" / f"{long_id}.json").is_file()


def test_an_empty_project_says_so(fx, capsys):
    ok(fx, capsys, "ingest")
    assert ok(fx, capsys, "meetings") == "no meetings in this project\n"
    assert ok(fx, capsys, "tasks") == "no tasks in this project\n"
    assert json.loads(ok(fx, capsys, "tasks", "--json")) == {"tasks": []}


def test_the_demo_has_one_meeting_and_its_two_tasks(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-config"))
    cli.main(["demo", "meetings", "--json"])
    assert json.loads(capsys.readouterr().out) == {"meetings": [
        {"id": "shopcall-2026-12-01", "title": "Kickoff call with the shop", "started_at": "2026-12-01T15:00:00",
         "turns": 5}]}
    cli.main(["demo", "tasks", "--json"])
    got = {t["id"]: t for t in json.loads(capsys.readouterr().out)["tasks"]}
    assert {i: (t["title"], t["sentence"]["meeting_id"], t["sentence"]["segment_id"], t["sentence"]["speaker"],
                t["sentence"]["text"], t["runs"], [(c["short"], c["via"]) for c in t["commits"]])
            for i, t in got.items()} == {
        "task_630e1da7": ("CSV output for finance", "shopcall-2026-12-01", "seg_shopcall_2", "Dana",
                          "Yes. And we need the totals as CSV too, so finance can paste them into the spreadsheet.",
                          ["02c167a8-cad7-4867-af22-88af550e7ebe"], [("e5e94a1", "both")]),
        "task_59ee4c9e": ("Round totals per currency, never guess decimals", "shopcall-2026-12-01", "seg_shopcall_4",
                          "Dana", "Dollars and euros, two decimals each. Any other currency: stop, never guess its "
                          "decimals.",
                          ["f6c2d9be-4460-495a-9df5-599100a974eb"], [("4a4f7e9", "both"), ("5e5844c", "commit")]),
    }
