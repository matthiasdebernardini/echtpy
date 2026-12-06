import subprocess
from datetime import datetime

import pytest

from cc_records import (Transcript, bash_result, edit_result, read_result, text_block, thinking_block,
                        tool_use_block, usage, write_result)
from echtpy import ingest, project, store, transcripts

ROOT = "/home/dev/app"  # where the invented transcripts say the repo was


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "clone"
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "app.py").write_text("print('hi')\n")
    (root / "src" / "total.py").write_text("TOTAL = 1\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    return root


@pytest.fixture
def cc(tmp_path):
    d = tmp_path / "projects"
    d.mkdir()
    return d


def sid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def load(repo, cc, tmp_path, name="build", root=ROOT):
    """Run the transcript loader and ingest's SQL step into a fresh staging database."""
    proj = project.resolve(repo=repo, store=tmp_path / name, transcripts=cc, recorded_root=root)
    build = store.new_build(proj.store)
    con = store.open_staging(build)
    transcripts.load(con, proj)
    con.execute(ingest.FINISH)
    return con


def rows(con, sql):
    return con.execute(sql).fetchall()


def head_sha(repo):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


def test_prompt_rule_for_each_kind(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.mode()
    t.attachment()
    t.assistant([text_block("left over from before")])      # before any prompt: preamble
    t.prompt("typed prompt")
    t.prompt("queued prompt", source="queued")
    t.prompt("accepted suggestion", source="suggestion_accepted")
    t.prompt("from the sdk", source="sdk")
    t.prompt("<task-notification>done</task-notification>", source="system")
    t.prompt("<system-reminder>typed but tagged</system-reminder>")
    t.prompt([{"type": "image", "source": {}}, text_block("with an image")])
    t.meta("skill body")
    t.compact_summary()
    t.slash("review", "now")
    t.prompt("an old prompt without the field", source=None)
    t.prompt("<local-command-stdout>ok</local-command-stdout>", source=None)
    tid = t.tool("Read", {"file_path": f"{ROOT}/app.py"}, "x", tool_use_result=read_result(f"{ROOT}/app.py"))
    t.write(cc)
    con = load(repo, cc, tmp_path)

    kinds = rows(con, "SELECT prompt_kind, prompt FROM agent_runs ORDER BY started_at")
    assert kinds == [
        ("preamble", None), ("typed", "typed prompt"), ("queued", "queued prompt"),
        ("suggestion_accepted", "accepted suggestion"), ("sdk", "from the sdk"),
        ("system_tag", "<system-reminder>typed but tagged</system-reminder>"), ("typed", "with an image"),
        ("slash", "<command-name>/review</command-name>\n<command-message>review</command-message>\n"
                  "<command-args>now</command-args>"),
        ("untagged", "an old prompt without the field"),
    ]
    assert rows(con, "SELECT n_runs, n_prompts FROM sessions") == [(9, 8)]
    # The tool call after the machine-made record still belongs to the last human prompt.
    assert rows(con, f"SELECT r.prompt_kind FROM tool_calls c JOIN agent_runs r USING (run_id) "
                     f"WHERE c.id = '{tid}'") == [("untagged",)]


def test_usage_takes_the_largest_value(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.prompt("go")
    u = usage(input_tokens=100, output_tokens=40, cache_read=1000, cache_write_5m=200, cache_write_1h=300)
    mid = t.assistant([thinking_block("hmm"), text_block("part one"), text_block("part two")], usage=u,
                      model="claude-sonnet-5")
    t.write(cc)
    con = load(repo, cc, tmp_path)

    (row,) = rows(con, "SELECT id, records, input_tokens, output_tokens, cache_read_input_tokens, "
                       "cache_creation_input_tokens, cache_creation_1h_tokens, estimated_cost_usd FROM api_calls")
    assert row[:7] == (mid, 3, 100, 40, 1000, 500, 300)
    # claude-sonnet-5: $2 in, $2.50 5m write, $4 1h write, $0.20 cache read, $10 out per million.
    assert row[7] == pytest.approx((100 * 2 + 200 * 2.5 + 300 * 4 + 1000 * 0.2 + 40 * 10) / 1e6)
    (trace,) = rows(con, "SELECT claude_response, thinking, action FROM agent_traces")
    assert trace == ("part one\npart two", "hmm", "respond")
    assert rows(con, "SELECT output_tokens, api_calls, status FROM agent_runs") == [(40, 1, "completed")]


def test_unknown_model_has_no_cost(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.prompt("go")
    t.assistant([text_block("hi")], model="some-other-model")
    t.assistant([text_block("written by Claude Code")], model="<synthetic>")
    t.write(cc)
    con = load(repo, cc, tmp_path)
    assert rows(con, "SELECT model, estimated_cost_usd, price_source FROM api_calls") == [
        ("some-other-model", None, None)]
    assert rows(con, "SELECT count(*) FROM agent_traces") == [(2,)]


def test_duplicate_uuid_is_kept_once(repo, cc, tmp_path):
    first = Transcript(sid(1), ROOT)
    first.prompt("start")
    first.assistant([text_block("one")])
    first.write(cc)
    resumed = Transcript(sid(2), ROOT, start=datetime(2026, 12, 7, 9, 0, 0))
    resumed.copy_from(first, 2)
    resumed.prompt("carry on")
    resumed.assistant([text_block("two")])
    resumed.write(cc)
    con = load(repo, cc, tmp_path)

    assert rows(con, "SELECT session_id, prompt FROM agent_runs ORDER BY started_at") == [
        (sid(1), "start"), (sid(2), "carry on")]
    assert rows(con, "SELECT count(*) FROM agent_traces") == [(2,)]


def test_subagent_and_workflow_agents_attach_to_their_run(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.prompt("first prompt")
    sub = t.spawn_agent("a1111111111111111")
    sub.assistant([text_block("sub working")])
    sub.tool("Edit", {"file_path": f"{ROOT}/app.py", "old_string": "a", "new_string": "b"}, "ok",
             tool_use_result=edit_result(f"{ROOT}/app.py"))
    loose = t.spawn_agent("a2222222222222222", with_tool_use_id=False)
    loose.assistant([text_block("attached by agentId")])
    t.prompt("second prompt")
    wf = t.run_workflow("wf_0123abcd-ef0", ["a3333333333333333", "a4444444444444444"])
    for a in wf:
        a.assistant([text_block("workflow step")])
    t.write(cc)
    con = load(repo, cc, tmp_path)

    runs = dict(rows(con, "SELECT prompt, run_id FROM agent_runs"))
    assert rows(con, "SELECT agent_id, run_id, attach_method, workflow_dir FROM agents ORDER BY agent_id") == [
        ("a1111111111111111", runs["first prompt"], "meta.toolUseId", None),
        ("a2222222222222222", runs["first prompt"], "toolUseResult.agentId", None),
        ("a3333333333333333", runs["second prompt"], "toolUseResult.transcriptDir", "wf_0123abcd-ef0"),
        ("a4444444444444444", runs["second prompt"], "toolUseResult.transcriptDir", "wf_0123abcd-ef0"),
    ]
    assert rows(con, "SELECT prompt, subagent_count FROM agent_runs ORDER BY started_at") == [
        ("first prompt", 2), ("second prompt", 2)]
    # Subagent rows keep their agent_id, and their file as the source.
    assert rows(con, "SELECT f.agent_id, f.rel_path, f.run_id, c.source_file "
                     "FROM file_touches f JOIN tool_calls c ON c.id = f.tool_call_id") == [
        ("a1111111111111111", "app.py", runs["first prompt"],
         f"-home-dev-app/{sid(1)}/subagents/agent-a1111111111111111.jsonl")]
    assert rows(con, "SELECT count(*) FROM agent_traces WHERE agent_id IS NOT NULL") == [(5,)]
    # The final response of a run comes from the main thread, not a subagent.
    assert rows(con, "SELECT final_response FROM agent_runs WHERE prompt = 'second prompt'") == [(None,)]


def test_sessions_in_two_folders_are_matched_by_cwd(repo, cc, tmp_path):
    a = Transcript(sid(1), ROOT)
    a.prompt("at the root")
    a.write(cc)
    b = Transcript(sid(2), f"{ROOT}/src")
    b.prompt("in a subdirectory")
    b.tool("Edit", {"file_path": "total.py", "old_string": "1", "new_string": "2"}, "ok")
    b.write(cc)
    # A folder named after the repo whose session ran elsewhere is not the repo's.
    c = Transcript(sid(3), "/home/dev/elsewhere")
    c.prompt("not this repo")
    c.write(cc, folder="-home-dev-app")
    con = load(repo, cc, tmp_path)

    assert rows(con, "SELECT session_id, cwd, source_file FROM sessions ORDER BY session_id") == [
        (sid(1), ROOT, f"-home-dev-app/{sid(1)}.jsonl"),
        (sid(2), f"{ROOT}/src", f"-home-dev-app-src/{sid(2)}.jsonl"),
    ]
    assert rows(con, "SELECT file_path, rel_path FROM file_touches") == [("total.py", "src/total.py")]


def test_session_that_moves_into_the_repo_is_matched(repo, cc, tmp_path):
    # Started in the home directory, then worked and committed inside the repo.
    m = Transcript(sid(1), "/home/dev")
    m.prompt("look around first")
    m.cwd = ROOT
    m.bash_commit("git commit -m 'first'", head_sha(repo)[:7], "first")
    m.write(cc, folder="-home-dev")
    # Only names the repo in its text; its working directory never enters it.
    o = Transcript(sid(2), "/home/dev")
    o.prompt(f"what is in {ROOT}/app.py?")
    o.write(cc, folder="-home-dev")
    con = load(repo, cc, tmp_path)

    assert rows(con, "SELECT session_id, cwd FROM sessions") == [(sid(1), "/home/dev")]
    assert rows(con, "SELECT session_id, cwd, in_repo, commit_hashes FROM tool_calls WHERE is_git_commit") == [
        (sid(1), ROOT, True, [head_sha(repo)[:7]])]


def test_session_that_only_passes_through_the_repo_is_ignored(repo, cc, tmp_path):
    # Started in the home directory, stepped into the repo, then did other work: no repo
    # file touched and no repo commit, so it is not this repo's session.
    p = Transcript(sid(1), "/home/dev")
    p.prompt("tidy my notes")
    p.cwd = ROOT
    p.tool("Bash", {"command": "ls"}, "app.py\nsrc", tool_use_result=bash_result("app.py\nsrc"))
    p.cwd = "/home/dev"
    p.tool("Edit", {"file_path": "/home/dev/notes.md", "old_string": "a", "new_string": "b"}, "ok")
    p.write(cc, folder="-home-dev")
    # Started in the repo and later left it: still the repo's, whole.
    r = Transcript(sid(2), ROOT)
    r.prompt("start here")
    r.cwd = "/home/dev"
    r.tool("Bash", {"command": "ls"}, "x", tool_use_result=bash_result("x"))
    r.write(cc)
    con = load(repo, cc, tmp_path)

    assert rows(con, "SELECT session_id FROM sessions") == [(sid(2),)]
    # Its one call ran after it left, which the commit rule must be able to tell.
    assert rows(con, "SELECT session_id, in_repo FROM tool_calls") == [(sid(2), False)]


def test_neighbour_with_longer_name_is_ignored(repo, cc, tmp_path):
    n = Transcript(sid(1), "/home/dev/app-tools")
    n.prompt("work on the neighbour")
    n.tool("Edit", {"file_path": "/home/dev/app-tools/lib.py", "old_string": "a", "new_string": "b"}, "ok")
    n.bash_commit("git commit -am 'tools'", "abcdef1")
    n.write(cc)
    con = load(repo, cc, tmp_path)
    assert rows(con, "SELECT count(*) FROM sessions") == [(0,)]
    assert rows(con, "SELECT count(*) FROM tool_calls") == [(0,)]


def test_deleted_sibling_worktree_is_mapped(repo, cc, tmp_path):
    # Edits first; the commit printing a hash of this repo, made there, comes later and proves it.
    w = Transcript(sid(1), "/home/dev/app-fix-totals")
    w.prompt("fix totals in a worktree")
    w.tool("Edit", {"file_path": "/home/dev/app-fix-totals/src/total.py", "old_string": "1", "new_string": "2"},
           "ok", tool_use_result=edit_result("/home/dev/app-fix-totals/src/total.py"))
    w.tool("Write", {"file_path": "/home/dev/app-fix-totals/brand_new.py", "content": "x"}, "ok",
           tool_use_result=write_result("/home/dev/app-fix-totals/brand_new.py"))
    w.bash_commit("git commit -am 'first'", head_sha(repo)[:7], "first")
    w.write(cc)
    # A sibling session that only proves itself through a commit hash of this repo.
    c = Transcript(sid(2), "/home/dev/app-wt2")
    c.prompt("commit from another worktree")
    c.bash_commit("git commit -m 'first'", head_sha(repo)[:7], "first")
    c.write(cc)
    # A removed worktree whose session only edited files: a shared file name is no evidence.
    e = Transcript(sid(3), "/home/dev/app-old")
    e.prompt("edit in a worktree that is gone")
    e.tool("Edit", {"file_path": "/home/dev/app-old/src/total.py", "old_string": "1", "new_string": "2"}, "ok")
    e.write(cc)
    con = load(repo, cc, tmp_path)

    assert rows(con, "SELECT session_id FROM sessions ORDER BY 1") == [(sid(1),), (sid(2),)]
    assert rows(con, "SELECT rel_path, kind, write_type FROM file_touches ORDER BY started_at") == [
        ("src/total.py", "edit", None), (None, "write", "create")]
    assert rows(con, "SELECT DISTINCT session_id, in_repo FROM tool_calls ORDER BY 1") == [
        (sid(1), True), (sid(2), True)]


def test_neighbour_project_sharing_a_file_name_is_ignored(repo, cc, tmp_path):
    # /home/dev/app-gateway is its own project; app.py also exists in this repo's history.
    n = Transcript(sid(1), "/home/dev/app-gateway")
    n.prompt("edit the gateway")
    n.tool("Edit", {"file_path": "/home/dev/app-gateway/app.py", "old_string": "a", "new_string": "b"}, "ok",
           tool_use_result=edit_result("/home/dev/app-gateway/app.py"))
    n.tool("Bash", {"command": "ls"}, "app.py", tool_use_result=bash_result("app.py"))
    n.write(cc)
    con = load(repo, cc, tmp_path)
    for table in transcripts.TABLES:
        assert rows(con, f"SELECT count(*) FROM {table}") == [(0,)], table


def test_repo_session_editing_a_neighbour_has_no_rel_path(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.prompt("copy a fix over")
    t.tool("Edit", {"file_path": f"{ROOT}/app.py", "old_string": "a", "new_string": "b"}, "ok")
    t.tool("Edit", {"file_path": "/home/dev/app-gateway/app.py", "old_string": "a", "new_string": "b"}, "ok")
    t.cwd = "/home/dev/app-gateway"
    t.tool("Bash", {"command": "make"}, "ok", tool_use_result=bash_result("ok"))
    t.write(cc)
    con = load(repo, cc, tmp_path)
    assert rows(con, "SELECT file_path, rel_path FROM file_touches ORDER BY started_at") == [
        (f"{ROOT}/app.py", "app.py"), ("/home/dev/app-gateway/app.py", None)]
    assert rows(con, "SELECT in_repo FROM tool_calls WHERE tool_name = 'Bash'") == [(False,)]


def test_listed_sibling_worktree_is_mapped(repo, cc, tmp_path):
    # Recorded on this machine, so git's worktree list names the sibling by the recorded path.
    wt = f"{repo}-feature"
    git(repo, "worktree", "add", "-q", "-b", "feature", wt)
    t = Transcript(sid(1), wt)
    t.prompt("work in the worktree")
    t.tool("Edit", {"file_path": f"{wt}/src/total.py", "old_string": "1", "new_string": "2"}, "ok")
    t.tool("Bash", {"command": "pytest"}, "ok", tool_use_result=bash_result("ok"))
    t.write(cc)
    con = load(repo, cc, tmp_path, root=str(repo))
    assert rows(con, "SELECT session_id FROM sessions") == [(sid(1),)]
    assert rows(con, "SELECT rel_path FROM file_touches") == [("src/total.py",)]
    assert rows(con, "SELECT in_repo FROM tool_calls WHERE tool_name = 'Bash'") == [(True,)]


def test_ingest_from_a_linked_worktree_keeps_the_main_checkout(repo, cc, tmp_path):
    # git lists the main worktree first, also when asked from a linked one.
    wt = f"{repo}-feature"
    git(repo, "worktree", "add", "-q", "-b", "feature", wt)
    t = Transcript(sid(1), str(repo))
    t.prompt("work in the main checkout")
    t.tool("Edit", {"file_path": f"{repo}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
           tool_use_result=edit_result(f"{repo}/src/total.py"))
    t.write(cc)
    con = load(wt, cc, tmp_path, root=wt)
    assert rows(con, "SELECT session_id FROM sessions") == [(sid(1),)]
    assert rows(con, "SELECT rel_path FROM file_touches") == [("src/total.py",)]
    assert rows(con, "SELECT in_repo FROM tool_calls") == [(True,)]


def test_live_worktrees_do_not_count_for_history_recorded_elsewhere(repo, cc, tmp_path):
    wt = f"{repo}-feature"
    git(repo, "worktree", "add", "-q", "-b", "feature", wt)
    live = Transcript(sid(1), wt)
    live.prompt("work in a worktree on this machine")
    live.tool("Edit", {"file_path": f"{wt}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
              tool_use_result=edit_result(f"{wt}/src/total.py"))
    live.write(cc)
    recorded = Transcript(sid(2), ROOT)
    recorded.prompt("work in the recorded repo")
    recorded.write(cc)
    con = load(repo, cc, tmp_path)
    assert rows(con, "SELECT session_id FROM sessions") == [(sid(2),)]


def test_a_worktree_inside_the_repo_maps_from_its_own_root(repo, cc, tmp_path):
    # Not under .worktrees/ or .claude/worktrees/, so only git's list knows it is a checkout.
    wt = f"{repo}/checkouts/fix"
    git(repo, "worktree", "add", "-q", "-b", "fix", wt)
    t = Transcript(sid(1), wt)
    t.prompt("fix totals in the nested worktree")
    t.tool("Edit", {"file_path": f"{wt}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
           tool_use_result=edit_result(f"{wt}/src/total.py"))
    t.write(cc)
    m = Transcript(sid(2), str(repo))
    m.prompt("fix totals in the main checkout")
    m.tool("Edit", {"file_path": f"{repo}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
           tool_use_result=edit_result(f"{repo}/src/total.py"))
    m.write(cc)
    want = [(sid(1), "src/total.py"), (sid(2), "src/total.py")]
    con = load(repo, cc, tmp_path, root=str(repo))
    assert rows(con, "SELECT session_id, rel_path FROM file_touches ORDER BY 1") == want
    # From the nested worktree, the main checkout around it is the shorter match.
    con = load(wt, cc, tmp_path, name="from-wt", root=wt)
    assert rows(con, "SELECT session_id, rel_path FROM file_touches ORDER BY 1") == want


def test_ingest_from_a_claude_code_worktree_keeps_its_sessions_and_the_main_checkout(repo, cc, tmp_path):
    # normalise() strips the .claude/worktrees/<name> segment from every cwd, so this worktree's
    # own session reads as the main checkout, which git lists from here.
    wt = f"{repo}/.claude/worktrees/fix"
    git(repo, "worktree", "add", "-q", "-b", "fix", wt)
    for n, where in ((1, str(repo)), (2, wt)):
        t = Transcript(sid(n), where)
        t.prompt("fix totals")
        t.tool("Edit", {"file_path": f"{where}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
               tool_use_result=edit_result(f"{where}/src/total.py"))
        t.write(cc)
    con = load(wt, cc, tmp_path, root=wt)
    assert rows(con, "SELECT session_id, rel_path FROM file_touches ORDER BY 1") == [
        (sid(1), "src/total.py"), (sid(2), "src/total.py")]


def test_a_listed_worktree_path_that_now_holds_another_project_is_not_a_checkout(repo, cc, tmp_path):
    # Removed by hand, never pruned, so git still lists the path; another project lives there now.
    wt = str(tmp_path / "scratch")
    git(repo, "worktree", "add", "-q", "-b", "scratch", wt)
    subprocess.run(["rm", "-rf", wt], check=True)
    (tmp_path / "scratch").mkdir()
    git(wt, "init", "-q")
    t = Transcript(sid(1), wt)
    t.prompt("a prompt of the other project")
    t.tool("Edit", {"file_path": f"{wt}/notes.py", "old_string": "a", "new_string": "b"}, "ok",
           tool_use_result=edit_result(f"{wt}/notes.py"))
    t.write(cc)
    # A worktree whose folder is gone, which git marks prunable, is no checkout either.
    gone = str(tmp_path / "gone")
    git(repo, "worktree", "add", "-q", "-b", "gone", gone)
    subprocess.run(["rm", "-rf", gone], check=True)
    con = load(repo, cc, tmp_path, root=str(repo))
    assert rows(con, "SELECT session_id FROM sessions") == []
    assert rows(con, "SELECT rel_path FROM file_touches") == []
    assert transcripts.RepoIndex(repo).worktrees() == set()


def test_an_edit_by_path_into_a_worktree_named_otherwise_keeps_the_session(repo, cc, tmp_path):
    wt, beside = str(tmp_path / "elsewhere"), f"{repo}-feature"
    git(repo, "worktree", "add", "-q", "-b", "elsewhere", wt)
    git(repo, "worktree", "add", "-q", "-b", "feature", beside)
    for n, target in ((1, wt), (2, str(repo)), (3, beside)):
        t = Transcript(sid(n), str(tmp_path / "unrelated"))
        t.prompt("bump the total by its absolute path")
        t.tool("Edit", {"file_path": f"{target}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
               tool_use_result=edit_result(f"{target}/src/total.py"))
        t.write(cc)
    con = load(repo, cc, tmp_path, root=str(repo))
    assert rows(con, "SELECT session_id, rel_path FROM file_touches ORDER BY 1") == [
        (sid(1), "src/total.py"), (sid(2), "src/total.py"), (sid(3), "src/total.py")]
    assert rows(con, "SELECT DISTINCT in_repo FROM tool_calls") == [(False,)]


def test_malformed_records_are_skipped_and_counted(repo, cc, tmp_path, capsys):
    t = Transcript(sid(1), ROOT)
    good = t.prompt("a good prompt")
    t.prompt("a prompt at a bad time")
    t.records[-1]["timestamp"] = "soon"
    t.prompt("a prompt without a uuid")
    del t.records[-1]["uuid"]
    tid = t.tool("Read", {"file_path": f"{ROOT}/app.py"}, "x", tool_use_result=read_result(f"{ROOT}/app.py"))
    t.assistant([tool_use_block("unused", "Read", {"file_path": f"{ROOT}/src/total.py"})])
    del t.records[-1]["message"]["content"][0]["id"]
    sub = t.spawn_agent("a6666666666666666")
    sub.assistant([text_block("sub working")])
    path = t.write(cc)
    with open(path, "a") as fh:
        fh.write('{"type": "user", "trunc\n')
    (path.with_suffix("") / "subagents" / "agent-a6666666666666666.meta.json").write_text('{"agentType": "gen')
    capsys.readouterr()
    con = load(repo, cc, tmp_path)

    assert rows(con, "SELECT run_id, prompt FROM agent_runs") == [(good, "a good prompt")]
    assert rows(con, "SELECT id FROM tool_calls WHERE tool_name = 'Read'") == [(tid,)]
    assert rows(con, "SELECT rel_path FROM file_touches") == [("app.py",)]
    # Without its meta file the subagent still attaches, through the Agent result's agentId.
    assert rows(con, "SELECT agent_id, run_id, attach_method FROM agents") == [
        ("a6666666666666666", good, "toolUseResult.agentId")]
    assert rows(con, "SELECT count(*) FROM agent_traces WHERE agent_id IS NOT NULL") == [(1,)]
    err = capsys.readouterr().err
    assert err == "echtpy: skipped 5 malformed line(s) in 2 transcript file(s)\n"


def test_malformed_blocks_are_skipped(repo, cc, tmp_path, capsys):
    t = Transcript(sid(1), ROOT)
    good = t.prompt("a good prompt")
    t.assistant([text_block("fine")])
    tid = t.tool("Read", {"file_path": f"{ROOT}/app.py"}, "x", tool_use_result=read_result(f"{ROOT}/app.py"))
    t.assistant([tool_use_block("toolu_bad_result", "Read", {"file_path": f"{ROOT}/src/total.py"})])
    # Each of these would crash the join of texts or the tool name lookup: the record is skipped instead.
    t.assistant([{"type": "text", "text": 123}])
    t.assistant([{"type": "text", "text": None}])
    t.assistant([{"type": "thinking", "thinking": 5, "signature": "s"}])
    t.prompt([{"type": "text", "text": 7}])
    t.tool_result("toolu_bad_result", [{"type": "text", "text": None}],
                  tool_use_result=read_result(f"{ROOT}/src/total.py"))
    t.assistant([{"type": "tool_use", "id": "toolu_x", "name": ["Agent"], "input": {}}])
    t.write(cc)
    capsys.readouterr()
    con = load(repo, cc, tmp_path)

    assert rows(con, "SELECT run_id, prompt FROM agent_runs") == [(good, "a good prompt")]
    assert rows(con, "SELECT id, has_result FROM tool_calls ORDER BY started_at") == [
        (tid, True), ("toolu_bad_result", False)]
    # Only the three good assistant messages: "fine", the Read call, and the Read call left without a result.
    assert rows(con, "SELECT count(*) FROM agent_traces") == [(3,)]
    assert rows(con, "SELECT count(*) FROM agent_traces WHERE claude_response = 'fine'") == [(1,)]
    assert rows(con, "SELECT count(*) FROM agent_traces WHERE claude_response LIKE '%123%'") == [(0,)]
    assert capsys.readouterr().err == "echtpy: skipped 6 malformed line(s) in 1 transcript file(s)\n"


def test_rel_path_mapping(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.prompt("touch files")
    paths = [f"{ROOT}/.claude/worktrees/quick-fix/app.py",   # in-repo worktree: same repo file
             f"{ROOT}/src/../app.py",                        # normalised
             "/etc/hosts",                                    # outside the repo
             "/home/dev/other/app.py",                        # another project
             "src/total.py"]                                  # relative to the record's cwd
    for p in paths:
        t.tool("Read", {"file_path": p}, "x", tool_use_result=read_result(p))
    t.write(cc)
    con = load(repo, cc, tmp_path)
    assert rows(con, "SELECT file_path, rel_path FROM file_touches ORDER BY started_at") == [
        (paths[0], "app.py"), (paths[1], "app.py"), (paths[2], None), (paths[3], None),
        (paths[4], "src/total.py")]


def test_git_commit_calls_and_hashes(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.prompt("commit it")
    first = t.bash_commit("git add . && git commit -m 'start'", "1a2b3c4", "start", root_commit=True)
    second = t.bash_commit("git commit -m 'next'", "5d6e7f8", "next", branch="feature/x")
    plain = t.tool("Bash", {"command": "git log --oneline"}, "[main 1a2b3c4] start",
                   tool_use_result=bash_result("[main 1a2b3c4] start"))
    # The hash only in stdout, the result text replaced by a note.
    only_stdout = t.tool("Bash", {"command": "git commit -m 'quiet'"}, "Output saved.",
                         tool_use_result=bash_result("[main 9a8b7c6d] quiet\n"))
    failed = t.tool("Bash", {"command": "git commit -m 'nothing'"}, "nothing to commit", is_error=True,
                    tool_use_result=bash_result("nothing to commit"))
    t.write(cc)
    con = load(repo, cc, tmp_path)

    got = {r[0]: r[1:] for r in rows(con, "SELECT id, is_git_commit, commit_hashes, success, error_type "
                                          "FROM tool_calls")}
    assert got == {first: (True, ["1a2b3c4"], True, None), second: (True, ["5d6e7f8"], True, None),
                   plain: (False, None, True, None), only_stdout: (True, ["9a8b7c6d"], True, None),
                   failed: (True, [], False, "tool_error")}
    (row,) = rows(con, f"SELECT cwd, ended_at - started_at, duration_ms, result_chars, has_result "
                       f"FROM tool_calls WHERE id = '{first}'")
    assert row[0] == ROOT and row[2] == 1000 and row[4] is True


def test_prompt_index_and_parent_run(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.assistant([text_block("resumed")])
    p1 = t.prompt("one")
    t.prompt("<task-notification>x</task-notification>", source="system")
    p2 = t.prompt("two")
    p3 = t.slash("clear")
    t.bridge("bridge_abc")
    t.bridge("bridge_abc")
    t.write(cc)
    con = load(repo, cc, tmp_path)

    pre = f"{sid(1)}:preamble"
    assert rows(con, "SELECT run_id, prompt_index, parent_run_id, source, source_line FROM agent_runs "
                     "ORDER BY started_at") == [
        (pre, None, None, "claude_code", 1), (p1, 1, pre, "claude_code", 2), (p2, 2, p1, "claude_code", 4),
        (p3, 3, p2, "claude_code", 5)]
    assert rows(con, "SELECT session_id, bridge_id FROM session_bridges") == [(sid(1), "bridge_abc")]
    (s,) = rows(con, "SELECT started_at, ended_at, git_branch, cc_version, entrypoint FROM sessions")
    assert s == (datetime(2026, 12, 6, 14, 0, 1), datetime(2026, 12, 6, 14, 0, 5), "main", "2.1.40", "cli")


def test_source_line_points_at_the_record(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.mode()
    t.prompt("go")
    tid = t.next_id("toolu_")
    mid = t.assistant([text_block("first"), tool_use_block(tid, "Read", {"file_path": f"{ROOT}/app.py"})])
    path = t.write(cc)
    con = load(repo, cc, tmp_path)
    lines = path.read_text().splitlines()
    (src, line) = rows(con, f"SELECT source_file, source_line FROM agent_traces WHERE id = '{mid}'")[0]
    assert (src, line) == (f"-home-dev-app/{sid(1)}.jsonl", 3) and mid in lines[line - 1]
    (line,) = rows(con, f"SELECT source_line FROM tool_calls WHERE id = '{tid}'")[0]
    assert tid in lines[line - 1]


def test_loading_twice_gives_identical_rows(repo, cc, tmp_path):
    t = Transcript(sid(1), ROOT)
    t.prompt("go")
    sub = t.spawn_agent("a5555555555555555")
    sub.tool("Read", {"file_path": f"{ROOT}/app.py"}, "x", tool_use_result=read_result(f"{ROOT}/app.py"))
    t.bash_commit("git commit -m x", "1234567")
    t.write(cc)
    w = Transcript(sid(2), "/home/dev/app-wt")
    w.prompt("in a worktree")
    w.tool("Edit", {"file_path": "/home/dev/app-wt/app.py", "old_string": "a", "new_string": "b"}, "ok")
    w.bash_commit("git commit -am 'first'", head_sha(repo)[:7], "first")  # proves the sibling a checkout
    w.write(cc)
    first = load(repo, cc, tmp_path, "one")
    second = load(repo, cc, tmp_path, "two")
    for table in ["sessions", "session_bridges", "agent_runs", "agents", "agent_traces", "api_calls",
                  "tool_calls", "file_touches"]:
        a = rows(first, f"SELECT * FROM {table} ORDER BY ALL")
        assert a == rows(second, f"SELECT * FROM {table} ORDER BY ALL")
        if table not in ("session_bridges",):
            assert a, table
    # Loading into the same database again replaces rows rather than adding them.
    before = {t: rows(first, f"SELECT count(*) FROM {t}") for t in ("agent_runs", "tool_calls", "api_calls")}
    proj = project.resolve(repo=repo, store=tmp_path / "one", transcripts=cc, recorded_root=ROOT)
    transcripts.load(first, proj)
    assert before == {t: rows(first, f"SELECT count(*) FROM {t}") for t in before}


def test_contains_finds_a_needle_across_chunks(tmp_path):
    needle = b"/home/dev/app"
    for at in (0, (1 << 20) - 5, (1 << 20) - len(needle), 1 << 20, 3 << 20):
        f = tmp_path / f"{at}.jsonl"
        f.write_bytes(b"x" * at + needle + b"y" * 10)
        assert transcripts._contains(f, (needle,))
    f.write_bytes(b"x" * (2 << 20))
    assert not transcripts._contains(f, (needle,))


def test_commit_line_takes_a_sha256_id():
    assert transcripts.COMMIT_LINE.findall("[main " + "a" * 64 + "] subject") == ["a" * 64]


def test_external_worktrees_segment_does_not_collapse_into_repo(repo, cc, tmp_path):
    # A path under a different project's .worktrees/ ending with the repo's name must not collapse into repo.
    other = f"{repo.parent}/.worktrees/other/{repo.name}"
    t = Transcript(sid(1), other)
    t.prompt("work in another project")
    t.tool("Edit", {"file_path": f"{other}/secret.py", "old_string": "a", "new_string": "b"}, "ok",
           tool_use_result=edit_result(f"{other}/secret.py"))
    t.write(cc)
    con = load(repo, cc, tmp_path, root=str(repo))
    assert rows(con, "SELECT session_id FROM sessions") == []


def test_external_listed_worktree_under_dot_worktrees_keeps_its_identity(repo, cc, tmp_path):
    wt = str(tmp_path / "elsewhere" / ".worktrees" / "feat")
    git(repo, "worktree", "add", "-q", "-b", "feat-ext", wt)
    t = Transcript(sid(1), wt)
    t.prompt("work in external .worktrees checkout")
    t.tool("Edit", {"file_path": f"{wt}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
           tool_use_result=edit_result(f"{wt}/src/total.py"))
    t.write(cc)
    con = load(repo, cc, tmp_path, root=str(repo))
    assert rows(con, "SELECT session_id FROM sessions") == [(sid(1),)]
    assert rows(con, "SELECT rel_path FROM file_touches") == [("src/total.py",)]


def test_repo_subdirectory_resolves_to_toplevel_and_keeps_worktrees(repo, cc, tmp_path):
    wt = f"{repo}-subdir-wt"
    git(repo, "worktree", "add", "-q", "-b", "subdir-wt", wt)
    t = Transcript(sid(1), wt)
    t.prompt("work in linked worktree")
    t.tool("Edit", {"file_path": f"{wt}/src/total.py", "old_string": "1", "new_string": "2"}, "ok",
           tool_use_result=edit_result(f"{wt}/src/total.py"))
    t.write(cc)
    proj = project.resolve(repo=repo / "src", store=tmp_path / "sub-store", transcripts=cc)
    assert proj.repo == repo.resolve()
    con = load(repo / "src", cc, tmp_path, name="sub", root=None)
    assert rows(con, "SELECT session_id FROM sessions") == [(sid(1),)]


def test_numeric_timestamp_in_first_record_does_not_crash_candidate_sort(repo, cc, tmp_path):
    t1 = Transcript(sid(1), ROOT)
    t1.prompt("good timestamp")
    t1.write(cc)
    t2 = Transcript(sid(2), ROOT)
    t2.prompt("numeric timestamp")
    t2.records[0]["timestamp"] = 1234567890
    t2.write(cc)
    con = load(repo, cc, tmp_path)
    assert rows(con, "SELECT session_id FROM sessions") == [(sid(1),)]
