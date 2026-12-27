#!/usr/bin/env python3
"""Rewrite README.md for the PyPI page: PyPI shows the README without the
repository around it, so a relative image or link is broken there, and a
Mermaid diagram is shown as its source.

    python scripts/pypi_readme.py v3.14.24        # rewrites README.md in place

Only publish.yml runs this, in its own checkout, right before the build. The
committed README keeps its relative paths, which work on GitHub, on any branch
and in a clone. Addresses are pinned to the tag, so an old release's page keeps
the pictures it shipped with. Each diagram
becomes its drawn twin from docs/media/. Exits 1 on a path that is not in the
tree, or on a diagram without a twin.
"""
from __future__ import annotations

import html
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = "jblacketter/tagteam"
_IMAGE = re.compile(r'(!\[[^\]]*\]\(|<img\b[^>]*?\bsrc=")([^)"\s]+)')
_LINK = re.compile(r'((?<!!)\[[^\]]*\]\(|\]\(|<a\b[^>]*?\bhref=")([^)"\s]+)')
# the README's diagrams, in order; tests/test_docs_story.py keeps each pair alike
DIAGRAMS = ("loop", "cycle", "modes", "headless")
_MERMAID = re.compile(r"^```mermaid\n.*?^```[^\n]*$", re.M | re.S)
_FENCE = re.compile(r"(^```.*?^```[^\n]*$)", re.M | re.S)
_ELSEWHERE = re.compile(r"[a-z][a-z0-9+.-]*:|#|//", re.I)       # an address, or a place on this page


def drawn(text: str, root: Path) -> str:
    found = len(_MERMAID.findall(text))
    if found != len(DIAGRAMS):
        raise ValueError(f"README.md has {found} Mermaid diagrams, docs/media/ has drawings for {len(DIAGRAMS)}")
    names = iter(DIAGRAMS)

    def sub(_: re.Match) -> str:
        path = f"docs/media/tagteam-{next(names)}.svg"
        alt = ET.parse(root / path).getroot().get("aria-label", "")
        return f'<p align="center"><img src="{path}" alt="{html.escape(alt)}" width="800"></p>'
    return _MERMAID.sub(sub, text)


def absolute(text: str, ref: str, root: Path) -> str:
    def to(base: str):
        def sub(m: re.Match) -> str:
            before, target = m.groups()
            if _ELSEWHERE.match(target):
                return m.group(0)
            path = target.split("#")[0]
            if not (root / path).is_file():
                raise ValueError(f"README.md points to {target!r}, which is not in the tree")
            return f"{before}{base}/{REPO}/{'blob/' if 'raw' not in base else ''}{ref}/{target}"
        return sub

    parts = _FENCE.split(text)                 # odd parts are code blocks: left alone
    for i in range(0, len(parts), 2):
        parts[i] = _IMAGE.sub(to("https://raw.githubusercontent.com"), parts[i])
        parts[i] = _LINK.sub(to("https://github.com"), parts[i])
    return "".join(parts)


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not re.fullmatch(r"v\d[\w.]*", argv[0]):
        print("usage: pypi_readme.py vX.Y.Z", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parent.parent
    readme = root / "README.md"
    try:
        text = absolute(drawn(readme.read_text(encoding="utf-8"), root), argv[0], root)
    except (OSError, ET.ParseError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    readme.write_text(text, encoding="utf-8")
    print(f"README.md: diagrams are pictures, relative images and links point to {REPO} at {argv[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
