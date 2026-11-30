#!/usr/bin/env python3
"""Documentation and site checks that run on every pull request, documentation-only ones included.

* Every local link in a maintained Markdown file resolves, and a `#anchor` names a heading of the target.
* Every local `src`/`href` in the site resolves inside `docs/site/` (the site is deployed on its own).
* README and site images come from the one shared folder, `docs/site/assets/img/`.
* Every image in that folder is used somewhere (no stale screenshots).
* Every architecture, benchmark and security page is listed in the documentation index.

Standard library only. Exit 1 with one line per problem.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "docs" / "site"
IMAGES = SITE / "assets" / "img"
MARKDOWN = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "SECURITY.md", *sorted((ROOT / "docs").rglob("*.md"))]
LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|!\[[^\]]*\]\(([^)\s]+)\)")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
ATTR = re.compile(r"""(?:src|href)=["']([^"'#?]+)""")


def anchor(text: str) -> str:
    """GitHub's heading anchor: lower case, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"`|\*|_(?=\w)|(?<=\w)_", "", text.strip().lower())
    return re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", text))


def local(target: str) -> bool:
    return not re.match(r"^(?:[a-z]+:|//|mailto:)", target)


def main() -> int:
    problems: list[str] = []
    used_images: set[Path] = set()
    for page in MARKDOWN:
        if not page.is_file() or "node_modules" in page.parts:
            continue
        text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.S)
        for match in LINK.finditer(text):
            target = match.group(1) or match.group(2)
            if not local(target):
                continue
            path_part, _, fragment = target.partition("#")
            resolved = (page.parent / path_part).resolve() if path_part else page
            where = page.relative_to(ROOT)
            if not resolved.exists():
                problems.append(f"{where}: link to a missing file: {target}")
                continue
            if resolved.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".mp4", ".webm"):
                used_images.add(resolved)
                if match.group(2) and IMAGES not in resolved.parents and page.parent != SITE:
                    problems.append(f"{where}: image outside {IMAGES.relative_to(ROOT)}: {target}")
            if fragment and resolved.suffix == ".md":
                anchors = {anchor(h) for h in HEADING.findall(resolved.read_text(encoding="utf-8"))}
                if fragment not in anchors:
                    problems.append(f"{where}: no heading for #{fragment} in {resolved.relative_to(ROOT)}")
    for page in sorted(SITE.rglob("*")):
        if page.suffix not in (".html", ".css", ".js") or not page.is_file():
            continue
        text = page.read_text(encoding="utf-8")
        found = ATTR.findall(text) + re.findall(r"""url\(["']?([^"')#?]+)""", text) + re.findall(r'''["'](assets/img/[^"'?#]+)["']''', text)
        for target in found:
            if not local(target):
                continue
            resolved = (page.parent / target).resolve() if not target.startswith("assets/") else (SITE / target).resolve()
            if SITE not in resolved.parents:
                problems.append(f"{page.relative_to(ROOT)}: points outside the site: {target}")
            elif not resolved.exists():
                problems.append(f"{page.relative_to(ROOT)}: missing asset: {target}")
            else:
                used_images.add(resolved)
    for image in sorted(IMAGES.iterdir()):
        if image.is_file() and image.resolve() not in used_images:
            problems.append(f"{image.relative_to(ROOT)}: not used by the README, the docs or the site")
    index = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
    for folder in ("architecture", "benchmarks", "security"):
        for page in sorted((ROOT / "docs" / folder).glob("*.md")):
            if f"{folder}/{page.name}" not in index:
                problems.append(f"docs/README.md does not list {folder}/{page.name}")
    for problem in problems:
        print(problem)
    print(f"{len(problems)} problem(s) in {len(MARKDOWN)} Markdown files and the site.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
