"""Phase 84: no test inherits the project root an earlier test resolved.

The two tests are the same on purpose: each checks that it starts clean and
then leaves a remembered root behind, so whichever runs second fails if the
`_fresh_project_root` fixture in conftest.py is gone.
"""

from tagteam import state


def _starts_clean_then_pollutes(project, monkeypatch):
    assert state._cached_project_root is None
    (project / "tagteam.yaml").write_text("agents: {}\n", encoding="utf-8")
    monkeypatch.chdir(project)
    assert state._resolve_project_root() == str(project.resolve())
    assert state._cached_project_root == str(project.resolve())


def test_root_is_fresh_first(tmp_path, monkeypatch):
    _starts_clean_then_pollutes(tmp_path, monkeypatch)


def test_root_is_fresh_second(tmp_path, monkeypatch):
    _starts_clean_then_pollutes(tmp_path, monkeypatch)
