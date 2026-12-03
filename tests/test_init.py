from pathlib import Path

import pytest

from echtpy import cli, init
from echtpy.project import Project

BLOCK = init.block()
HOOK = (Path(init.__file__).parent / "echtpy_hook.py").read_bytes()


@pytest.fixture
def proj(tmp_path):
    repo = tmp_path / "app"
    repo.mkdir()
    # The hook is already in place, so the CLAUDE.md and .gitignore cases see only their own changes.
    (repo / "echtpy_hook.py").write_bytes(HOOK)
    return Project(repo=repo, store=repo / ".echtpy", log=repo / ".echtpy-log",
                   transcripts=tmp_path / "claude" / "projects", recorded_root=repo)


def claude_md(p: Project) -> Path:
    return p.repo / "CLAUDE.md"


def gitignore(p: Project) -> Path:
    return p.repo / ".gitignore"


def hook(p: Project) -> Path:
    return p.repo / "echtpy_hook.py"


def test_block_is_about_ten_lines_and_names_the_commands():
    lines = BLOCK.splitlines()
    assert lines[0] == "<!-- echtpy:start -->" and lines[-1] == "<!-- echtpy:end -->"
    assert 8 <= len(lines) <= 14
    for must in ("echtpy ingest", "echtpy why", "--json", ".echtpy/tables/",
                 "duckdb -init .echtpy/views.sql",
                 "relate query --database .echtpy/links.rl --read-only", "by hand",
                 "import echtpy_hook", ".echtpy-log/errors.jsonl",
                 "echtpy_hook.record(*sys.exc_info())", "echtpy why error",
                 "Edit and Write tools"):
        assert must in BLOCK


def test_fresh_repo(proj):
    hook(proj).unlink()
    assert init.run(proj) == ["created CLAUDE.md with the echtpy block",
                              "created .gitignore with .echtpy/, .echtpy-log/",
                              "created echtpy_hook.py"]
    assert claude_md(proj).read_bytes() == (BLOCK + "\n").encode()
    assert gitignore(proj).read_bytes() == b".echtpy/\n.echtpy-log/\n"
    assert hook(proj).read_bytes() == HOOK
    assert init.run(proj) == []


def test_hook_that_differs_is_replaced_and_not_ignored(proj):
    hook(proj).write_bytes(b"# an older hook\n")
    claude_md(proj).write_bytes((BLOCK + "\n").encode())
    assert init.run(proj) == ["created .gitignore with .echtpy/, .echtpy-log/",
                              "replaced echtpy_hook.py with the shipped version"]
    assert hook(proj).read_bytes() == HOOK
    # It is app source: committed with the app, so git must see it.
    assert b"echtpy_hook" not in gitignore(proj).read_bytes()
    assert init.run(proj) == []


def test_hook_is_the_shipped_package_resource():
    # importlib.resources, not a path beside init.py, so it is found inside a wheel too.
    assert init.hook() == HOOK


@pytest.mark.parametrize("old", [b"# My app\n\nUse tabs.\n", b"# My app\r\nno final newline"])
def test_existing_claude_md_is_kept_byte_for_byte(proj, old):
    claude_md(proj).write_bytes(old)
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n")
    assert init.run(proj) == ["added the echtpy block to CLAUDE.md"]
    new = claude_md(proj).read_bytes()
    assert new.startswith(old)
    # One blank line between the old text and the block.
    sep = b"\n" if old.endswith(b"\n") else b"\n\n"
    assert new == old + sep + (BLOCK + "\n").encode()
    assert init.run(proj) == []
    assert claude_md(proj).read_bytes() == new


def test_empty_claude_md(proj):
    claude_md(proj).write_bytes(b"")
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n")
    assert init.run(proj) == ["added the echtpy block to CLAUDE.md"]
    assert claude_md(proj).read_bytes() == (BLOCK + "\n").encode()


def test_old_block_is_replaced_in_place(proj):
    before = b"# My app\r\n\r\nRules first.\n\n"
    after = b"\n\n## Later notes\nkeep me"
    old_block = b"<!-- echtpy:start -->\nold text\nmore old text\n<!-- echtpy:end -->"
    claude_md(proj).write_bytes(before + old_block + after)
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n")
    assert init.run(proj) == ["updated the echtpy block in CLAUDE.md"]
    assert claude_md(proj).read_bytes() == before + BLOCK.encode() + after
    assert init.run(proj) == []


def test_start_marker_without_end_is_a_clear_error(proj):
    claude_md(proj).write_bytes(b"<!-- echtpy:start -->\nhalf a block\n")
    with pytest.raises(SystemExit, match="^echtpy: .*no <!-- echtpy:end -->"):
        init.run(proj)


def test_gitignore_with_both_lines_is_left_alone(proj):
    gitignore(proj).write_bytes(b"node_modules/\n.echtpy-log/\n.echtpy/\n")
    assert init.run(proj) == ["created CLAUDE.md with the echtpy block"]
    assert gitignore(proj).read_bytes() == b"node_modules/\n.echtpy-log/\n.echtpy/\n"


def test_gitignore_with_one_line_gets_the_other(proj):
    gitignore(proj).write_bytes(b"node_modules/\n.echtpy/\n")
    assert init.run(proj) == ["created CLAUDE.md with the echtpy block",
                              "added .echtpy-log/ to .gitignore"]
    assert gitignore(proj).read_bytes() == b"node_modules/\n.echtpy/\n.echtpy-log/\n"
    assert init.run(proj) == []


def test_gitignore_without_final_newline(proj):
    gitignore(proj).write_bytes(b"node_modules/")
    claude_md(proj).write_bytes((BLOCK + "\n").encode())
    assert init.run(proj) == ["added .echtpy/, .echtpy-log/ to .gitignore"]
    assert gitignore(proj).read_bytes() == b"node_modules/\n.echtpy/\n.echtpy-log/\n"
    assert init.run(proj) == []


def test_gitignore_line_with_leading_spaces_does_not_count(proj):
    # git keeps leading spaces in a pattern, so "  .echtpy/" does not ignore the folder.
    gitignore(proj).write_bytes(b"  .echtpy/  \n.echtpy-log/   \n")
    claude_md(proj).write_bytes((BLOCK + "\n").encode())
    assert init.run(proj) == ["added .echtpy/ to .gitignore"]
    assert init.run(proj) == []


@pytest.mark.parametrize("line", [b"/.echtpy/", b".echtpy", b"/.echtpy"])
def test_gitignore_other_forms_that_ignore_the_store(proj, line):
    gitignore(proj).write_bytes(line + b"\n.echtpy-log/\n")
    claude_md(proj).write_bytes((BLOCK + "\n").encode())
    assert init.run(proj) == []


def test_files_that_are_not_utf8_are_kept_byte_for_byte(proj):
    latin1 = b"# R\xff\xfe latin1 caf\xe9\r\n"
    claude_md(proj).write_bytes(latin1)
    gitignore(proj).write_bytes(b"caf\xe9/\n")
    assert init.run(proj) == ["added the echtpy block to CLAUDE.md",
                              "added .echtpy/, .echtpy-log/ to .gitignore"]
    assert claude_md(proj).read_bytes() == latin1 + b"\n" + (BLOCK + "\n").encode()
    assert gitignore(proj).read_bytes() == b"caf\xe9/\n.echtpy/\n.echtpy-log/\n"
    assert init.run(proj) == []
    claude_md(proj).write_bytes(latin1 + b"<!-- echtpy:start -->\nold\n<!-- echtpy:end -->\n\xe9")
    assert init.run(proj) == ["updated the echtpy block in CLAUDE.md"]
    assert claude_md(proj).read_bytes() == latin1 + BLOCK.encode() + b"\n\xe9"


def test_start_marker_without_end_exits_2_through_the_command_line(proj, capsys):
    claude_md(proj).write_bytes(b"<!-- echtpy:start -->\nhalf a block\n")
    with pytest.raises(SystemExit) as e:
        cli.main(["--repo", str(proj.repo), "--transcripts", str(proj.transcripts), "init"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: ")
