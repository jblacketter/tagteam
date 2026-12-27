"""The README as PyPI gets it (`scripts/pypi_readme.py`, run by publish.yml)."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("pypi_readme", ROOT / "scripts" / "pypi_readme.py")
pypi_readme = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pypi_readme)

RAW = "https://raw.githubusercontent.com/jblacketter/tagteam/v1.2.3/"
BLOB = "https://github.com/jblacketter/tagteam/blob/v1.2.3/"


def test_the_real_readme_has_no_relative_path_left():
    before = (ROOT / "README.md").read_text(encoding="utf-8")
    after = pypi_readme.absolute(before, "v1.2.3", ROOT)
    targets = re.findall(r'\]\(([^)\s]+)\)|(?:src|href)="([^"]+)"', after)
    assert [t for t in map("".join, targets) if not t.startswith(("https://", "#"))] == []
    assert f'src="{RAW}docs/assets/banner.svg"' in after
    assert f"]({BLOB}docs/how-tagteam-works.md#cockpit)" in after
    # nothing but the addresses changed
    assert after.replace(RAW, "").replace(BLOB, "") == before


def test_what_is_rewritten_and_what_is_not(tmp_path):
    (tmp_path / "a.md").write_text("x")
    (tmp_path / "p.png").write_text("x")
    text = ('[a](a.md) [here](#x) [web](https://e.org/a.md) ![p](p.png) [![p](p.png)](a.md)\n'
            '<a href="a.md"><img width="9" src="p.png"></a>\n```bash\n[a](a.md)\n```\n[a](a.md#s)\n')
    assert pypi_readme.absolute(text, "v1.2.3", tmp_path) == (
        f'[a]({BLOB}a.md) [here](#x) [web](https://e.org/a.md) ![p]({RAW}p.png) [![p]({RAW}p.png)]({BLOB}a.md)\n'
        f'<a href="{BLOB}a.md"><img width="9" src="{RAW}p.png"></a>\n```bash\n[a](a.md)\n```\n[a]({BLOB}a.md#s)\n')


def test_a_missing_file_stops_the_release(tmp_path):
    with pytest.raises(ValueError, match="gone.png"):
        pypi_readme.absolute("![x](gone.png)", "v1.2.3", tmp_path)


def test_each_diagram_becomes_its_drawn_twin():
    from tests.test_docs_story import DIAGRAM_CONTRACT
    assert [f"tagteam-{n}.svg" for n in pypi_readme.DIAGRAMS] == [DIAGRAM_CONTRACT[i] for i in sorted(DIAGRAM_CONTRACT)]
    before = (ROOT / "README.md").read_text(encoding="utf-8")
    after = pypi_readme.drawn(before, ROOT)
    assert "```mermaid" not in after
    pictures = re.findall(r'<img src="docs/media/tagteam-(\w+)\.svg" alt="([^"]{40,})" width="800">', after)
    assert tuple(n for n, _ in pictures) == pypi_readme.DIAGRAMS
    # each in its own place: the text between the diagrams is untouched
    assert re.split(r'<p align="center"><img src="docs/media/tagteam-.*</p>', after) == re.split(r"```mermaid\n[\s\S]*?\n```", before)


def test_a_diagram_without_a_drawing_stops_the_release():
    with pytest.raises(ValueError, match="1 Mermaid"):
        pypi_readme.drawn("```mermaid\nx\n```\n", ROOT)


def test_publish_runs_it_before_the_build():
    text = (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    assert text.index('scripts/pypi_readme.py "${GITHUB_REF_NAME}"') < text.index("python -m build\n")
