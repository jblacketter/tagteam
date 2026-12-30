"""Phase 100: `reviewer_runs: inline` makes `session start` open the lead only."""

import json
import shlex
from unittest.mock import patch

import pytest

from tagteam import iterm, session as sess, terminal
from tagteam.session import PRIME_MESSAGE, SESSION_NAME

AGENTS = "agents:\n  lead:\n    name: Claude\n  reviewer:\n    name: Codex\n"
INLINE = AGENTS + "reviewer_runs: inline\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "tagteam.yaml").write_text(INLINE)
    for name in ("_iterm2_supported", "_terminal_supported", "_tmux_supported"):
        monkeypatch.setattr(sess, name, lambda: True)
    monkeypatch.setattr("tagteam.watcher.other_live_watcher", lambda root: None)
    monkeypatch.setattr("tagteam.session.time.sleep", lambda s: None)
    return tmp_path


def _session_file(project, backend="iterm2", roles=("lead", "watcher", "reviewer")):
    path = project / ".handoff-session.json"
    path.write_text(json.dumps({"backend": backend, "tabs": {r: {"session_id": f"{r}-id"} for r in roles}}))
    return path


# --- which roles ----------------------------------------------------------------

@pytest.mark.parametrize("text, roles", [
    (INLINE, ("lead",)),
    (AGENTS, ("lead", "watcher", "reviewer")),
    (AGENTS + "reviewer_runs: terminal\n", ("lead", "watcher", "reviewer")),
    (None, ("lead", "watcher", "reviewer")),
])
def test_session_roles(tmp_path, text, roles):
    if text is not None:
        (tmp_path / "tagteam.yaml").write_text(text)
    assert sess.session_roles(str(tmp_path)) == roles


# --- iTerm2 -----------------------------------------------------------------------

@pytest.fixture
def fake_iterm(project, monkeypatch):
    scripts, writes = [], []
    monkeypatch.setattr(iterm, "iterm_is_running", lambda: True)
    monkeypatch.setattr(iterm, "_ensure_iterm_ready", lambda: None)
    monkeypatch.setattr(iterm, "_session_path", lambda sid: str(project))
    monkeypatch.setattr(iterm, "get_session_contents", lambda sid, last_n_lines=5: "❯ ")
    monkeypatch.setattr(iterm, "_osascript", lambda s: scripts.append(s) or "lead-id")
    monkeypatch.setattr(iterm, "write_text_to_session", lambda sid, text: writes.append((sid, text)) or True)
    return scripts, writes


def test_iterm_opens_and_launches_the_lead_only(project, fake_iterm, capsys):
    scripts, writes = fake_iterm
    assert sess.ensure_session(str(project), "iterm2", launch=True) == "created"
    assert "create tab" not in scripts[0] and "Reviewer" not in scripts[0]
    assert writes == [("lead-id", f"cd {project.resolve()} && claude"), ("lead-id", PRIME_MESSAGE)]
    saved = json.loads((project / ".handoff-session.json").read_text())
    assert saved["tabs"] == {"lead": {"session_id": "lead-id"}}
    out = capsys.readouterr().out
    assert "reviewer_runs: inline" in out and "tagteam review" in out
    assert "Watcher  -" not in out and "Reviewer -" not in out


def test_iterm_no_launch_opens_the_lead_tab_and_types_nothing(project, fake_iterm):
    scripts, writes = fake_iterm
    assert sess.ensure_session(str(project), "iterm2", launch=False) == "created"
    assert "create tab" not in scripts[0]
    assert writes == []


# --- Terminal.app -----------------------------------------------------------------

def test_terminal_opens_and_launches_the_lead_only(project, monkeypatch, capsys):
    opened, writes = [], []
    monkeypatch.setattr(terminal, "terminal_is_running", lambda: True)
    monkeypatch.setattr(terminal, "_ensure_terminal_ready", lambda: None)
    monkeypatch.setattr(terminal, "_osascript", lambda s, *a, **k: "")
    monkeypatch.setattr(terminal, "_window_ids", lambda: [1] + [100 + i for i in range(len(opened))])
    monkeypatch.setattr(terminal, "_do_script", lambda cmd, target: opened.append(cmd))
    monkeypatch.setattr(terminal, "_tty_of_window", lambda wid: f"/dev/ttys{wid}")
    monkeypatch.setattr(terminal, "get_session_contents", lambda sid, last_n_lines=5: "❯ ")
    monkeypatch.setattr(terminal, "write_text_to_session", lambda sid, text: writes.append((sid, text)) or True)
    assert sess.ensure_session(str(project), "terminal", launch=True) == "created"
    assert len(opened) == 1
    assert writes == [("/dev/ttys100", "claude"), ("/dev/ttys100", PRIME_MESSAGE)]
    saved = json.loads((project / ".handoff-session.json").read_text())
    assert saved["tabs"] == {"lead": {"session_id": "/dev/ttys100", "window_id": 100}}
    assert "tagteam review" in capsys.readouterr().out


# --- tmux -------------------------------------------------------------------------

@pytest.mark.parametrize("launch", [True, False])
def test_tmux_opens_one_pane(project, monkeypatch, launch, capsys):
    calls = []
    monkeypatch.setattr(sess, "session_exists", lambda: False)
    monkeypatch.setattr(sess, "_tmux", lambda *a, **k: calls.append(a))
    monkeypatch.setattr("tagteam.watcher.capture_pane", lambda pane, last_n_lines=5: "❯ ")
    assert sess.ensure_session(str(project), "tmux", launch=launch) == "created"
    assert not [c for c in calls if c[0] in ("split-window", "select-layout")]
    pane = f"{SESSION_NAME}:0.0"
    want = [("send-keys", "-t", pane, "claude", "Enter"), ("send-keys", "-t", pane, PRIME_MESSAGE, "Enter")]
    assert [c for c in calls if c[0] == "send-keys"] == (want if launch else [])
    assert "tagteam review" in capsys.readouterr().out


def _tmux_there(monkeypatch, path, panes):
    monkeypatch.setattr(sess, "session_exists", lambda: True)
    monkeypatch.setattr(sess, "_tmux", lambda *a, **k: type("R", (), {"stdout": f"{panes} {path}\n", "returncode": 0})())


def test_tmux_three_panes_of_this_project(project, monkeypatch, capsys):
    _tmux_there(monkeypatch, project.resolve(), 3)
    assert sess.ensure_session(str(project), "tmux", launch=True, attach_existing=False) == "error"
    assert "tagteam session kill --backend tmux" in capsys.readouterr().out


@pytest.mark.parametrize("path", ["{project}", ".", ""])
def test_tmux_one_pane_is_an_existing_session(project, monkeypatch, path):
    _tmux_there(monkeypatch, path.format(project=project.resolve()), 1)
    assert sess.ensure_session(str(project), "tmux", launch=True, attach_existing=False) == "exists"


@pytest.mark.parametrize("path, panes", [
    ("/somewhere/other project", 3), ("/somewhere/other project", 1),
    (".", 3), ("", 3),      # started by an older tagteam, or unreadable: nobody knows whose it is
])
def test_tmux_session_not_known_to_be_ours_is_never_offered_for_killing(project, monkeypatch, capsys, path, panes):
    _tmux_there(monkeypatch, path, panes)
    assert sess.ensure_session(str(project), "tmux", launch=True, attach_existing=False) == "error"
    out = capsys.readouterr().out
    assert "kill" not in out and "tmux list-panes" in out
    if path.startswith("/"):
        assert path in out


def test_tmux_session_records_the_absolute_project_dir(project, monkeypatch):
    calls = []
    monkeypatch.chdir(project)
    monkeypatch.setattr(sess, "session_exists", lambda: False)
    monkeypatch.setattr(sess, "_tmux", lambda *a, **k: calls.append(a))
    assert sess.ensure_session(".", "tmux", launch=False) == "created"
    assert calls[0][-2:] == ("-c", str(project.resolve()))


# --- manual -----------------------------------------------------------------------

def test_manual_prints_the_lead_command_only(project, capsys):
    assert sess.ensure_session(str(project), "manual", launch=True) == "manual"
    out = capsys.readouterr().out
    assert "Lead terminal:     claude" in out and "tagteam review" in out
    assert "watch --mode" not in out and "Reviewer terminal" not in out and "both agents" not in out


# --- what is still running ----------------------------------------------------------

@pytest.mark.parametrize("backend", ["iterm2", "terminal", "tmux", "manual"])
def test_a_running_watcher_refuses(project, monkeypatch, capsys, backend):
    monkeypatch.setattr("tagteam.watcher.other_live_watcher", lambda root: {"pid": 4242, "mode": "iterm2"})
    monkeypatch.setattr(sess, "session_exists", lambda: False)
    with patch("tagteam.iterm.create_session") as a, patch("tagteam.terminal.create_session") as b, \
         patch("tagteam.session.create_tmux_session") as c:
        assert sess.ensure_session(str(project), backend, launch=True) == "error"
    assert not (a.called or b.called or c.called)
    out = capsys.readouterr().out
    assert "4242" in out and "kill 4242" in out


@pytest.mark.parametrize("requested", ["iterm2", "terminal"])
def test_a_live_three_tab_session_refuses_and_keeps_its_file(project, capsys, requested):
    path = _session_file(project)
    with patch("tagteam.iterm._any_session_alive", return_value=True), \
         patch("tagteam.iterm.create_session") as a, patch("tagteam.terminal.create_session") as b:
        assert sess.ensure_session(str(project), requested, launch=True) == "error"
    assert not (a.called or b.called) and path.exists()
    assert "tagteam session kill --backend iterm2" in capsys.readouterr().out


@pytest.mark.parametrize("backend", ["iterm2", "terminal"])
def test_the_printed_kill_command_reaches_the_target_not_the_cwd(tmp_path, monkeypatch, capsys, backend):
    here, target = tmp_path / "a", tmp_path / "b {example} project"
    for d in (here, target):
        d.mkdir()
        (d / "tagteam.yaml").write_text(INLINE)
        _session_file(d, backend)
    monkeypatch.chdir(here)
    monkeypatch.setattr(sess, "_iterm2_supported", lambda: True)
    monkeypatch.setattr(sess, "_terminal_supported", lambda: True)
    module = {"iterm2": "iterm", "terminal": "terminal"}[backend]
    with patch(f"tagteam.{module}._any_session_alive", return_value=True):
        assert sess.session_command(["start", "--backend", backend, "--dir", str(target), "--no-launch"]) == 1
    line = next(x for x in capsys.readouterr().out.splitlines() if "tagteam session kill" in x)
    argv = shlex.split(line[line.index("tagteam session kill"):])
    with patch(f"tagteam.{module}.kill_session") as kill:
        assert sess.session_command(argv[2:]) == 0
    kill.assert_called_once_with(str(target.resolve()))


@pytest.mark.parametrize("config", [INLINE, AGENTS])
def test_a_lead_only_session_on_the_other_backend_prints_a_kill_for_the_target(tmp_path, monkeypatch, capsys, config):
    here, target = tmp_path / "a", tmp_path / "b {example} project"
    for d in (here, target):
        d.mkdir()
        (d / "tagteam.yaml").write_text(config)
        _session_file(d, "iterm2", roles=("lead",))
    monkeypatch.chdir(here)
    monkeypatch.setattr(sess, "_terminal_supported", lambda: True)
    monkeypatch.setattr("tagteam.watcher.other_live_watcher", lambda root: None)
    with patch("tagteam.iterm._any_session_alive", return_value=True):
        assert sess.session_command(["start", "--backend", "terminal", "--dir", str(target), "--no-launch"]) == 1
    line = next(x for x in capsys.readouterr().out.splitlines() if "tagteam session kill" in x)
    command = line[line.index("tagteam session kill"):]
    with patch("tagteam.iterm.kill_session") as kill:
        assert sess.session_command(shlex.split(command)[2:]) == 0
    kill.assert_called_once_with(str(target.resolve()))


@pytest.mark.parametrize("backend, driver", [("iterm2", iterm), ("terminal", terminal)])
def test_the_drivers_own_refusal_names_the_project_too(tmp_path, capsys, backend, driver):
    _session_file(tmp_path, backend)
    with patch.object(driver, "_any_session_alive", return_value=True):
        assert driver.create_session(str(tmp_path)) is False
    assert sess.kill_command(str(tmp_path), backend) in capsys.readouterr().out


def _foreign(tmp_path, where, config, backend="iterm2", roles=("lead", "watcher", "reviewer")):
    """A project whose session lookup finds another project's session file."""
    owner = tmp_path / "owner {example}"
    target = owner / "nested" if where == "parent folder" else tmp_path / "target"
    target.mkdir(parents=True)
    owner.mkdir(exist_ok=True)
    (target / "tagteam.yaml").write_text(config)
    path = _session_file(owner if where == "parent folder" else target, backend, roles)
    path.write_text(json.dumps({**json.loads(path.read_text()), "project_dir": str(owner)}))
    return owner, target, path


@pytest.mark.parametrize("where", ["parent folder", "copied file"])
@pytest.mark.parametrize("config, requested", [
    (INLINE, "iterm2"), (INLINE, "terminal"), (AGENTS, "terminal"),
])
@pytest.mark.parametrize("roles", [("lead",), ("lead", "watcher", "reviewer")])
def test_another_projects_session_is_never_offered_for_killing(
        tmp_path, monkeypatch, capsys, where, config, requested, roles):
    owner, target, path = _foreign(tmp_path, where, config, roles=roles)
    for name in ("_iterm2_supported", "_terminal_supported"):
        monkeypatch.setattr(sess, name, lambda: True)
    with patch("tagteam.iterm._any_session_alive", return_value=True), \
         patch("tagteam.iterm.create_session") as a, patch("tagteam.terminal.create_session") as b:
        assert sess.ensure_session(str(target), requested, launch=True) == "error"
    out = capsys.readouterr().out
    assert not (a.called or b.called) and path.exists()
    assert "session kill" not in out and str(owner) in out
    if config == AGENTS:
        assert "--backend iterm2" in out        # switching backend is still a way on


@pytest.mark.parametrize("where", ["parent folder", "copied file"])
@pytest.mark.parametrize("backend, driver", [("iterm2", iterm), ("terminal", terminal)])
def test_the_drivers_do_not_offer_it_either(tmp_path, capsys, where, backend, driver):
    owner, target, path = _foreign(tmp_path, where, AGENTS, backend)
    with patch.object(driver, "_any_session_alive", return_value=True):
        assert driver.create_session(str(target)) is False
    out = capsys.readouterr().out
    assert "session kill" not in out and str(owner) in out and str(path) in out


def test_only_the_lead_tab_left_open_is_an_existing_session(project, monkeypatch):
    _session_file(project)
    monkeypatch.setattr(iterm, "iterm_is_running", lambda: True)
    monkeypatch.setattr(iterm, "session_id_is_valid", lambda sid: sid == "lead-id")
    with patch("tagteam.iterm.create_session") as create:
        assert sess.ensure_session(str(project), "iterm2", launch=True) == "exists"
    create.assert_not_called()


def test_without_the_setting_a_running_watcher_is_not_asked_about(tmp_path, monkeypatch):
    (tmp_path / "tagteam.yaml").write_text(AGENTS)
    monkeypatch.setattr("tagteam.watcher.other_live_watcher",
                        lambda root: pytest.fail("three-terminal start must not change"))
    assert sess.ensure_session(str(tmp_path), "manual", launch=True) == "manual"


def test_a_misspelled_value_is_refused_not_ignored(project, capsys):
    (project / "tagteam.yaml").write_text(AGENTS + "reviewer_runs: Inline\n")
    assert sess.ensure_session(str(project), "manual", launch=True) == "error"
    out = capsys.readouterr().out
    assert "reviewer_runs" in out and "Inline" in out


# --- the surfaces around it -----------------------------------------------------------

def test_quickstart_box_does_not_mention_a_reviewer_tab(project, capsys):
    from tagteam import cli
    with patch("tagteam.setup.run_setup"), patch("tagteam.cli.run_init", return_value=True), \
         patch("tagteam.session.ensure_session", return_value="created"):
        assert cli.quickstart_command(["--dir", str(project), "--backend", "iterm2"]) == 0
    out = capsys.readouterr().out
    assert "In the Lead tab, tell Claude:" in out
    assert "In the Reviewer" not in out and "tagteam review" in out


def test_health_does_not_report_a_missing_reviewer(project):
    from tagteam.state import _check_agent_health
    _session_file(project, roles=("lead",))
    lines = []
    with patch("tagteam.iterm.session_id_is_valid", return_value=True), \
         patch("tagteam.iterm.get_session_contents", return_value="❯ "):
        _check_agent_health(lines, str(project))
    assert len(lines) == 1 and "lead" in lines[0]
