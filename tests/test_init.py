import os
import subprocess
from pathlib import Path

import pytest

from echtpy import cli, init
from echtpy.project import Project

BLOCK = init.block()
HOOK = (Path(init.__file__).parent / "echtpy_hook.py").read_bytes()


@pytest.fixture
def proj(tmp_path, monkeypatch):
    repo = tmp_path / "app"
    repo.mkdir()
    # init reads the files git sees, so the app is a git repo. The user's own config must not count,
    # in git init here or in the git that init runs: a global excludes file could hide a test's files.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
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


def test_block_is_short_and_names_the_commands():
    lines = BLOCK.splitlines()
    assert lines[0] == "<!-- echtpy:start -->" and lines[-1] == "<!-- echtpy:end -->"
    assert 8 <= len(lines) <= 17
    for must in ("echtpy ingest", "echtpy why", "--json", "--history", "task_",
                 "echtpy meetings", "echtpy tasks", ".echtpy/tables/",
                 "duckdb -init .echtpy/views.sql",
                 "relate query --database .echtpy/links.rl --read-only", "by hand",
                 "import echtpy_hook", ".echtpy-log/errors.jsonl",
                 "echtpy_hook.record(*sys.exc_info())", "echtpy why error",
                 ".echtpy-log/logs.jsonl", "echtpy why log", "log_<id>", "Edit and Write tools"):
        assert must in BLOCK
    # When to ask, not only what is there: an agent that is not told this may never ask.
    assert ("- Before you change or remove an error, a check or a limit that is already in the code, ask why it "
            "is there: `echtpy why <file:line>`, or `echtpy why error` for an error the app logged. If the answer "
            "goes back to a task or to something a client said, tell the user that before you change it.\n") in BLOCK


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


RUST_BLOCK = init.block(python=False)


def rust(p: Project) -> None:
    hook(p).unlink()
    (p.repo / "Cargo.toml").write_text('[package]\nname = "app"\n')
    (p.repo / "src").mkdir()
    (p.repo / "src" / "main.rs").write_text("fn main() {}\n")


def test_block_without_python_has_one_hook_bullet_instead_of_three():
    assert "import echtpy_hook" in BLOCK and "import echtpy_hook" not in RUST_BLOCK
    assert "`echtpy_hook.py` must stay at the project root" not in RUST_BLOCK
    assert ".echtpy-log/logs.jsonl" not in RUST_BLOCK
    assert "The hook for errors and log records is for Python apps." in RUST_BLOCK
    assert len(RUST_BLOCK.splitlines()) == len(BLOCK.splitlines()) - 2
    assert RUST_BLOCK.isascii() and BLOCK.isascii()


@pytest.mark.parametrize("files", [[], ["tools/run.py"], ["pyproject.toml"]])
def test_python_or_empty_repo_gets_the_hook(proj, files):
    hook(proj).unlink()
    for f in files:
        (proj.repo / f).parent.mkdir(parents=True, exist_ok=True)
        (proj.repo / f).write_text("")
    assert init.run(proj) == ["created CLAUDE.md with the echtpy block",
                              "created .gitignore with .echtpy/, .echtpy-log/",
                              "created echtpy_hook.py"]
    assert claude_md(proj).read_bytes() == (BLOCK + "\n").encode()
    assert hook(proj).read_bytes() == HOOK


def test_repo_without_python_gets_no_hook_and_says_so_every_run(proj):
    rust(proj)
    assert init.run(proj) == ["created CLAUDE.md with the echtpy block",
                              "created .gitignore with .echtpy/, .echtpy-log/",
                              init.LEFT_OUT]
    assert init.LEFT_OUT == ("left out echtpy_hook.py: no Python file in this repo "
                             "(run echtpy init again once there is one)")
    assert not hook(proj).exists()
    assert claude_md(proj).read_bytes() == (RUST_BLOCK + "\n").encode()
    assert gitignore(proj).read_bytes() == b".echtpy/\n.echtpy-log/\n"
    assert init.run(proj) == [init.LEFT_OUT]
    assert not hook(proj).exists()


def test_store_and_log_do_not_count_as_the_projects_files(proj):
    """echtpy ingest or meetings add before the first init: git does not ignore their folders yet."""
    hook(proj).unlink()
    for f in (".echtpy/views.sql", ".echtpy-log/errors.jsonl", ".echtpy-log/meetings/m.json"):
        (proj.repo / f).parent.mkdir(parents=True, exist_ok=True)
        (proj.repo / f).write_text("")
    assert "created echtpy_hook.py" in init.run(proj)
    assert claude_md(proj).read_bytes() == (BLOCK + "\n").encode()


def test_a_directory_git_cannot_list_is_one_clear_error(tmp_path, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(SystemExit) as e:
        cli.main(["--repo", str(plain), "init"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1 and err.startswith(f"echtpy: git cannot list the files of {plain}: ")
    assert list(plain.iterdir()) == []


def test_ignored_python_file_does_not_count(proj):
    rust(proj)
    gitignore(proj).write_bytes(b"scratch.py\n")
    (proj.repo / "scratch.py").write_text("")
    assert init.LEFT_OUT in init.run(proj)
    assert not hook(proj).exists()


def test_python_file_added_later_brings_the_hook_and_the_python_block(proj):
    rust(proj)
    claude_md(proj).write_bytes(b"# My app\n")
    init.run(proj)
    assert claude_md(proj).read_bytes() == b"# My app\n\n" + (RUST_BLOCK + "\n").encode()
    (proj.repo / "app.py").write_text("print('hi')\n")
    assert init.run(proj) == ["updated the echtpy block in CLAUDE.md", "created echtpy_hook.py"]
    assert claude_md(proj).read_bytes() == b"# My app\n\n" + (BLOCK + "\n").encode()
    assert hook(proj).read_bytes() == HOOK
    assert init.run(proj) == []


def ignored(p: Project, rel: str) -> int:
    return subprocess.run(["git", "-C", str(p.repo), "check-ignore", "-q", "--no-index", "--", rel]).returncode


def test_gitignore_follows_custom_store_and_log(proj):
    proj = Project(**{**vars(proj), "store": proj.repo / "mem", "log": proj.repo / "sub" / "memlog"})
    claude_md(proj).write_bytes((BLOCK + "\n").encode())
    assert init.run(proj) == ["created .gitignore with .echtpy/, .echtpy-log/, /mem/, /sub/memlog/"]
    assert ignored(proj, "mem/") == 0 and ignored(proj, "sub/memlog/") == 0
    # Anchored: the store's name elsewhere in the repo is app code.
    assert ignored(proj, "src/mem/") == 1
    assert init.run(proj) == []


def test_gitignore_negation_is_overridden(proj):
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n!.echtpy/\n")
    claude_md(proj).write_bytes((BLOCK + "\n").encode())
    assert init.run(proj) == ["added .echtpy/ to .gitignore"]
    assert ignored(proj, ".echtpy/x") == 0


def test_nested_negation_is_refused(proj):
    proj = Project(**{**vars(proj), "store": proj.repo / "sub" / "mem"})
    (proj.repo / "sub").mkdir()
    (proj.repo / "sub" / ".gitignore").write_text("!mem/\n")
    with pytest.raises(SystemExit, match="still not ignored"):
        init.run(proj)
    # Refused, so the line it tried is taken back: a second refused run would add it again.
    assert not gitignore(proj).exists()
    gitignore(proj).write_bytes(b"node_modules/\n")
    with pytest.raises(SystemExit, match="still not ignored"):
        init.run(proj)
    assert gitignore(proj).read_bytes() == b"node_modules/\n"


def test_tracked_store_is_reported(proj):
    (proj.repo / ".echtpy").mkdir()
    (proj.repo / ".echtpy" / "x").write_text("")
    subprocess.run(["git", "-C", str(proj.repo), "add", "-f", ".echtpy/x"], check=True)
    assert "1 files in .echtpy/ are tracked by git: run git rm -r --cached .echtpy/" in init.run(proj)
