"""What the public repository must hold: an MIT LICENSE with no email address, the licence in
pyproject.toml, a README that says which provider, model and key `ask` uses, and no pointer to
the builder's private notes or earlier project in any tracked file."""
import subprocess
import tomllib
from pathlib import Path

from echtpy import ask, gate

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ["research/", "Projects/echt"]
MAY_NAME_PRIVATE = {".gitignore", "CLAUDE.md", "tests/test_public_repo.py"}


def test_license_is_mit_and_holds_no_email():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("MIT License")
    assert gate.EMAIL.search(text) is None


def test_pyproject_names_the_license():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "MIT"
    assert "LICENSE" in project["license-files"]


def test_readme_names_provider_model_and_where_the_key_goes():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for text in ["Anthropic", ask.MODEL, ".env.example", "ANTHROPIC_API_KEY"]:
        assert text in readme, text


def test_no_tracked_file_points_at_private_paths():
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True,
                             check=True).stdout.decode().split("\0")
    found = []
    for name in tracked:
        path = ROOT / name
        if not name or name in MAY_NAME_PRIVATE or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:  # binary file: scan raw bytes directly instead of skipping
            found += [f"{name}: binary holds {p}" for p in PRIVATE if p.encode() in data]
            continue
        text = data.decode("utf-8", errors="replace")
        found += [f"{name}:{n}: {p}" for n, line in enumerate(text.splitlines(), 1)
                  for p in PRIVATE if p in line]
    assert found == []


def test_recording_image_gets_the_license_files():
    # The build backend refuses a license-files entry that matches no file, so the recording
    # image's `uv tool install` fails unless the build context and the COPY both carry them.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    allowed = {line[1:] for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
               if line.startswith("!")}
    copied = {name for line in (ROOT / "demo/record/Dockerfile").read_text(encoding="utf-8").splitlines()
              if line.startswith("COPY ") and line.split()[-1] == "/src/echtpy/"
              for name in line.split()[1:-1] if not name.startswith("--")}
    for name in project["license-files"]:
        assert name in allowed, name
        assert name in copied, name
