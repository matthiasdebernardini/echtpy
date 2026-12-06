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
    # The hook is already in place, so the AGENTS.md, CLAUDE.md and .gitignore cases see only their own changes.
    (repo / "echtpy_hook.py").write_bytes(HOOK)
    return Project(repo=repo, store=repo / ".echtpy", log=repo / ".echtpy-log",
                   transcripts=tmp_path / "claude" / "projects", recorded_root=repo)


def agents_md(p: Project) -> Path:
    return p.repo / "AGENTS.md"


def claude_md(p: Project) -> Path:
    return p.repo / "CLAUDE.md"


def with_block(p: Project) -> None:
    """AGENTS.md and CLAUDE.md as init leaves them, so a case sees only its own changes."""
    agents_md(p).write_bytes((BLOCK + "\n").encode())
    claude_md(p).write_bytes(b"@AGENTS.md\n")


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
    assert init.run(proj) == ["created AGENTS.md with the echtpy block", "created CLAUDE.md importing AGENTS.md",
                              "created .gitignore with .echtpy/, .echtpy-log/",
                              "created echtpy_hook.py"]
    assert agents_md(proj).read_bytes() == (BLOCK + "\n").encode()
    assert claude_md(proj).read_bytes() == b"@AGENTS.md\n"
    assert gitignore(proj).read_bytes() == b".echtpy/\n.echtpy-log/\n"
    assert hook(proj).read_bytes() == HOOK
    assert init.run(proj) == []


def test_hook_that_differs_is_replaced_and_not_ignored(proj):
    hook(proj).write_bytes(b"# an older hook\n")
    with_block(proj)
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
def test_existing_agents_md_is_kept_byte_for_byte_after_the_block(proj, old):
    agents_md(proj).write_bytes(old)
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n")
    assert init.run(proj) == ["added the echtpy block to AGENTS.md", "created CLAUDE.md importing AGENTS.md"]
    new = agents_md(proj).read_bytes()
    assert new.endswith(old)
    # The block first, then one blank line, then the old text as it was.
    assert new == (BLOCK + "\n\n").encode() + old
    assert init.run(proj) == []
    assert agents_md(proj).read_bytes() == new


def test_empty_agents_md(proj):
    agents_md(proj).write_bytes(b"")
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n")
    assert init.run(proj) == ["added the echtpy block to AGENTS.md", "created CLAUDE.md importing AGENTS.md"]
    assert agents_md(proj).read_bytes() == (BLOCK + "\n").encode()


def test_old_block_is_replaced_in_place(proj):
    before = b"# My app\r\n\r\nRules first.\n\n"
    after = b"\n\n## Later notes\nkeep me"
    old_block = b"<!-- echtpy:start -->\nold text\nmore old text\n<!-- echtpy:end -->"
    agents_md(proj).write_bytes(before + old_block + after)
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n")
    assert init.run(proj) == ["updated the echtpy block in AGENTS.md", "created CLAUDE.md importing AGENTS.md"]
    assert agents_md(proj).read_bytes() == before + BLOCK.encode() + after
    assert init.run(proj) == []


def test_start_marker_without_end_is_a_clear_error(proj):
    agents_md(proj).write_bytes(b"<!-- echtpy:start -->\nhalf a block\n")
    with pytest.raises(SystemExit, match="^echtpy: .*no <!-- echtpy:end -->"):
        init.run(proj)


def test_gitignore_with_both_lines_is_left_alone(proj):
    gitignore(proj).write_bytes(b"node_modules/\n.echtpy-log/\n.echtpy/\n")
    assert init.run(proj) == ["created AGENTS.md with the echtpy block", "created CLAUDE.md importing AGENTS.md"]
    assert gitignore(proj).read_bytes() == b"node_modules/\n.echtpy-log/\n.echtpy/\n"


def test_gitignore_with_one_line_gets_the_other(proj):
    gitignore(proj).write_bytes(b"node_modules/\n.echtpy/\n")
    assert init.run(proj) == ["created AGENTS.md with the echtpy block", "created CLAUDE.md importing AGENTS.md",
                              "added .echtpy-log/ to .gitignore"]
    assert gitignore(proj).read_bytes() == b"node_modules/\n.echtpy/\n.echtpy-log/\n"
    assert init.run(proj) == []


def test_gitignore_without_final_newline(proj):
    gitignore(proj).write_bytes(b"node_modules/")
    with_block(proj)
    assert init.run(proj) == ["added .echtpy/, .echtpy-log/ to .gitignore"]
    assert gitignore(proj).read_bytes() == b"node_modules/\n.echtpy/\n.echtpy-log/\n"
    assert init.run(proj) == []


def test_gitignore_line_with_leading_spaces_does_not_count(proj):
    # git keeps leading spaces in a pattern, so "  .echtpy/" does not ignore the folder.
    gitignore(proj).write_bytes(b"  .echtpy/  \n.echtpy-log/   \n")
    with_block(proj)
    assert init.run(proj) == ["added .echtpy/ to .gitignore"]
    assert init.run(proj) == []


@pytest.mark.parametrize("line", [b"/.echtpy/", b".echtpy", b"/.echtpy"])
def test_gitignore_other_forms_that_ignore_the_store(proj, line):
    gitignore(proj).write_bytes(line + b"\n.echtpy-log/\n")
    with_block(proj)
    assert init.run(proj) == []


def test_files_that_are_not_utf8_are_kept_byte_for_byte(proj):
    latin1 = b"# R\xff\xfe latin1 caf\xe9\r\n"
    agents_md(proj).write_bytes(latin1)
    claude_md(proj).write_bytes(latin1)
    gitignore(proj).write_bytes(b"caf\xe9/\n")
    assert init.run(proj) == ["added the echtpy block to AGENTS.md", "added @AGENTS.md to CLAUDE.md",
                              "added .echtpy/, .echtpy-log/ to .gitignore"]
    assert agents_md(proj).read_bytes() == (BLOCK + "\n\n").encode() + latin1
    assert claude_md(proj).read_bytes() == latin1 + b"@AGENTS.md\n"
    assert gitignore(proj).read_bytes() == b"caf\xe9/\n.echtpy/\n.echtpy-log/\n"
    assert init.run(proj) == []
    agents_md(proj).write_bytes(latin1 + b"<!-- echtpy:start -->\nold\n<!-- echtpy:end -->\n\xe9")
    assert init.run(proj) == ["updated the echtpy block in AGENTS.md"]
    assert agents_md(proj).read_bytes() == latin1 + BLOCK.encode() + b"\n\xe9"


def test_start_marker_without_end_exits_2_through_the_command_line(proj, capsys):
    agents_md(proj).write_bytes(b"<!-- echtpy:start -->\nhalf a block\n")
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
    assert init.run(proj) == ["created AGENTS.md with the echtpy block", "created CLAUDE.md importing AGENTS.md",
                              "created .gitignore with .echtpy/, .echtpy-log/",
                              "created echtpy_hook.py"]
    assert agents_md(proj).read_bytes() == (BLOCK + "\n").encode()
    assert hook(proj).read_bytes() == HOOK


def test_repo_without_python_gets_no_hook_and_says_so_every_run(proj):
    rust(proj)
    assert init.run(proj) == ["created AGENTS.md with the echtpy block", "created CLAUDE.md importing AGENTS.md",
                              "created .gitignore with .echtpy/, .echtpy-log/",
                              init.LEFT_OUT]
    assert init.LEFT_OUT == ("left out echtpy_hook.py: no Python file in this repo "
                             "(run echtpy init again once there is one)")
    assert not hook(proj).exists()
    assert agents_md(proj).read_bytes() == (RUST_BLOCK + "\n").encode()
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
    assert agents_md(proj).read_bytes() == (BLOCK + "\n").encode()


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
    agents_md(proj).write_bytes(b"# My app\n")
    init.run(proj)
    assert agents_md(proj).read_bytes() == (RUST_BLOCK + "\n\n").encode() + b"# My app\n"
    (proj.repo / "app.py").write_text("print('hi')\n")
    assert init.run(proj) == ["updated the echtpy block in AGENTS.md", "created echtpy_hook.py"]
    assert agents_md(proj).read_bytes() == (BLOCK + "\n\n").encode() + b"# My app\n"
    assert hook(proj).read_bytes() == HOOK
    assert init.run(proj) == []


def ignored(p: Project, rel: str) -> int:
    return subprocess.run(["git", "-C", str(p.repo), "check-ignore", "-q", "--no-index", "--", rel]).returncode


def test_gitignore_follows_custom_store_and_log(proj):
    proj = Project(**{**vars(proj), "store": proj.repo / "mem", "log": proj.repo / "sub" / "memlog"})
    with_block(proj)
    assert init.run(proj) == ["created .gitignore with .echtpy/, .echtpy-log/, /mem/, /sub/memlog/"]
    assert ignored(proj, "mem/") == 0 and ignored(proj, "sub/memlog/") == 0
    # Anchored: the store's name elsewhere in the repo is app code.
    assert ignored(proj, "src/mem/") == 1
    assert init.run(proj) == []


def test_gitignore_negation_is_overridden(proj):
    gitignore(proj).write_bytes(b".echtpy/\n.echtpy-log/\n!.echtpy/\n")
    with_block(proj)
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
    assert ("1 file in .echtpy/ is tracked by git: run git --literal-pathspecs rm -r --cached -- .echtpy/"
            in init.run(proj))
    (proj.repo / ".echtpy" / "y").write_text("")
    subprocess.run(["git", "-C", str(proj.repo), "add", "-f", ".echtpy/y"], check=True)
    assert ("2 files in .echtpy/ are tracked by git: run git --literal-pathspecs rm -r --cached -- .echtpy/"
            in init.run(proj))


def test_agents_md_holds_the_block_and_claude_md_imports_it(proj):
    # Codex, Antigravity and Devin read AGENTS.md; Claude Code reads it through the import.
    assert init.run(proj) == ["created AGENTS.md with the echtpy block", "created CLAUDE.md importing AGENTS.md",
                              "created .gitignore with .echtpy/, .echtpy-log/"]
    assert agents_md(proj).read_bytes() == (BLOCK + "\n").encode()
    assert claude_md(proj).read_bytes() == b"@AGENTS.md\n"
    assert init.run(proj) == []

    claude_md(proj).write_bytes(b"# App\n")
    assert init.run(proj) == ["added @AGENTS.md to CLAUDE.md"]
    assert claude_md(proj).read_bytes() == b"# App\n@AGENTS.md\n"
    assert init.run(proj) == []
    assert claude_md(proj).read_bytes() == b"# App\n@AGENTS.md\n"

    # Devin reads the first 16,384 bytes of AGENTS.md, so a long file gets the block at its top.
    old = b"# Rules\n" + b"x" * (20_000 - 9) + b"\n"
    assert len(old) == 20_000
    agents_md(proj).write_bytes(old)
    assert init.run(proj) == ["added the echtpy block to AGENTS.md"]
    new = agents_md(proj).read_bytes()
    assert new.find(init.END.encode()) + len(init.END) <= 16_384
    assert new == (BLOCK + "\n\n").encode() + old


@pytest.mark.parametrize("link", ["CLAUDE.md", "AGENTS.md"])
def test_claude_md_linked_to_agents_md_gets_no_import(proj, link):
    # A common setup: one file under both names. An import would make it import itself.
    target = "AGENTS.md" if link == "CLAUDE.md" else "CLAUDE.md"
    (proj.repo / target).write_bytes(b"# Rules\nUse tabs.\n")
    (proj.repo / link).symlink_to(target)
    assert init.run(proj) == ["added the echtpy block to AGENTS.md", "created .gitignore with .echtpy/, .echtpy-log/"]
    shared = (proj.repo / target).read_bytes()
    assert shared.startswith(BLOCK.encode())
    assert b"@AGENTS.md" not in shared.splitlines()
    assert shared.endswith(b"# Rules\nUse tabs.\n")
    assert (proj.repo / link).is_symlink()
    assert init.run(proj) == []


def test_tracked_store_with_a_space_gets_a_command_a_shell_reads_as_one_path(proj):
    proj = Project(**{**vars(proj), "store": proj.repo / "client data"})
    (proj.repo / "client data").mkdir()
    (proj.repo / "client data" / "x").write_text("")
    subprocess.run(["git", "-C", str(proj.repo), "add", "-f", "client data/x"], check=True)
    assert ("1 file in client data/ is tracked by git: run git --literal-pathspecs rm -r --cached -- 'client data/'"
            in init.run(proj))


def test_custom_store_with_glob_comment_and_space_characters_is_ignored_as_written(proj):
    proj = Project(**{**vars(proj), "store": proj.repo / "#mem [1]*"})
    with_block(proj)
    assert init.run(proj) == ["created .gitignore with .echtpy/, .echtpy-log/, /\\#mem\\ \\[1\\]\\*/"]
    assert ignored(proj, "#mem [1]*/") == 0
    # Escaped, so "[1]" and "*" are not a glob that would hide app code.
    assert ignored(proj, "#mem 1x/") == 1
    assert init.run(proj) == []


def test_rules_in_the_clones_own_exclude_file_do_not_count(proj):
    # .git/info/exclude is not committed, so a colleague's clone would not ignore the store.
    (proj.repo / ".git" / "info").mkdir(exist_ok=True)
    (proj.repo / ".git" / "info" / "exclude").write_bytes(b".echtpy/\n.echtpy-log/\n")
    with_block(proj)
    assert init.run(proj) == ["created .gitignore with .echtpy/, .echtpy-log/"]
    assert init.run(proj) == []


@pytest.mark.parametrize("option", ["--store", "--log"])
def test_store_or_log_at_the_repo_root_is_refused(proj, capsys, option):
    with pytest.raises(SystemExit) as e:
        cli.main(["--repo", str(proj.repo), option, str(proj.repo), "--transcripts", str(proj.transcripts), "init"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1 and err.startswith("echtpy: ")
    # Refused before anything is written.
    assert not agents_md(proj).exists() and not gitignore(proj).exists()


def test_file_a_negation_re_includes_is_reported(proj):
    # ".echtpy/*" ignores the folder for git check-ignore, so no line is added, yet the "!" re-includes a file in it.
    gitignore(proj).write_bytes(b".echtpy/*\n!.echtpy/keep\n.echtpy-log/\n")
    (proj.repo / ".echtpy").mkdir()
    (proj.repo / ".echtpy" / "keep").write_text("")
    with_block(proj)
    assert init.run(proj) == ["1 file in .echtpy/ is not ignored by git: a negation in a .gitignore re-includes it"]


def test_users_own_excludes_file_does_not_hide_a_re_included_file(proj, tmp_path, monkeypatch):
    excludes = tmp_path / "excludes"
    excludes.write_bytes(b"keep\n")
    config = tmp_path / "gitconfig"
    config.write_text(f"[core]\n\texcludesFile = {excludes}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    # "!.echtpy/sub/" re-includes the folder, and then no rule of the repo matches sub/keep: only the user's file does.
    gitignore(proj).write_bytes(b".echtpy/*\n!.echtpy/sub/\n.echtpy-log/\n")
    (proj.repo / ".echtpy" / "sub").mkdir(parents=True)
    (proj.repo / ".echtpy" / "sub" / "keep").write_text("")
    with_block(proj)
    assert init.run(proj) == ["1 file in .echtpy/ is not ignored by git: a negation in a .gitignore re-includes it"]


def test_concurrent_init_runs_preserve_both_custom_store_rules(proj):
    import threading

    a = Project(**{**vars(proj), "store": proj.repo / "store-a"})
    b = Project(**{**vars(proj), "store": proj.repo / "store-b"})
    errors = []

    def run_one(p):
        try:
            init.run(p)
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=run_one, args=(p,)) for p in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    assert ignored(proj, "store-a/") == 0 and ignored(proj, "store-b/") == 0
