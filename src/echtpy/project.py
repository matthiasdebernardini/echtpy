"""Where one project's raw sources, tables and links live."""
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Project:
    repo: Path           # the git work tree
    store: Path          # tables/ and links.rl; rebuilt from raw, safe to delete
    log: Path            # errors.jsonl and logs.jsonl from the hook, asks/, meetings/ and tasks.jsonl from echtpy; raw, never in store
    transcripts: Path    # a Claude Code "projects" directory
    recorded_root: Path  # the repo's absolute path when the transcripts were recorded

    @property
    def tables(self) -> Path:
        return self.store / "tables"

    @property
    def links(self) -> Path:
        return self.store / "links.rl"

    @property
    def errors_log(self) -> Path:
        return self.log / "errors.jsonl"

    @property
    def logs_log(self) -> Path:
        return self.log / "logs.jsonl"


def git_toplevel(cwd: Path) -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"echtpy: not inside a git work tree: {cwd} (give --repo)")
    return Path(out.stdout.strip())


def default_transcripts() -> Path:
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return Path(config) / "projects"


def _toplevel_if_git(path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_dir():
        return resolved
    out = subprocess.run(["git", "-C", str(resolved), "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True)
    return Path(out.stdout.strip()).resolve() if out.returncode == 0 and out.stdout.strip() else resolved


def resolve(repo: str | Path | None = None, store: str | Path | None = None,
            log: str | Path | None = None, transcripts: str | Path | None = None,
            recorded_root: str | Path | None = None) -> Project:
    """Fill every path the caller left out with its default."""
    repo_path = _toplevel_if_git(Path(repo)) if repo else git_toplevel(Path.cwd())
    return Project(
        repo=repo_path,
        store=Path(store).resolve() if store else repo_path / ".echtpy",
        log=Path(log).resolve() if log else repo_path / ".echtpy-log",
        transcripts=Path(transcripts).expanduser().resolve() if transcripts else default_transcripts(),
        # Not resolved: it names a path on the machine that recorded the transcripts.
        recorded_root=Path(recorded_root) if recorded_root else Path(os.path.realpath(repo_path)),
    )
