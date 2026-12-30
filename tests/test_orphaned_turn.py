"""Phase 98: an agent whose runner died still holds the turn.

The gap itself is tested with real processes: a runner drives the shipped engine, is killed, and
its agent goes on. The rest are the rules that follow from it."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from tagteam import cockpit_api as capi
from tagteam import controls, procs
from tagteam import headless as h
from tagteam import lead_chat as lc
from tagteam.state import read_state, write_state
from tests.test_cockpit_composer import network, page  # noqa: F401
from tests.test_headless import REPO, _engine, _init_cycle, fake_path, project  # noqa: F401

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")

AGENT = r'''
import os, signal, subprocess, sys, time
signal.signal(signal.SIGPIPE, signal.SIG_IGN)
root = sys.argv[1]
open(os.path.join(root, "agent.pid"), "a").write(str(os.getpid()) + "\n")
t = time.time()
while not os.path.exists(os.path.join(root, "agent.go")) and time.time() - t < 60:
    time.sleep(0.05)
if os.path.exists(os.path.join(root, "agent.approve")):
    subprocess.run([sys.executable, "-m", "tagteam", "cycle", "add", "--phase", "feat-x", "--type", "plan", "--role",
                    "reviewer", "--action", "APPROVE", "--round", "1", "--updated-by", "Codex", "--content", "ok"],
                   cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
'''
RUNNER = r'''
import sys
sys.path.insert(0, %r)
from pathlib import Path
from tagteam import headless as h
from tagteam.config import read_config
from tagteam.state import read_state
root = Path(sys.argv[1])
e = h.HeadlessEngine(root, read_config(root / "tagteam.yaml"), lead_name="Claude", reviewer_name="Codex")
assert not e.validate()
e.run_owed_turn(read_state(str(root)))
'''


def _wait(pred, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return bool(pred())


@pytest.fixture
def agent(project, fake_path, tmp_path):  # noqa: F811
    """`codex` waits for `agent.go`, ignores a broken pipe, and is reaped whatever the test does."""
    src = tmp_path / "agent.py"
    src.write_text(AGENT)
    shim = fake_path / "codex"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{src}" "{project}"\n')
    shim.chmod(0o755)
    _init_cycle(project)
    yield project
    for pid in _agents(project):
        procs.kill_tree(pid)


def _agents(root) -> list[int]:
    f = Path(root) / "agent.pid"
    return [int(x) for x in f.read_text().split()] if f.exists() else []


def _orphan(root, sig=signal.SIGKILL if os.name != "nt" else None) -> dict:
    """Start the owed turn in its own process, kill that process, return the marker it left."""
    r = subprocess.Popen([sys.executable, "-c", RUNNER % str(REPO), str(root)], cwd=root,
                         env={**os.environ, "PYTHONPATH": str(REPO)})
    assert _wait(lambda: _agents(root) and (h.read_inflight(root) or {}).get("pid"))
    os.kill(r.pid, sig)
    r.wait(20)
    return h.read_inflight(root)


def _fields(**over) -> dict:
    me = os.getpid()
    return {"stem": "new", "watcher_pid": me, "watcher_ident": procs.identity(me), "pid": None, "child_ident": None, **over}


def _claim(root, **over):
    return h.claim_turn_slot(root, kind="cycle", role="reviewer", fields=_fields(**over))


def _dead() -> int:
    p = subprocess.Popen([sys.executable, "-c", ""])
    p.wait()
    return p.pid


def _write(root, **m) -> dict:
    m = {"kind": "cycle", "role": "reviewer", "stem": "s", "owner_token": "A", "provider": "codex", **m}
    h.inflight_path(root).parent.mkdir(parents=True, exist_ok=True)
    h.inflight_path(root).write_text(json.dumps(m))
    return m


@pytest.fixture
def sleeper():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=(os.name != "nt"))
    time.sleep(0.1)
    yield p
    p.kill(); p.wait()


def _cancel(root, *args) -> tuple[int, str]:
    import io
    out = io.StringIO()
    return controls.cancel_turn_command([*args, "--by", "greg"], project_root=root, out=out), out.getvalue()


# ---------------------------------------------------------------------------
@posix
class TestTheGap:
    def test_a_second_agent_waits_for_the_first_then_starts(self, agent):
        left = _orphan(agent)
        first = _agents(agent)[0]
        assert procs.pid_alive(first)
        with pytest.raises(h.SlotBusy) as e:
            _claim(agent)
        assert str(first) in e.value.reason and "cancel-turn" in e.value.reason
        eng = _engine(agent)
        assert eng.run_owed_turn(read_state(str(agent))) is None and _agents(agent) == [first]
        (agent / "agent.go").touch()
        assert _wait(lambda: not procs.pid_alive(first))
        c = _claim(agent)                                          # nobody had to do anything
        assert c.recovered_from["stem"] == left["stem"]
        h.release_turn_slot(c)

    def test_cancel_turn_stops_it_pauses_first_and_says_what_it_recorded(self, agent, monkeypatch):
        _orphan(agent)
        first, seen = _agents(agent)[0], []
        real = h.kill_pid_tree
        monkeypatch.setattr(h, "kill_pid_tree", lambda pid: (seen.append(bool(h.read_pause(agent))), real(pid))[1])
        rc, out = _cancel(agent)
        assert rc == 0 and seen == [True], out
        assert not procs.pid_alive(first) and h.read_inflight(agent) is None
        assert "recorded nothing" in out and "tagteam resume" in out
        assert h.read_pause(agent)["outcome"] == "cancelled"

    def test_a_verdict_it_recorded_starts_nobody_else(self, agent):
        stale = read_state(str(agent))
        _orphan(agent)
        (agent / "agent.approve").touch(); (agent / "agent.go").touch()
        assert _wait(lambda: not procs.pid_alive(_agents(agent)[0]))
        assert read_state(str(agent))["result"] == "approved"
        eng = _engine(agent)
        assert eng.run_owed_turn(stale) is None                    # what the watcher had read before
        assert len(_agents(agent)) == 1 and h.read_inflight(agent) is None
        assert any("moved on" in m for m in eng._test_logs)

    @pytest.mark.parametrize("ignored", [False, True])
    def test_closing_the_terminal_ends_the_agent_too(self, agent, ignored):
        code = ("import signal, sys; %s; sys.argv = ['tagteam', 'watch', '--mode', 'headless', '--interval', '1'];"
                "from tagteam.cli import main; sys.exit(main())"
                % ("signal.signal(signal.SIGHUP, signal.SIG_IGN)" if ignored else "0"))
        w = subprocess.Popen([sys.executable, "-c", code], cwd=agent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env={**os.environ, "PYTHONPATH": str(REPO), "TAGTEAM_NO_NOTIFY": "1"})
        try:
            assert _wait(lambda: _agents(agent) and (h.read_inflight(agent) or {}).get("pid"), 40)
            first = _agents(agent)[0]
            w.stdout.close()                                       # the terminal is gone: every print fails
            os.kill(w.pid, signal.SIGHUP)
            if ignored:
                time.sleep(1)
                assert w.poll() is None and procs.pid_alive(first)
                return
            os.kill(w.pid, signal.SIGHUP)                          # shell and terminal both send one
            w.wait(30)
            assert not procs.pid_alive(first) and h.read_inflight(agent) is None
        finally:
            w.kill(); w.wait()


# ---------------------------------------------------------------------------
class TestProbes:
    def test_the_same_process_is_the_same_under_every_setting(self, monkeypatch, sleeper):
        want = procs.start_id(sleeper.pid)
        assert want and procs._START_ID.match(want)
        for tz, loc in (("UTC", "C"), ("XXX0:01", "C"), ("America/Los_Angeles", "de_DE.UTF-8")):
            monkeypatch.setenv("TZ", tz); monkeypatch.setenv("LC_ALL", loc)
            assert procs.start_id(sleeper.pid) == want
        assert procs.same_process(want, procs.start_id(sleeper.pid)) is True

    @pytest.mark.parametrize("a,b,want", [
        ("utc:5:Wed Dec 30 12:00:00 2026", "utc:5:Wed Dec 30 12:00:00 2026", True),
        ("utc:5:Wed Dec 30 12:00:00 2026", "utc:5:Wed Dec 30 12:01:00 2026", False),
        ("ticks:01234567-89ab-cdef-0123-456789abcdef:5:77", "ticks:01234567-89ab-cdef-0123-456789abcdef:5:78", False), ("win:5:1", "win:5:1", True),
        ("ticks:01234567-89ab-cdef-0123-456789abcdef:5:77", "utc:5:Wed Dec 30 12:00:00 2026", None),
        (None, None, None), ("", "", None), ("5:Wed Dec 30", "5:Wed Dec 30", None), ("utc:5:", "utc:5:", None),
        ("ticks:01234567-89ab-cdef-0123-456789abcdef:5:", "ticks:01234567-89ab-cdef-0123-456789abcdef:5:", None), (None, "win:5:1", None), (7, 7, None),
        ("utc:6:Wed Dec 30 12:00:00 2026", "utc:5:Wed Dec 30 12:01:00 2026", None), ("win:6:1", "win:5:2", None),
        ("utc:5:bad", "utc:5:Wed Dec 30 12:00:00 2026", None), ("utc:5:Wed Feb 31 12:00:00 2026", "utc:5:Wed Dec 30 12:00:00 2026", None),
        ("utc:5:Wed Dec 30 25:00:00 2026", "utc:5:Wed Dec 30 12:00:00 2026", None), ("win:5:1\n", "win:5:2", None),
        ("ticks:ab-1:5:77", "ticks:01234567-89ab-cdef-0123-456789abcdef:5:77", None)])
    def test_only_well_formed_values_match_or_differ(self, a, b, want):
        assert procs.same_process(a, b) is want

    def test_a_failed_lookup_is_never_a_death(self, monkeypatch, sleeper):
        assert procs.probe(sleeper.pid) == procs.ALIVE and procs.probe(_dead()) == procs.DEAD
        assert procs.probe(None) == procs.probe(0) == procs.UNKNOWN
        if os.name != "nt":
            monkeypatch.setattr(procs, "_ps_field", lambda *a: None)
            assert procs.probe(sleeper.pid) == procs.UNKNOWN

    def test_windows_answers(self, monkeypatch):
        monkeypatch.setattr(procs.sys, "platform", "win32")
        got = {}
        monkeypatch.setattr(procs, "_run", lambda argv, env=None: got["out"])
        for out, want in ((None, "unknown"), ("", "unknown"), ('"codex.exe","42","Console","1","9 K"\n', "alive"),
                          ("INFO: No tasks are running which match the specified criteria.\n", "dead"),
                          ('"x.exe","421","Console","1","42 K"\n', "dead")):
            got["out"] = out
            assert procs.probe(42) == want, out
        monkeypatch.setattr(procs, "_win_query", lambda pid, prop: "638712345")
        assert procs.start_id(42) == "win:42:638712345"

    def test_linux_has_no_fallback(self, monkeypatch):
        monkeypatch.setattr(procs.sys, "platform", "linux")
        monkeypatch.setattr(procs, "_run", lambda *a, **k: "Wed Dec 30 12:00:00 2026")
        real = Path.read_text
        files = {"/proc/sys/kernel/random/boot_id": "01234567-89ab-cdef-0123-456789abcdef\n", "/proc/42/stat": "42 (a b) c) " + " ".join(["S"] + ["0"] * 18 + ["777", "1"])}

        def read(self, *a, **k):
            if str(self).startswith("/proc"):
                if str(self) not in files:
                    raise FileNotFoundError(self)
                return files[str(self)]
            return real(self, *a, **k)
        monkeypatch.setattr(Path, "read_text", read)
        assert procs.start_id(42) == "ticks:01234567-89ab-cdef-0123-456789abcdef:42:777"
        assert procs.start_id(43) is None


# ---------------------------------------------------------------------------
class TestWhoHolds:
    def test_every_row(self, sleeper):
        pid, start, ident = sleeper.pid, procs.start_id(sleeper.pid), procs.identity(sleeper.pid)
        other = start[:-4] + ("1999" if start.startswith("utc") else "0000")
        for m, want in [
            ({"kind": "gate", "pid": None}, "none"), ({"pid": None}, "none"), ({"pid": None, "spawning": False}, "none"),
            ({"pid": None, "spawning": True}, "unknown"), ({"pid": _dead(), "child_start": start}, "gone"),
            ({"pid": pid, "child_start": start}, "alive"), ({"pid": pid, "child_start": other}, "gone"),
            ({"pid": pid}, "unknown"), ({"pid": pid, "child_ident": ident}, "alive"),
            ({"pid": pid, "child_ident": f"{pid}:Wed Dec 30 12:00:00 1999"}, "unknown"),
        ]:
            m = {"kind": "cycle", **m}
            assert h.slot_agent_state(m)[0] == want, m
            held, why, orphan = h.slot_hold({**m, "watcher_pid": _dead()})
            assert held is (want in ("alive", "unknown")) and orphan == (want if held else None), m
            assert not held or "cancel-turn" in why
            assert h.slot_hold({**m, "watcher_pid": os.getpid(), "watcher_ident": procs.identity(os.getpid())})[::2] == (True, None)

    def test_damaged_evidence_holds(self, sleeper):
        pid, start = sleeper.pid, procs.start_id(sleeper.pid)
        for over in ({"child_start": f"utc:{pid}:bad"}, {"child_start": start.replace(f":{pid}:", f":{pid + 1}:")},
                     {"child_start": start[:start.rindex(":") + 1]}, {"child_start": 7}, {"pid": str(pid)}, {"pid": 0}, {"pid": True}):
            m = {"kind": "cycle", "pid": pid, "child_start": start, "abandoned": True, "watcher_pid": os.getpid(), **over}
            assert h.slot_hold(m)[::2] == (True, "unknown"), over

    def test_an_unverified_runner_does_not_vouch_for_its_agent(self, sleeper):
        me, child = os.getpid(), {"pid": sleeper.pid, "child_start": procs.start_id(sleeper.pid)}
        sure = {"watcher_pid": me, "watcher_start": procs.start_id(me)}
        for owner, agent, want in [
            (sure, child, None), (sure, {"spawning": True}, None),
            ({"watcher_pid": me}, child, "alive"), ({"watcher_pid": me}, {"pid": sleeper.pid}, "unknown"),
            ({"watcher_pid": me}, {"spawning": True}, "unknown"), ({}, child, "alive"),
            ({"watcher_pid": me}, {"pid": None}, None), ({"watcher_pid": me}, {"pid": None, "kind": "gate"}, None),
            ({"watcher_pid": me}, {"pid": _dead()}, None)]:
            assert h.slot_hold({"kind": "cycle", **owner, **agent})[::2] == (True, want), (owner, agent)

    @pytest.mark.parametrize("how", ["denied", "damaged", "a list"])
    def test_a_record_that_cannot_be_read_holds(self, project, monkeypatch, how):  # noqa: F811
        _write(project, watcher_pid=_dead(), pid=None)
        p, real = h.inflight_path(project), Path.read_text
        if how == "denied":
            def read(self, *a, **k):
                if self.name == p.name and self.exists():
                    raise PermissionError(13, "Permission denied")
                return real(self, *a, **k)
            monkeypatch.setattr(Path, "read_text", read)
        else:
            p.write_text("{" if how == "damaged" else "[]")
        before = p.read_bytes()
        st = h.slot_status(project)
        assert st["held"] and st["orphan"] == "unknown" and "cannot be read" in st["reason"]
        with pytest.raises(h.SlotBusy):
            _claim(project)
        f = capi.status_facts(project)
        assert f["inflight"]["liveness"] == "lost" and "cannot be read" in capi.headline(f)["text"]
        rc, out = _cancel(project)
        assert rc == 1 and "cannot be read" in out and "--clear-record" in out
        assert _cancel(project, "--expect", "A", "--clear-record")[0] == 1
        assert p.read_bytes() == before
        assert _cancel(project, "--expect", f["inflight"]["owner_token"], "--clear-record")[0] == 0 and not p.exists()
        assert h.slot_status(project)["held"] is False

    def test_markers_carry_both_kinds_of_identity(self, project):  # noqa: F811
        c = _claim(project)
        m = h.read_inflight(project)
        assert m["watcher_start"] == procs.start_id(os.getpid()) and m["watcher_ident"] and m["spawning"] is False
        h.agent_starting(c)
        assert h.read_inflight(project)["spawning"] is True and c.unsettled
        h.agent_started(c, os.getpid())
        m = h.read_inflight(project)
        assert (m["spawning"], m["child_start"]) == (False, procs.start_id(os.getpid())) and m["child_ident"]
        h.agent_settled(c)
        assert h.release_turn_slot(c) and h.read_inflight(project) is None


@posix
class TestNoHoleFromStartToEnd:
    def _run(self, root, c, argv=None, **kw):
        return h.run_process(argv or [sys.executable, "-c", "import time; time.sleep(60)"], "", root,
                             events_path=root / "e", log_path=root / "l", provider="codex", timeout_s=kw.pop("timeout_s", 30),
                             before_spawn=lambda: h.agent_starting(c), on_settled=lambda: h.agent_settled(c), **kw)

    @pytest.mark.parametrize("where", ["on_spawn", "threads"])
    def test_an_interrupt_before_the_wait_ends_the_agent(self, project, monkeypatch, where):  # noqa: F811
        c, pids = _claim(project), []

        def on_spawn(pid):
            pids.append(pid)
            if where == "on_spawn":
                raise KeyboardInterrupt
        if where == "threads":
            monkeypatch.setattr(h.threading.Thread, "start", lambda self: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            self._run(project, c, on_spawn=on_spawn)
        assert procs.probe(pids[0]) == procs.DEAD and not c.unsettled
        assert h.release_turn_slot(c)

    def test_an_interrupt_inside_popen_leaves_a_record_that_holds(self, project, monkeypatch):  # noqa: F811
        c, real, got = _claim(project), subprocess.Popen, []

        def popen(argv, **kw):
            if argv[:2] != [sys.executable, "-c"]:
                return real(argv, **kw)                             # the `ps` lookups
            got.append(real(argv, **kw))
            raise KeyboardInterrupt
        monkeypatch.setattr(h.subprocess, "Popen", popen)
        try:
            with pytest.raises(KeyboardInterrupt):
                self._run(project, c)
            assert not h.release_turn_slot(c)
            assert h.read_inflight(project)["abandoned"] is True
            st = h.slot_status(project)                             # and its runner, this process, lives on
            assert st["held"] and st["orphan"] == "unknown"
            rc, out = _cancel(project)
            assert rc == 1 and "--clear-record" in out and h.read_inflight(project)
            assert _cancel(project, "--clear-record")[0] == 0 and h.read_inflight(project) is None
        finally:
            for p in got:
                procs.kill_tree(p.pid); p.wait()

    def test_a_failed_start_frees_the_slot(self, project):  # noqa: F811
        c = _claim(project)
        with pytest.raises(h.SpawnError):
            self._run(project, c, argv=[str(project / "nope")])
        assert not c.unsettled and h.release_turn_slot(c)

    def test_no_start_when_it_cannot_be_recorded(self, project, monkeypatch):  # noqa: F811
        c = _claim(project)
        monkeypatch.setattr(h, "_write_marker", lambda *a: (_ for _ in ()).throw(OSError("full")))
        with patch.object(h.subprocess, "Popen") as popen, pytest.raises(h.SpawnError):
            self._run(project, c)
        popen.assert_not_called()

    def test_a_pid_that_could_not_be_written(self, project, monkeypatch):  # noqa: F811
        c, real = _claim(project), h._write_marker

        def on_spawn(pid):
            monkeypatch.setattr(h, "_write_marker", lambda *a: (_ for _ in ()).throw(OSError("full")))
            assert h.agent_started(c, pid) is False
            monkeypatch.setattr(h, "_write_marker", real)
            m = dict(h.read_inflight(project), watcher_pid=_dead())
            assert h.slot_hold(m)[2] == "unknown"                   # had the runner died here
        assert self._run(project, c, argv=[sys.executable, "-c", ""], on_spawn=on_spawn).exit_code == 0
        assert h.release_turn_slot(c) and h.read_inflight(project) is None

    def test_an_agent_that_survives_its_timeout_keeps_the_slot(self, project, monkeypatch):  # noqa: F811
        c, pids = _claim(project), []
        with monkeypatch.context() as m:
            m.setattr(h, "_kill_tree", lambda proc: None)
            self._run(project, c, timeout_s=0.2, on_spawn=lambda p: (pids.append(p), h.agent_started(c, p)))
        assert c.unsettled and not h.release_turn_slot(c)
        assert h.slot_status(project)["orphan"] == "alive"
        assert _cancel(project)[0] == 0 or not procs.pid_alive(pids[0])

    def test_a_panel_stops_at_a_lens_it_cannot_end(self, project, fake_path, monkeypatch):  # noqa: F811
        from tagteam import panel
        from tests import test_panel as tp
        tp._enable(project); tp._open_impl(project)
        ran = []

        def lens(spec, lens, i, sub, *, slot, **k):
            ran.append(lens.name)
            slot.unsettled = True
            return panel.LensResult(lens.name, "failed", "timeout after 1 min")
        monkeypatch.setattr(panel, "run_lens", lens)
        before = read_state(str(project))["seq"]
        res = panel.run_panel(str(project), kind="auto", spec=panel.load_spec(str(project)), state=read_state(str(project)))
        assert len(ran) == 1 and res.status == "error" and not res.dispatch and ran[0] in res.reason
        assert read_state(str(project))["seq"] == before and h.read_inflight(project)["abandoned"] is True


# ---------------------------------------------------------------------------
class TestCancelTurn:
    def test_a_record_that_changed_hands_is_left_alone(self, project, sleeper):  # noqa: F811
        a = _write(project, watcher_pid=_dead(), pid=None)
        b = _write(project, owner_token="B", watcher_pid=_dead(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
        for clear in (False, True):
            ok, why = controls.end_leftover(project, a, by="g", clear=clear)
            assert not ok and "another turn" in why
        for op in ([], ["--clear-record"]):
            rc, out = _cancel(project, "--expect", "A", *op)
            assert rc == 1 and "another turn" in out
        assert h.read_inflight(project) == b and sleeper.poll() is None and h.read_pause(project) is None

    def test_clear_never_signals(self, project, sleeper):  # noqa: F811
        m = _write(project, watcher_pid=_dead(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
        rc, out = _cancel(project, "--clear-record")
        assert rc == 1 and "still working" in out and h.read_inflight(project) == m
        _write(project, watcher_pid=_dead(), pid=sleeper.pid)       # cannot be verified: the arbiter's word
        rc, out = _cancel(project)
        assert rc == 1 and f"ps -p {sleeper.pid}" in out and h.read_inflight(project)
        assert _cancel(project, "--clear-record")[0] == 0 and h.read_inflight(project) is None
        assert sleeper.poll() is None

    def test_an_unverified_runner_is_not_signalled_and_the_way_out_is_named(self, project, sleeper):  # noqa: F811
        m = _write(project, watcher_pid=os.getpid(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
        for op in ([], ["--clear-record"]):
            rc, out = _cancel(project, *op)
            assert rc == 1 and h.read_inflight(project) == m and sleeper.poll() is None
        assert f"pid {sleeper.pid} ends" in out and "stop it yourself" in out
        sleeper.kill(); sleeper.wait()
        assert _cancel(project, "--clear-record")[0] == 0 and h.read_inflight(project) is None

    def test_a_live_runner_keeps_its_record(self, project):  # noqa: F811
        c = _claim(project)
        for op in ([], ["--clear-record"]):
            rc, _ = _cancel(project, *op)
            assert rc == 1 and h.read_inflight(project)
        h.release_turn_slot(c)

    def test_nothing_is_stopped_when_it_cannot_pause(self, project, sleeper, monkeypatch):  # noqa: F811
        m = _write(project, watcher_pid=_dead(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
        monkeypatch.setattr(h, "write_pause", lambda *a: (_ for _ in ()).throw(OSError("full")))
        rc, out = _cancel(project)
        assert rc == 1 and "could not pause" in out and sleeper.poll() is None and h.read_inflight(project) == m

    def test_not_confirmed_gone_keeps_record_and_pause(self, project, sleeper, monkeypatch):  # noqa: F811
        m = _write(project, watcher_pid=_dead(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
        monkeypatch.setattr(h, "kill_pid_tree", lambda pid: True)
        monkeypatch.setattr(controls, "STOP_WAIT_S", 0.2)
        rc, out = _cancel(project)
        assert rc == 1 and "not confirmed gone" in out and h.read_inflight(project) == m and h.read_pause(project)

    @posix
    def test_a_pid_that_leads_no_group_is_not_ours(self, project):  # noqa: F811
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            time.sleep(0.1)
            _write(project, watcher_pid=_dead(), pid=p.pid, child_start=procs.start_id(p.pid))
            rc, out = _cancel(project)
            assert rc == 1 and "process group" in out and p.poll() is None and h.read_pause(project) is None
        finally:
            p.kill(); p.wait()

    def test_the_chat_follows_the_same_rules(self, project, sleeper):  # noqa: F811
        _write(project, kind="conversation", conversation_id="c1", turn_n=1, watcher_pid=_dead(), pid=sleeper.pid,
               child_start=procs.start_id(sleeper.pid))
        assert lc.cancel(project, "c1", expect="B") == (False, controls.OTHER_TURN) and sleeper.poll() is None
        ok, why = lc.cancel(project, "c1", expect="A")
        assert ok == (os.name != "nt" or sleeper.poll() is not None), why


class TestAfterTheClaim:
    def test_a_pause_that_arrives_late_starts_nothing_and_stays_owed(self, project, fake_path, monkeypatch):  # noqa: F811
        _init_cycle(project)
        eng, real = _engine(project), h.claim_turn_slot

        def claim(*a, **k):
            c = real(*a, **k)
            h.write_pause(project, {"reason": "hold", "by": "greg"})
            return c
        monkeypatch.setattr(h, "claim_turn_slot", claim)
        with patch.object(h, "run_process") as run:
            assert eng.run_owed_turn(read_state(str(project))) is None
        run.assert_not_called()
        assert h.read_inflight(project) is None and eng.slot_busy
        monkeypatch.setattr(h, "claim_turn_slot", real)
        from tests.test_controls import TestWatcherPauseAllModes as T  # the processor of the pause tests
        p = T()._proc("headless", project)
        p.engine, p.last_processed_seq = eng, read_state(str(project))["seq"]
        with patch.object(eng, "run_owed_turn") as again:
            p.tick(read_state(str(project)))
            again.assert_not_called()
            h.clear_pause(project)
            p.tick(read_state(str(project))); p.tick(read_state(str(project)))
            assert again.call_count == 1


# ---------------------------------------------------------------------------
class TestTerminalWatchers:
    def _proc(self, root, mode="iterm2"):
        from tests.test_controls import TestWatcherPauseAllModes as T
        p = T()._proc(mode, root)
        p.last_processed_seq = 0
        return p

    @pytest.mark.parametrize("status", ["ready", "done"])
    @pytest.mark.parametrize("known", [True, False, "runner unknown", "unreadable"])
    def test_holds_then_hands_over_once(self, project, sleeper, status, known):  # noqa: F811
        _init_cycle(project)
        if status == "done":
            st = read_state(str(project)); st.update(status="done", result="approved", turn=None)
            write_state(st, str(project))
        _write(project, watcher_pid=os.getpid() if known == "runner unknown" else _dead(), pid=sleeper.pid,
               child_start=procs.start_id(sleeper.pid) if known else None)
        if known == "unreadable":
            h.inflight_path(project).write_text("{")
        p = self._proc(project)
        with patch("tagteam.watcher.send_iterm_command", return_value=True) as send, patch("tagteam.watcher.notify_macos") as note:
            for _ in range(3):
                p.tick(read_state(str(project)))
            send.assert_not_called()
            assert sum("cancel-turn" in str(c) for c in note.call_args_list) == 1
            sleeper.kill(); sleeper.wait()
            if known == "unreadable":
                assert _cancel(project, "--clear-record")[0] == 0
            p.tick(read_state(str(project))); p.tick(read_state(str(project)))
            assert send.call_count == 1
            assert ("implement it now" in send.call_args[0][1]) == (status == "done")

    def test_a_verdict_that_arrives_meanwhile_replaces_the_old_command(self, project, sleeper):  # noqa: F811
        _init_cycle(project)
        old = read_state(str(project))
        _write(project, watcher_pid=_dead(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
        p = self._proc(project)
        with patch("tagteam.watcher.send_iterm_command", return_value=True) as send, patch("tagteam.watcher.notify_macos"):
            p.tick(old)
            from tagteam import cycle
            cycle.add_round("feat-x", "plan", "reviewer", "REQUEST_CHANGES", 1, "fix", str(project), updated_by="Codex")
            sleeper.kill(); sleeper.wait()
            p.tick(old)                                            # read before the verdict
            send.assert_not_called()
            p.tick(read_state(str(project)))
            assert send.call_count == 1 and send.call_args[0][0] == "ls"

    @pytest.mark.parametrize("record", ["gone", "stale", "never seen"])
    def test_an_approval_under_a_new_seq_waits_for_the_resume(self, project, sleeper, record):  # noqa: F811
        """It approved before it was stopped, between two ticks of the watcher."""
        _init_cycle(project)
        p = self._proc(project)
        with patch("tagteam.watcher.send_iterm_command", return_value=True) as send, patch("tagteam.watcher.notify_macos"):
            if record != "never seen":
                _write(project, watcher_pid=_dead(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
                p.tick(read_state(str(project)))
            h.write_pause(project, {"reason": "leftover turn stopped by greg"})
            from tagteam import cycle
            cycle.add_round("feat-x", "plan", "reviewer", "APPROVE", 1, "ok", str(project), updated_by="Codex")
            sleeper.kill(); sleeper.wait()
            if record == "gone":
                h.inflight_path(project).unlink()
            for _ in range(3):
                p.tick(read_state(str(project)))
            send.assert_not_called()
            h.clear_pause(project)
            for _ in range(3):
                p.tick(read_state(str(project)))
            assert send.call_count == 1 and "implement it now" in send.call_args[0][1]

    def test_a_held_approval_does_not_slip_past_the_pause(self, project, sleeper):  # noqa: F811
        _init_cycle(project)
        st = read_state(str(project)); st.update(status="done", result="approved", turn=None)
        write_state(st, str(project))
        _write(project, watcher_pid=_dead(), pid=sleeper.pid, child_start=procs.start_id(sleeper.pid))
        p = self._proc(project)
        with patch("tagteam.watcher.send_iterm_command", return_value=True) as send, patch("tagteam.watcher.notify_macos"):
            p.tick(read_state(str(project)))
            h.write_pause(project, {"reason": "stopped"})
            sleeper.kill(); sleeper.wait()
            p.tick(read_state(str(project)))
            send.assert_not_called()
            h.clear_pause(project)
            p.tick(read_state(str(project))); p.tick(read_state(str(project)))
            assert send.call_count == 1


# ---------------------------------------------------------------------------
class TestCockpit:
    def test_facts_and_headline(self, project, sleeper):  # noqa: F811
        start = procs.start_id(sleeper.pid)
        for over, orphan, words in (({"child_start": start}, "alive", "is still working"), ({}, "unknown", "may still be working"),
                                    ({"pid": None}, None, "is gone")):
            _write(project, **{"agent": "Codex", "watcher_pid": _dead(), "pid": sleeper.pid, **over})
            f = capi.status_facts(project)
            assert (f["inflight"]["liveness"], f["inflight"]["orphan"]) == ("lost", orphan)
            assert capi.headline(f)["text"].endswith(words)

    def test_start_says_what_to_do(self, tmp_path, sleeper, fake_path):  # noqa: F811
        from tagteam import launch as L
        from tagteam.config import read_config
        from tests.test_roadmap_board import GRAPH, _proj
        p = _proj(tmp_path, roadmap=GRAPH)
        _write(p, watcher_pid=_dead(), pid=sleeper.pid)
        code, body = L.launch(p, intent=L.launch_intent(p, phase="a"), config=read_config(p / "tagteam.yaml"),
                              by="t", send=lambda: pytest.fail("must not send"))
        assert code == 409 and "cancel-turn" in body["error"], body

    def test_a_preview_cancels_nothing(self, project, sleeper):  # noqa: F811
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        from tagteam import server
        row = lc.new_conversation(project, provider="claude")
        m = _write(project, kind="conversation", conversation_id=row["id"], turn_n=1, watcher_pid=_dead(), pid=sleeper.pid,
                   child_start=procs.start_id(sleeper.pid))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(str(project), mode="cockpit", token="T"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def post(path, body):
            u = f"http://127.0.0.1:{srv.server_port}"
            q = urllib.request.Request(u + path, json.dumps(body).encode(), {"Content-Type": "application/json", "Origin": u,
                                                                                      "X-Tagteam-Token": "T"})
            try:
                with urllib.request.urlopen(q) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            chat = f"/api/lead/{row['id']}/cancel"
            for path in (chat, "/api/cancel-turn"):
                code, r = post(path, {"expect": "A", "op": "stop", "dry_run": True})
                assert code == 200 and "--expect A" in r["cli"]
                code, r = post(path, {})
                assert code == 400 and "reload" in r["message"]
                assert post(path, {"expect": "B", "op": "stop"})[0] == 409
            assert sleeper.poll() is None and h.read_inflight(project) == m
        finally:
            srv.shutdown(); srv.server_close()

    @pytest.mark.parametrize("orphan,button,op", [("alive", "Stop the agent", "stop"), ("unknown", "Clear the record", "clear"),
                                                  (None, "Clear the record", "clear")])
    def test_the_dialog_keeps_the_turn_it_was_opened_for(self, page, orphan, button, op):  # noqa: F811
        setup = ("NETWORK['/api/now'].inflight = { kind: 'cycle', role: 'reviewer', agent: 'Codex', stem: 's1', liveness: 'lost', orphan: "
                 + json.dumps(orphan) + ", owner_token: 'A', started_at: '2026-12-30T12:00:00+00:00' };"
                 "NETWORK['/api/now'].headline = { state: 'turn-lost', tone: 'danger', text: 'lost', role: 'reviewer' };")
        r = page("""
          function btn(t) { return [].filter.call(document.querySelectorAll('button'), function (b) { return b.textContent === t && b.offsetParent; })[0]; }
          RESULT.offered = !!btn(%s); btn(%s).click(); await wait();
          NETWORK['/api/now'].inflight.owner_token = 'B'; NETWORK['/api/now'].inflight.stem = 's2'; refresh(); await wait(400);
          $('confirm-ok').click(); await wait();
          RESULT.posts = POSTS.filter(function (p) { return p.path === '/api/cancel-turn'; }).map(function (p) { return p.body; });
        """ % (json.dumps(button), json.dumps(button)), setup)
        assert r["offered"] and r["posts"] == [{"expect": "A", "op": op, "dry_run": True}, {"expect": "A", "op": op}]

    def test_an_unreadable_record_can_be_cleared_from_the_page(self, page):  # noqa: F811
        setup = ("NETWORK['/api/now'].inflight = { unreadable: 'Permission denied', stem: 'inflight.json', liveness: 'lost',"
                 " orphan: 'unknown', owner_token: 'unreadable-1', age_s: null, pid_alive: null };"
                 "NETWORK['/api/now'].headline = { state: 'turn-lost', tone: 'danger', text: 'The record cannot be read', role: null };")
        r = page("""
          var b = [].filter.call(document.querySelectorAll('button'), function (b) { return b.textContent === 'Clear the record' && b.offsetParent; })[0];
          RESULT.text = b.closest('.card').textContent; b.click(); await wait(); $('confirm-ok').click(); await wait();
          RESULT.posts = POSTS.filter(function (p) { return p.path === '/api/cancel-turn' && !p.body.dry_run; }).map(function (p) { return p.body; });
        """, setup)
        assert "Permission denied" in r["text"] and "clearing stops nothing" in r["text"] and "undefined" not in r["text"]
        assert r["posts"] == [{"expect": "unreadable-1", "op": "clear"}]
