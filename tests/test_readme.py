"""What the README shows must stay true: its demo block is the real start of `echtpy demo`, every
link between README.md, EVALUATION.md and PLAN.md lands on a heading, and the results against
the tool stay in the README after it is cut."""
import re
from pathlib import Path

from test_committed_demo import clone, run  # noqa: F401  (clone is a fixture)

ROOT = Path(__file__).resolve().parents[1]
DOCS = ["README.md", "EVALUATION.md", "PLAN.md"]


def test_the_readme_demo_block_is_real_output(clone, capsys):  # noqa: F811
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    m = re.search(r"```\n\$ echtpy demo\n(.*?)\n  …\n```\n\n\(the first (\d+) of (\d+) lines\)", readme, re.S)
    assert m, "no demo block in README.md"
    shown = m.group(1).split("\n")
    status, out, _ = run(capsys, "demo")
    lines = out.splitlines()
    assert status == 0
    assert lines[:len(shown)] == shown
    assert (int(m.group(2)), int(m.group(3))) == (len(shown), len(lines))


def slug(heading: str) -> str:
    # GitHub's rule: lowercase, drop punctuation but keep letters, digits, spaces, - and _, spaces to -.
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def anchors(text: str) -> set[str]:
    seen: dict[str, int] = {}
    out = set()
    for line in prose(text):
        if m := re.match(r"#{1,6} (.+)", line):
            s = slug(m.group(1))
            n = seen.get(s, 0)
            seen[s] = n + 1
            out.add(s if n == 0 else f"{s}-{n}")
    return out


def prose(text: str) -> list[str]:
    """The lines outside fenced code blocks."""
    lines, fenced = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced:
            lines.append(line)
    return lines


def test_links_into_the_readme_resolve():
    texts = {name: (ROOT / name).read_text(encoding="utf-8") for name in DOCS}
    heads = {name: anchors(text) for name, text in texts.items()}
    broken = []
    for name, text in texts.items():
        for line in prose(text):
            for target in re.findall(r"\]\(([^)\s]+)\)", line):
                if re.match(r"[a-z]+:", target):
                    continue
                path, _, anchor = target.partition("#")
                path = path or name
                if not (ROOT / path).exists():
                    broken.append(f"{name}: {target}")
                elif anchor and (path not in heads or anchor not in heads[path]):
                    broken.append(f"{name}: {target}")
    assert broken == []


def test_the_readme_keeps_its_caveats():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for text in ["made no difference to accuracy", "did no better than git alone", "16 of 20",
                 "left today's invoices failing", "was written after the first results",
                 "was chosen as the count after the told results were seen", "terse commits", "staged",
                 "no log records", "measured before the 2026-12-05 fixes"]:
        assert text in readme, text
