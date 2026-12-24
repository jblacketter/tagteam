"""Phase 43 tests: the cockpit's activity read model (`activity_payload`,
`normalize_outcome`, `last_turn`, `launch_view`), the `now_payload` keys
(`turn_kind` / `launch` / `last_turn`), the SSE signature's new sources
(conversation turns, launches, in-flight log growth), `tail_payload(stem=)`,
the `/api/activity` + turn-log SSE endpoints, and the source guards on the
shipped cockpit (no innerHTML in the Cycle/Activity block, the ids the page
needs, the tail drawer gone, exactly seven outcomes)."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tagteam import cockpit_api as capi
from tagteam import db, headless as h, launch as L, lead_chat as lc, procs
from tagteam import state as state_mod

from tests.test_headless import project, fake_path, _init_cycle  # noqa: F401
from tests.test_lead_chat import fake_path as chat_fake_path  # noqa: F401  (chat-mode fake agents)
from tests.test_server_cockpit import Served, SSEReader

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "tagteam" / "data" / "web"


def _iso(delta_s: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


def _conn(project: Path):
    return db.connect(project_dir=str(project))


_SEQ = {"n": 0}


def _seed_usage(project: Path, **over) -> int:
    _SEQ["n"] += 1
    fields = dict(ts=_iso(-60), phase="feat-x", type="plan", round=1, role="lead", agent="Claude",
                  provider="claude", status="ok", duration_ms=1500,
                  log_path=str(h.turns_dir(project) / f"feat-x_plan_r1_lead_x{_SEQ['n']}.log"))
    fields.update(over)
    conn = _conn(project)
    try:
        return db.add_usage(conn, **fields)
    finally:
        conn.close()


def _seed_conversation_turn(project: Path, *, status="ok", error=None, text="hello",
                            ts=None, finished=None) -> tuple[str, int]:
    cid = lc.new_conversation(project, provider="claude")["id"]
    conn = _conn(project)
    try:
        t = db.add_conversation_turn(conn, conversation_id=cid, ts=ts or _iso(-30), user_text=text,
                                     owner_pid=os.getpid(), owner_ident=procs.identity(os.getpid()),
                                     log_path=str(project / ".tagteam" / "conversations" / cid / "1.log"))
        if status != "running":
            db.finish_conversation_turn(conn, cid, t["n"], status=status, ts=finished or _iso(-20), error=error)
    finally:
        conn.close()
    return cid, t["n"]


def _seed_gate(project: Path, *, status="pass", stem="feat-x_plan_r1_gate_x") -> int:
    conn = _conn(project)
    try:
        claimed = db.claim_gate(conn, ts=_iso(-50), phase="feat-x", cycle_type="impl", round_=1,
                                submission_seq=1, event_key="k1", kind="auto",
                                runner_pid=os.getpid(), runner_ident=procs.identity(os.getpid()))
        gid = claimed[0]
        if status != "running":
            db.finish_gate(conn, gid, status=status, ts=_iso(-40), duration_s=9.5, stem=stem, reason="tests ok")
        else:
            db.update_gate(conn, gid, ts=_iso(-49), stem=stem)
        return gid
    finally:
        conn.close()


def _seed_panel(project: Path, *, status="merged", stem="feat-x_plan_r1_panel_x") -> int:
    conn = _conn(project)
    try:
        claimed = db.claim_panel(conn, ts=_iso(-45), phase="feat-x", cycle_type="plan", round_=1,
                                 submission_seq=1, event_key="p1", kind="auto",
                                 runner_pid=os.getpid(), runner_ident=procs.identity(os.getpid()))
        pid = claimed[0]
        if status != "running":
            db.finish_panel(conn, pid, status=status, ts=_iso(-35), duration_s=20.0, stem=stem,
                            decision="APPROVE")
        return pid
    finally:
        conn.close()


def _seed_launch(project: Path, *, status="pending", intent=None, cid=None, turn_n=None,
                 created=None, finished=None, error=None, key=None) -> str:
    intent = intent or {"phase": "gamma-work", "type": "plan", "command": "/handoff start gamma-work",
                        "observed": {"seq": None, "phase": None, "type": None, "round": None, "state": None}}
    key = key or L.launch_key(intent)
    conn = _conn(project)
    try:
        db.claim_launch(conn, key=key, ts=created or _iso(-10), intent_json=json.dumps(intent),
                        owner_pid=os.getpid(), owner_ident=procs.identity(os.getpid()))
        fields = {"status": status}
        if cid is not None:
            fields.update(conversation_id=cid, turn_n=turn_n)
        if finished:
            fields["finished_at"] = finished
        if error:
            fields["error"] = error
        db.update_launch(conn, key, ts=_iso(-9), **fields)
    finally:
        conn.close()
    return key


def _marker(project: Path, **over) -> dict:
    m = {"kind": "cycle", "role": "reviewer", "agent": "Codex", "provider": "codex",
         "phase": "feat-x", "type": "plan", "round": 2, "stem": "feat-x_plan_r2_reviewer_now",
         "log_path": str(h.turns_dir(project) / "feat-x_plan_r2_reviewer_now.log"),
         "events_path": str(h.turns_dir(project) / "feat-x_plan_r2_reviewer_now.events.jsonl"),
         "started_at": _iso(-5), "pid": os.getpid(), "watcher_pid": os.getpid(), "owner_token": "t"}
    m.update(over)
    h.turns_dir(project).mkdir(parents=True, exist_ok=True)
    h.inflight_path(project).write_text(json.dumps(m))
    return m


# ---------------------------------------------------------------------------
# outcome vocabulary
# ---------------------------------------------------------------------------

class TestOutcomes:
    def test_vocabulary_is_exactly_seven(self):
        assert capi.OUTCOMES == ("running", "finished", "cancelled", "failed", "timed_out",
                                 "process_gone", "orphaned")

    @pytest.mark.parametrize("raw,expect", [
        ("ok", "finished"), ("running", "running"), ("cancelled", "cancelled"),
        ("timeout", "timed_out"), ("nonzero_exit", "failed"), ("no_round", "failed"),
        ("spawn_failed", "failed"), ("failed", "failed"), ("error", "failed"),
        ("pass", "finished"), ("bounce", "finished"), ("merged", "finished"), ("fallback", "finished"),
        ("superseded", "finished"), ("abandoned", "orphaned"), ("pending", "running"),
        ("succeeded", "finished"), ("partial", "finished"), ("something-new", "failed"), (None, "failed"),
    ])
    def test_normalize_table(self, raw, expect):
        assert capi.normalize_outcome(raw) == expect

    def test_normalize_liveness_and_orphan_error(self):
        assert capi.normalize_outcome("running", pid_alive=False) == "process_gone"
        assert capi.normalize_outcome("running", pid_alive=True) == "running"
        assert capi.normalize_outcome("failed", error="orphaned at t (owner process gone)") == "orphaned"
        assert capi.normalize_outcome("failed", error="aborted before running: x") == "failed"


# ---------------------------------------------------------------------------
# activity_payload
# ---------------------------------------------------------------------------

class TestActivity:
    def test_empty_project(self, project):
        a = capi.activity_payload(project)
        assert a == {"items": [], "truncated": False, "limit": capi.ACTIVITY_DEFAULT_LIMIT}

    def test_every_source_is_represented_and_normalised(self, project):
        _seed_usage(project, log_path=str(h.turns_dir(project) / "feat-x_plan_r1_lead_x.log"))   # cycle turn, finished
        _seed_usage(project, ts=_iso(-55), role="reviewer", agent="Codex", status="timeout",
                    log_path=str(h.turns_dir(project) / "feat-x_plan_r1_reviewer_y.log"))
        _seed_usage(project, ts=_iso(-54), role="reviewer", agent="Codex", status="ok", kind="panel:scope",
                    log_path=str(h.turns_dir(project) / "feat-x_plan_r1_reviewer_lens.log"))
        _seed_usage(project, ts=_iso(-53), role="briefer", agent="briefer", status="ok", kind="briefer")
        _seed_usage(project, ts=_iso(-52), role="lead", status="ok", kind="conversation")   # skipped (conversation_turns is the source)
        cid, n = _seed_conversation_turn(project, status="ok", text="brainstorm the plan\nmore")
        _seed_conversation_turn(project, status="failed", error="orphaned at t (owner process gone)", ts=_iso(-25))
        _seed_gate(project, status="bounce")
        _seed_panel(project, status="merged")
        _seed_launch(project, status="failed", error="lead turn failed: boom", finished=_iso(-8))
        a = capi.activity_payload(project)
        items = a["items"]
        by_kind = {}
        for it in items:
            by_kind.setdefault(it["kind"], []).append(it)
        assert set(by_kind) == {"cycle", "panel_lens", "briefer", "conversation", "gate", "panel", "launch"}
        assert not any(it["source"] == "usage" and it["raw_status"] == "ok" and it["kind"] == "conversation" for it in items)
        cyc = sorted(by_kind["cycle"], key=lambda i: i["role"])
        assert [c["status"] for c in cyc] == ["finished", "timed_out"]
        assert cyc[0]["ref"] == {"log": "feat-x_plan_r1_lead_x"} and cyc[0]["stem"] == "feat-x_plan_r1_lead_x"
        assert cyc[0]["id"] == "turn:feat-x_plan_r1_lead_x" and by_kind["gate"][0]["id"] == "turn:feat-x_plan_r1_gate_x"
        assert cyc[0]["duration_ms"] == 1500 and cyc[0]["started_at"] < cyc[0]["ended_at"]
        assert by_kind["panel_lens"][0]["detail"] == "scope"
        assert by_kind["briefer"][0]["role"] == "briefer"
        convs = sorted(by_kind["conversation"], key=lambda i: i["status"])
        assert [c["status"] for c in convs] == ["finished", "orphaned"]
        ok = [c for c in convs if c["status"] == "finished"][0]
        assert ok["ref"] == {"conversation": cid, "turn": n} and ok["detail"] == "brainstorm the plan"
        assert by_kind["gate"][0]["status"] == "finished" and by_kind["gate"][0]["raw_status"] == "bounce"
        assert by_kind["gate"][0]["detail"].startswith("bounce") and by_kind["gate"][0]["duration_ms"] == 9500
        assert by_kind["panel"][0]["status"] == "finished" and "APPROVE" in by_kind["panel"][0]["detail"]
        assert by_kind["launch"][0]["status"] == "failed" and "/handoff start gamma-work" in by_kind["launch"][0]["detail"]
        # every item has the documented shape and a vocabulary status
        for it in items:
            assert set(it) >= {"id", "source", "kind", "role", "agent", "phase", "type", "round", "status",
                               "raw_status", "started_at", "ended_at", "duration_ms", "log_path", "stem",
                               "detail", "ref", "pid_alive", "age_s"}
            assert it["status"] in capi.OUTCOMES
        # newest first
        starts = [it["started_at"] or "" for it in items]
        assert starts == sorted(starts, reverse=True)
        assert len({it["id"] for it in items}) == len(items)

    def test_succeeded_launches_are_not_activity(self, project):
        _seed_launch(project, status="succeeded", finished=_iso(-1))
        assert capi.activity_payload(project)["items"] == []

    def test_a_launch_that_reached_its_turn_is_that_conversation_row(self, project):
        cid, n = _seed_conversation_turn(project, status="running", text="/handoff start gamma-work")
        _seed_launch(project, status="pending", cid=cid, turn_n=n)
        items = capi.activity_payload(project)["items"]
        assert [i["kind"] for i in items] == ["conversation"]
        # a launch that never got a turn stays visible (it is the only record of the attempt)
        _seed_launch(project, status="failed", error="orphaned: the launching process died", finished=_iso(-1),
                     key="other-key")
        kinds = sorted(i["kind"] for i in capi.activity_payload(project)["items"])
        assert kinds == ["conversation", "launch"]

    def test_inflight_marker_becomes_running_row_or_marks_the_matching_row(self, project):
        _seed_usage(project)
        _marker(project)                                        # a reviewer cycle turn, live pid
        a = capi.activity_payload(project)
        top = a["items"][0]
        assert top["source"] == "inflight" and top["status"] == "running" and top["kind"] == "cycle"
        assert top["role"] == "reviewer" and top["agent"] == "Codex" and top["round"] == 2
        assert top["ref"] == {"log": "feat-x_plan_r2_reviewer_now"} and top["pid_alive"] is True
        assert top["id"] == "turn:feat-x_plan_r2_reviewer_now"
        # dead pid → process_gone (never "running" by inference)
        _marker(project, pid=999999)
        assert capi.activity_payload(project)["items"][0]["status"] == "process_gone"
        # claimed-not-spawned (pid None) is running, not gone
        _marker(project, pid=None)
        assert capi.activity_payload(project)["items"][0]["status"] == "running"
        # a running gate row with the same stem is marked, not duplicated
        h.inflight_path(project).unlink()
        _seed_gate(project, status="running", stem="gate-stem-1")
        _marker(project, kind="gate", role="gatekeeper", agent="gate", stem="gate-stem-1", round=1)
        items = capi.activity_payload(project)["items"]
        gates = [i for i in items if i["kind"] == "gate"]
        assert len(gates) == 1 and gates[0]["status"] == "running" and gates[0]["source"] == "gate"
        assert not any(i["source"] == "inflight" for i in items)
        # a running conversation turn is marked through its conversation ref
        h.inflight_path(project).unlink()
        cid, n = _seed_conversation_turn(project, status="running")
        _marker(project, kind="conversation", role="lead", agent="Claude", stem="conv-stem",
                conversation_id=cid, turn_n=n, round=None)
        items = capi.activity_payload(project)["items"]
        convs = [i for i in items if i["kind"] == "conversation"]
        assert len(convs) == 1 and convs[0]["status"] == "running" and convs[0]["source"] == "conversation"
        assert convs[0]["pid_alive"] is True and items[0] is convs[0]     # running rows sort first
        # once the engine records a stem-bearing turn, the SAME id carries the outcome (one row, patched)
        h.inflight_path(project).unlink()
        _marker(project)
        assert capi.activity_payload(project)["items"][0]["id"] == "turn:feat-x_plan_r2_reviewer_now"
        _seed_usage(project, ts=_iso(), role="reviewer", agent="Codex", round=2, status="ok",
                    log_path=str(h.turns_dir(project) / "feat-x_plan_r2_reviewer_now.log"))
        same = [i for i in capi.activity_payload(project)["items"] if i["id"] == "turn:feat-x_plan_r2_reviewer_now"]
        assert len(same) == 1 and same[0]["status"] == "finished" and same[0]["source"] == "usage"   # a lingering marker: the record wins
        h.inflight_path(project).unlink()
        same = [i for i in capi.activity_payload(project)["items"] if i["id"] == "turn:feat-x_plan_r2_reviewer_now"]
        assert len(same) == 1 and same[0]["status"] == "finished"

    def test_cap_and_truncated(self, project):
        for i in range(12):
            _seed_usage(project, ts=_iso(-100 + i))
        a = capi.activity_payload(project, limit=5)
        assert len(a["items"]) == 5 and a["truncated"] is True and a["limit"] == 5
        assert capi.activity_payload(project, limit=10 ** 9)["limit"] == capi.ACTIVITY_MAX_LIMIT
        assert capi.activity_payload(project, limit="x")["limit"] == capi.ACTIVITY_DEFAULT_LIMIT

    def test_last_turn_skips_running_and_launches(self, project):
        assert capi.last_turn([]) is None
        _seed_launch(project, status="failed", error="x", finished=_iso(-1))
        _seed_usage(project, ts=_iso(-3), status="cancelled")
        _seed_usage(project, ts=_iso(-30), status="ok")
        _marker(project)
        items = capi.activity_payload(project)["items"]
        lt = capi.last_turn(items)
        assert lt["kind"] == "cycle" and lt["status"] == "cancelled"


# ---------------------------------------------------------------------------
# now_payload keys + launch_view
# ---------------------------------------------------------------------------

class TestNowKeys:
    def test_now_carries_turn_kind_launch_last_turn(self, project):
        n = capi.now_payload(project)
        assert n["turn_kind"] is None and n["launch"] is None and n["last_turn"] is None
        _seed_usage(project, status="ok")
        _marker(project, kind="conversation", role="lead", agent="Claude")
        n = capi.now_payload(project)
        assert n["turn_kind"] == "conversation"
        assert n["last_turn"]["kind"] == "cycle" and n["last_turn"]["status"] == "finished"
        # a legacy marker without `kind` is a cycle turn
        _marker(project, kind=None)
        m = h.read_inflight(project); m.pop("kind"); h.inflight_path(project).write_text(json.dumps(m))
        assert capi.now_payload(project)["turn_kind"] == "cycle"

    def test_launch_view_pending_follows_the_turn(self, project):
        (project / "docs").mkdir(exist_ok=True)
        (project / "docs" / "roadmap.md").write_text("# R\n### Phase 1: Gamma Work\n- **Status:** Not started\n")
        it = L.launch_intent(project)
        assert it["command"] == "/handoff start gamma-work"
        cid, n = _seed_conversation_turn(project, status="running", text=it["command"])
        _seed_launch(project, status="pending", intent=it, cid=cid, turn_n=n)
        lv = capi.launch_view(project)
        assert lv["status"] == "pending" and lv["command"] == it["command"] and lv["conversation_id"] == cid
        assert lv["phase"] == "gamma-work" and lv["age_s"] is not None
        # the turn fails → the launch is failed (with the turn's error), for the current intent
        conn = _conn(project)
        try:
            db.finish_conversation_turn(conn, cid, n, status="failed", ts=_iso(), error="boom")
        finally:
            conn.close()
        lv = capi.launch_view(project)
        assert lv["status"] == "failed" and "lead turn failed: boom" in lv["error"]
        # the turn succeeds → nothing to acknowledge
        conn = _conn(project)
        try:
            conn.execute("UPDATE conversation_turns SET status='ok', error=NULL"); conn.commit()
        finally:
            conn.close()
        assert capi.launch_view(project) is None

    def test_launch_view_failed_only_recent_and_for_current_intent(self, project):
        (project / "docs").mkdir(exist_ok=True)
        (project / "docs" / "roadmap.md").write_text("# R\n### Phase 1: Gamma Work\n- **Status:** Not started\n")
        it = L.launch_intent(project)
        _seed_launch(project, status="failed", intent=it, error="lead turn cancelled", finished=_iso(-100))
        assert capi.launch_view(project)["status"] == "failed"
        # stale (>24h) → hidden
        conn = _conn(project)
        try:
            conn.execute("UPDATE launches SET finished_at=?, updated_at=?, created_at=?",
                         (_iso(-90000), _iso(-90000), _iso(-90000))); conn.commit()
        finally:
            conn.close()
        assert capi.launch_view(project) is None
        # a failed launch for a DIFFERENT intent (state moved on) → hidden
        other = dict(it, command="/handoff start other", observed=dict(it["observed"], seq=99))
        _seed_launch(project, status="failed", intent=other, error="x", finished=_iso(-5))
        assert capi.launch_view(project) is None

    def test_launch_view_orphaned_pending_row(self, project):
        (project / "docs").mkdir(exist_ok=True)
        (project / "docs" / "roadmap.md").write_text("# R\n### Phase 1: Gamma Work\n- **Status:** Not started\n")
        it = L.launch_intent(project)
        key = _seed_launch(project, status="pending", intent=it)
        conn = _conn(project)
        try:
            db.update_launch(conn, key, ts=_iso(), owner_pid=999999, owner_ident="dead:ident")
        finally:
            conn.close()
        lv = capi.launch_view(project)
        assert lv["status"] == "failed" and "orphaned" in lv["error"]


# ---------------------------------------------------------------------------
# events_signature: new sources
# ---------------------------------------------------------------------------

class TestSignature:
    def test_conversation_turn_and_launch_and_log_growth_change_the_signature(self, project):
        _init_cycle(project)
        i0 = capi.signature_id(capi.events_signature(project))
        cid, n = _seed_conversation_turn(project, status="running")
        s1 = capi.events_signature(project); i1 = capi.signature_id(s1)
        assert i1 != i0 and s1["conversation_turns"][1] == 1
        conn = _conn(project)
        try:
            db.finish_conversation_turn(conn, cid, n, status="ok", ts=_iso())
        finally:
            conn.close()
        i2 = capi.signature_id(capi.events_signature(project)); assert i2 != i1
        key = _seed_launch(project, status="pending")
        s3 = capi.events_signature(project); i3 = capi.signature_id(s3)
        assert i3 != i2 and s3["launches"][1] == 1
        conn = _conn(project)
        try:
            db.update_launch(conn, key, ts=_iso(), status="failed", finished_at=_iso(), error="x")
        finally:
            conn.close()
        i4 = capi.signature_id(capi.events_signature(project)); assert i4 != i3
        # unchanged → same id
        assert capi.signature_id(capi.events_signature(project)) == i4
        # in-flight log growth: coarse steps (LOG_SIGNAL_STEP), not per line
        m = _marker(project)
        log = Path(m["log_path"]); log.write_text("a\n")
        s5 = capi.events_signature(project); i5 = capi.signature_id(s5)
        assert i5 != i4 and s5["inflight"]["kind"] == "cycle" and s5["inflight"]["log_step"] == 0
        log.write_text("a\n" * 100)                            # < one step
        assert capi.signature_id(capi.events_signature(project)) == i5
        log.write_text("x" * (capi.LOG_SIGNAL_STEP + 10) + "\n")
        s6 = capi.events_signature(project); i6 = capi.signature_id(s6)
        assert i6 != i5 and s6["inflight"]["log_step"] == 1

    def test_signature_cost_stays_bounded(self, project):
        _init_cycle(project)
        for i in range(200):
            _seed_usage(project, ts=_iso(-1000 + i))
        for _ in range(20):
            _seed_conversation_turn(project, status="ok")
        t0 = time.perf_counter()
        for _ in range(20):
            capi.events_signature(project)
        per = (time.perf_counter() - t0) / 20
        assert per < 0.25, f"events_signature took {per:.3f}s"


# ---------------------------------------------------------------------------
# tail_payload(stem=) + turn_log_path
# ---------------------------------------------------------------------------

class TestTailStem:
    def test_stem_resolves_only_under_turns_dir(self, project):
        d = h.turns_dir(project); d.mkdir(parents=True)
        (d / "s1.log").write_text("\n".join(f"l{i}" for i in range(10)))
        (project / "secret.log").write_text("nope")
        assert capi.turn_log_path(project, "s1") == (d / "s1.log").resolve()
        for bad in ("../secret", "..", "a/b", "", None, "s1.log/../../secret"):
            assert capi.turn_log_path(project, bad) is None, bad
        p = capi.tail_payload(project, 3, stem="s1")
        assert p["lines"] == ["l7", "l8", "l9"] and p["stem"] == "s1" and p["inflight"] is False
        assert p["path"] == str((d / "s1.log").resolve())
        p = capi.tail_payload(project, 3, stem="missing")
        assert p["path"] is None and p["lines"] == [] and "no turn log" in p["message"]
        p = capi.tail_payload(project, 3, stem="../secret")
        assert p["path"] is None and p["lines"] == []
        # inflight flag reflects THIS stem
        _marker(project, stem="s1", log_path=str(d / "s1.log"))
        assert capi.tail_payload(project, 3, stem="s1")["inflight"] is True
        assert capi.tail_payload(project, 3, stem="other")["inflight"] is False


class TestGateTail:
    """Phase 93: /api/tail?kind=gate reads `.tagteam/gates/<stem>.log`."""

    @pytest.fixture
    def logs(self, project):
        t, g = h.turns_dir(project), project / ".tagteam" / "gates"
        t.mkdir(parents=True); g.mkdir(parents=True)
        (t / "turn1.log").write_text("a turn")
        (g / "g1.log").write_text("$ pytest\n1 failed\n\nGATE: BOUNCE | tests FAILED\n")
        (project / "secret.log").write_text("nope")
        (g / "out.log").symlink_to(project / "secret.log")
        (g / "dir.log").mkdir()
        return project

    def test_reads_the_end_of_the_log(self, logs):
        p = capi.tail_payload(logs, 2, stem="g1", kind="gate")
        assert p["lines"] == ["", "GATE: BOUNCE | tests FAILED"] and p["error"] is None and p["message"] is None
        assert p["path"] == str((logs / ".tagteam/gates/g1.log").resolve())

    @pytest.mark.parametrize("stem", [None, "", "missing", "turn1", "out", "../gates/g1", "..", "a/b", "../../secret"])
    def test_nothing_else_is_ever_read(self, logs, stem):
        """No stem must not fall back to the latest turn, as it does without `kind`."""
        p = capi.tail_payload(logs, 5, stem=stem, kind="gate")
        assert (p["path"], p["lines"], p["error"]) == (None, [], None) and "no pre-check log" in p["message"]

    def test_unreadable_is_not_missing(self, logs, monkeypatch):
        assert capi.tail_payload(logs, 5, stem="dir", kind="gate")["error"] == "not a regular file"
        real = Path.read_text
        def refuse(self, *a, **k):
            if self.name == "g1.log":
                raise PermissionError(13, "Permission denied")
            return real(self, *a, **k)
        monkeypatch.setattr(Path, "read_text", refuse)
        p = capi.tail_payload(logs, 5, stem="g1", kind="gate")
        assert p["error"] == "Permission denied" and p["lines"] == [] and p["path"]

    def test_without_kind_a_gates_stem_is_no_turn(self, logs):
        p = capi.tail_payload(logs, 5, stem="g1")
        assert p["path"] is None and "no turn log" in p["message"] and "error" not in p
        assert capi.tail_payload(logs, 5)["lines"] == ["a turn"]

    def test_over_http(self, logs):
        with Served(logs, mode="cockpit") as s:
            assert s.client.get("/api/tail?kind=gate&stem=g1&lines=1")["json"]["lines"] == ["GATE: BOUNCE | tests FAILED"]
            for q in ("kind=gate", "kind=gate&stem=", "kind=gate&stem=%20", "kind=gate&stem=..%2Fturns%2Fturn1"):
                p = s.client.get("/api/tail?" + q)["json"]
                assert p["path"] is None and p["lines"] == [], q

    def test_the_log_run_gate_writes(self, logs):
        """The folder and the name come from the gate itself, not from a guess."""
        from tagteam import gatekeeper
        assert capi.gate_log_path(logs, "g1").parent == Path(gatekeeper._gates_dir(str(logs))).resolve()


# ---------------------------------------------------------------------------
# server: /api/activity, the turn-log SSE, /api/tail?stem=
# ---------------------------------------------------------------------------

class TestServer:
    def test_activity_endpoint_shape_and_legacy_404(self, project):
        _seed_usage(project)
        with Served(project, mode="cockpit") as s:
            r = s.client.get("/api/activity")
            assert r["status"] == 200 and r["json"]["items"][0]["kind"] == "cycle"
            assert r["json"]["truncated"] is False
            r = s.client.get("/api/activity?limit=1")
            assert r["json"]["limit"] == 1
            n = s.client.get("/api/now")["json"]
            assert "turn_kind" in n and "launch" in n and "last_turn" in n
        with Served(project, mode="legacy") as s:
            assert s.client.get("/api/activity").get("status") == 404
            assert s.client.get("/api/activity/log/x/events").get("status") == 404

    def test_tail_stem_query(self, project):
        d = h.turns_dir(project); d.mkdir(parents=True)
        (d / "s1.log").write_text("a\nb\nc\n")
        with Served(project, mode="cockpit") as s:
            r = s.client.get("/api/tail?stem=s1&lines=2")
            assert r["json"]["lines"] == ["b", "c"] and r["json"]["stem"] == "s1"
            r = s.client.get("/api/tail?stem=..%2Fs1&lines=2")
            assert r["json"]["path"] is None

    def test_log_sse_streams_replays_and_ends(self, project):
        d = h.turns_dir(project); d.mkdir(parents=True)
        log = d / "run1.log"
        log.write_text("first\nsecond\n")
        m = _marker(project, stem="run1", log_path=str(log))
        with Served(project, mode="cockpit") as s:
            rd = SSEReader(s.port, path="/api/activity/log/run1/events")
            rd.wait_frames(2, timeout=5)
            assert rd.status == 200
            assert [f["data"]["text"] for f in rd.frames[:2]] == ["first", "second"]
            off2 = int(rd.frames[1]["id"])
            assert off2 == len("first\nsecond\n")
            # live follow: an appended line arrives with the next offset as its id
            with open(log, "a") as f:
                f.write("third\n")
            rd.wait_frames(3, timeout=5)
            assert rd.frames[2]["data"]["text"] == "third" and int(rd.frames[2]["id"]) == off2 + len("third\n")
            # a partial line is held back while the writer lives …
            with open(log, "a") as f:
                f.write("part")
            rd.pump(1.0)
            assert len(rd.frames) == 3
            # … and flushed as the final line once the marker is gone, then `end`
            h.inflight_path(project).unlink()
            rd.wait_frames(5, timeout=5)
            assert rd.frames[3]["data"]["text"] == "part" and rd.frames[3]["event"] == "line"
            assert rd.frames[4]["event"] == "end" and rd.frames[4]["data"]["stem"] == "run1"
            assert rd.frames[4]["id"].endswith(":end")
            rd.close()
            # replay from a byte offset (Last-Event-ID) — only what follows it, then end
            rd2 = SSEReader(s.port, headers={"Last-Event-ID": str(off2)}, path="/api/activity/log/run1/events")
            rd2.wait_frames(3, timeout=5)
            texts = [f["data"].get("text") for f in rd2.frames if f["event"] == "line"]
            assert texts == ["third", "part"] and rd2.frames[-1]["event"] == "end"
            rd2.close()
            # ?after= with the `:end` id form replays nothing new
            rd3 = SSEReader(s.port, path=f"/api/activity/log/run1/events?after={rd.frames[4]['id']}")
            rd3.wait_frames(1, timeout=5)
            assert rd3.frames[0]["event"] == "end"
            rd3.close()
            # a finished stem streams its whole log then ends (no marker at all)
            (d / "done.log").write_text("x\ny\n")
            rd4 = SSEReader(s.port, path="/api/activity/log/done/events")
            rd4.wait_frames(3, timeout=5)
            assert [f["event"] for f in rd4.frames] == ["line", "line", "end"]
            rd4.close()

    def test_log_sse_validation_and_cap(self, project):
        d = h.turns_dir(project); d.mkdir(parents=True)
        (d / "ok.log").write_text("x\n")
        with Served(project, mode="cockpit", max_sse=1) as s:
            assert s.client.get("/api/activity/log/..%2Fok/events")["status"] == 400
            assert s.client.get("/api/activity/log/a%2Fb/events")["status"] == 400
            assert s.client.get("/api/activity/log/nope/events")["status"] == 404
            rd = SSEReader(s.port, path="/api/activity/log/ok/events")
            rd.wait_frames(1, timeout=5)
            assert rd.status == 200
            # (the stream ended: no marker → drained → end; the slot is released)
            rd.wait_frames(2, timeout=5); rd.close()
            time.sleep(0.3)
            _marker(project, stem="ok", log_path=str(d / "ok.log"))
            rd2 = SSEReader(s.port, path="/api/activity/log/ok/events")
            rd2.wait_frames(1, timeout=5)
            assert rd2.status == 200
            r = s.client.get("/api/events")
            assert r["status"] == 503                                   # the shared cap counts this stream
            rd2.close()

    def test_lead_sse_still_replays_and_ends_after_the_shared_poller(self, tmp_path, chat_fake_path, monkeypatch):
        # the Phase 37 conversation stream rides the same poller: replay + end unchanged
        from tagteam.config import read_config
        from tests.test_lead_chat import _project as _chat_project
        monkeypatch.setattr(state_mod, "_cached_project_root", None, raising=False)
        project = _chat_project(tmp_path)
        cfg = read_config(project / "tagteam.yaml")
        cid = lc.new_conversation(project, provider="claude")["id"]
        t = lc.send(project, cid, "hi", config=cfg)
        assert t["status"] == "ok"
        with Served(project, mode="cockpit") as s:
            rd = SSEReader(s.port, path=f"/api/lead/{cid}/events")
            rd.wait_frames(1, timeout=5)
            rd.pump(1.0)
            assert rd.frames[-1]["event"] == "end" and rd.frames[-1]["data"]["status"] == "ok"
            last = rd.frames[-1]["id"]
            rd.close()
            rd2 = SSEReader(s.port, headers={"Last-Event-ID": last}, path=f"/api/lead/{cid}/events")
            rd2.pump(1.5)
            assert rd2.frames == [] and rd2.status == 200
            rd2.close()


# ---------------------------------------------------------------------------
# source guards on the shipped cockpit
# ---------------------------------------------------------------------------

class TestSourceGuards:
    def test_html_has_the_cycle_region_and_no_tail_drawer(self):
        html = (WEB / "cockpit.html").read_text(encoding="utf-8")
        for id_ in ("lanes", "lane-lead", "lane-reviewer", "lane-token", "lane-lead-name", "lane-reviewer-name",
                    "lead-timeline", "reviewer-timeline", "all-activity", "activity",
                    "activity-empty", "activity-more", "activity-meta",
                    "turn-bar", "turn-text", "turn-age", "watcher-drawer", "wd-facts", "wd-rows", "wd-all", "wd-new",
                    "btn-watcher", "chip-cycle", "now-version"):
            assert f'id="{id_}"' in html, id_
        # Phase 68: four pills became ONE sentence (the turn bar) + the watcher drawer. They must not
        # creep back — seven equal pills was the problem. (Changed on purpose; was a required-id list.)
        js68 = (WEB / "cockpit.js").read_text(encoding="utf-8")
        for gone in ("chip-owed", "chip-inflight", "chip-paused", "chip-watcher"):
            assert gone not in html and gone not in js68, gone
        bar = html[html.index('id="turn-bar"') - 40:html.index("</button>", html.index('id="turn-bar"'))]
        assert "<button" in bar and 'aria-expanded="false"' in bar and 'aria-controls="watcher-drawer"' in bar
        # the bar has a full-width row of its own (seen live: beside the phase chip the sentence was cut off)
        assert html.index('id="now-chips"') < html.index('class="now-row turn-row"') < html.index('id="turn-bar"') \
            < html.index('id="watcher-drawer"') < html.index('id="needs-you"')
        # Phase 45: the flat list and its support elements live inside the Rounds-tab disclosure
        disc = html[html.index('id="all-activity"'):html.index("</details>", html.index('id="all-activity"'))]
        for id_ in ("activity", "activity-empty", "activity-more", "activity-meta"):
            assert f'id="{id_}"' in disc, id_
        # ids that went with the Lead tab / the Cycle region — gone from the HTML and never written from the JS
        js0 = (WEB / "cockpit.js").read_text(encoding="utf-8")
        for gone in ("tab-lead", "tab-lead-name", "lead-dot", "panel-lead", "lead-title", "lead-continuity",
                     "lead-transcript", "cycle-line", "activity-head"):
            assert f'id="{gone}"' not in html, gone
            assert f"$('{gone}')" not in js0, gone
        assert 'id="cycle"' not in html
        assert 'data-tab="lead"' not in html
        assert "btn-tail" not in html and "tail-drawer" not in html and "btn-cancel-turn" not in html
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        assert "btn-tail" not in js and "tail-drawer" not in js
        # UX pass 2026-08-17: one Start (the cockpit's own engine); no terminals from the page;
        # the tab for the lead is named after the lead; Feed reads "Rounds"
        assert "Launch terminals" not in js and "/api/session/start" not in js and "Start headless" not in js
        assert ">History<" in html and "Rounds — what each side said" in html     # Phase 69: Rounds lives under History
        # the lead lane is always visible: the chat refreshes on every pass, no tab condition
        assert "loadActivity(), loadLead(false)]" in js and "activeTab() === 'lead'" not in js
        assert 'name="tagteam-version"' not in html          # injected by the server, not shipped

    def test_cycle_activity_block_builds_dom_with_text_nodes_only(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        start = js.index("Phase 43: Cycle region + Activity log")
        end = js.index("Phase 37: Lead panel")
        block = js[start:end]
        assert "innerHTML" not in block, "the lanes/Activity block must build DOM with createElement/textContent only"
        # rows are keyed and patched — no container is ever wiped
        assert "store.rows[it.id]" in block
        for cont in ("activity", "lead-timeline", "reviewer-timeline"):
            assert f"$('{cont}').innerHTML" not in js, cont
        assert "function upsertActivity" in block and "function patchActRow" in block and "function upsertRow" in block
        # the verdict map lists exactly the six round actions
        m = re.search(r"var VERDICT_WORD = \{([^}]*)\};", block)
        assert m and re.findall(r"(\w+):", m.group(1)) == ["APPROVE", "REQUEST_CHANGES", "ESCALATE", "NEED_HUMAN", "GATE_PASS", "GATE_BOUNCE"]
        # role split
        assert "function inReviewerLane" in block and "function inLeadLane" in block

    def test_outcome_label_lists_exactly_the_seven_outcomes(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        m = re.search(r"var OUTCOME_LABEL = \{([^}]*)\};", js)
        assert m, "OUTCOME_LABEL missing"
        keys = re.findall(r"(\w+):\s*'", m.group(1))
        assert keys == list(capi.OUTCOMES), keys

    def test_lead_panel_keeps_lines_and_names_the_cycle_turn(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        lead_block = js[js.index("Phase 37: Lead panel"):js.index("Live connection: SSE with polling fallback")]
        # Phase 68b (changed on purpose): a chat turn is a terminal BLOCK — its lines are kept, capped and
        # rendered into a keyed stream node; the <details>"activity (N lines)" disclosure is gone
        assert "details" not in lead_block and "chatLinesInto" in lead_block and "appendChatLine" in lead_block
        assert "BLOCK_CAP" in lead_block and "leadLines(cid, t.n).length].join" not in lead_block   # the signature no longer counts lines
        assert "streaming " in lead_block and "watch it" in lead_block
        assert "innerHTML" not in lead_block.replace("innerHTML = ''", "").replace("innerHTML=''", "")
        # Phase 45: messages are keyed rows in the lead lane, never a wiped transcript
        assert "LEAD.msgRows[key]" in lead_block and "function upsertLeadMessage" in lead_block

    def test_css_has_the_lane_and_outcome_styles(self):
        css = (WEB / "cockpit.css").read_text(encoding="utf-8")
        for sel in (".lane.running", ".token.lead", ".token.reviewer", ".act-row.s-running",
                    ".act-row.s-cancelled", ".act-row.s-process_gone", ".act-lines"):
            assert sel in css, sel
        assert ".tail-drawer" not in css


# ---------------------------------------------------------------------------
# behavioural: the real Activity-log code under a minimal DOM stub (node)
# ---------------------------------------------------------------------------

_DOM_STUB = r"""
// Minimal DOM: enough for the Cycle/Activity block (createElement/textContent,
// classList, dataset, appendChild/insertBefore/children, addEventListener).
function Node(tag) {
  this.tagName = tag; this.children = []; this.parentNode = null; this.textContent = '';
  this.dataset = {}; this._cls = []; this.style = {}; this.scrollTop = 0; this.scrollHeight = 0; this.clientHeight = 0;
  var self = this;
  this.classList = {
    add: function (c) { if (self._cls.indexOf(c) < 0) self._cls.push(c); },
    remove: function (c) { self._cls = self._cls.filter(function (x) { return x !== c; }); },
    toggle: function (c, force) { var has = self._cls.indexOf(c) >= 0; var want = (force === undefined) ? !has : !!force; if (want && !has) self._cls.push(c); if (!want && has) self.classList.remove(c); return want; },
    contains: function (c) { return self._cls.indexOf(c) >= 0; }
  };
}
Object.defineProperty(Node.prototype, 'className', { get: function () { return this._cls.join(' '); }, set: function (v) { this._cls = String(v || '').split(/\s+/).filter(Boolean); } });
Object.defineProperty(Node.prototype, 'firstChild', { get: function () { return this.children[0] || null; } });
Node.prototype.appendChild = function (n) { if (n.parentNode) n.parentNode.removeChild(n); n.parentNode = this; this.children.push(n); return n; };
Node.prototype.insertBefore = function (n, ref) { if (n.parentNode) n.parentNode.removeChild(n); n.parentNode = this; var i = ref ? this.children.indexOf(ref) : -1; if (i < 0) this.children.push(n); else this.children.splice(i, 0, n); return n; };
Node.prototype.removeChild = function (n) { var i = this.children.indexOf(n); if (i >= 0) this.children.splice(i, 1); n.parentNode = null; return n; };
Node.prototype.addEventListener = function () {};
Node.prototype.querySelector = function () { return null; };
Node.prototype.scrollIntoView = function () {};
var BY_ID = {};
function el(tag, cls, text) { var e = new Node(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function $(id) { if (!BY_ID[id]) { BY_ID[id] = new Node('div'); BY_ID[id].id = id; } return BY_ID[id]; }
var document = { getElementById: $, createElement: function (t) { return new Node(t); }, querySelector: function () { return null; }, querySelectorAll: function () { return []; } };
var window = { EventSource: undefined };
var localStorage = { getItem: function () { return null; }, setItem: function () {} };
var console = { error: function () {}, log: function () {} };
function esc(s) { return String(s == null ? '' : s); }
function fmtAge(s) { return String(s) + 's'; }
function fmtTs(ts) { return String(ts || ''); }
function fmtTime(ts) { return String(ts || '').slice(11, 19); }
function url(p) { return p; }
function getJSON() { return Promise.resolve({ ok: false }); }
function postJSON() { return Promise.resolve({ ok: false }); }
function toast() {}
function act() {}
function refreshAll() {}
function showTab() {}
function rowTopIn() { return 0; }      // no layout here: scrolling is tested in Chromium
function atBottom() { return true; }
function loadLead() { return Promise.resolve(); }
function leadStreamPath(cid) { return '/api/lead/' + cid + '/events'; }
var LEAD = { lines: {}, cursor: {} };
var NOW = null;
var CYCLE_ID = null;
"""


def _run_activity_harness(js_body: str) -> dict:
    """Evaluate the real Phase 43 block from cockpit.js under the DOM stub and
    run `js_body` after it (which must set `RESULT`). Returns RESULT as JSON."""
    import shutil
    import subprocess
    import tempfile
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed — the behavioural activity-log test needs it")
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    # the lanes/activity block AND the lead-lane chat block (Phase 45: both feed the timelines)
    block = js[js.index("// ---------- Phase 43: Cycle region + Activity log"):js.index("// ---------- Live connection: SSE with polling fallback")]
    prog = _DOM_STUB + "\n" + block + "\n" + js_body + "\nprocess.stdout.write(JSON.stringify(RESULT));\n"
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "harness.js"
        f.write_text(prog, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


class TestActivityLogBehaviour:
    def test_running_to_terminal_reorders_without_rebuilding(self):
        """A long-running turn that ends must move below newer terminal rows
        (running first, then newest first) — moved, not rebuilt: same node,
        its lines intact, the container never wiped."""
        res = _run_activity_harness(r"""
var list = $('activity');
function item(id, status, started) { return { id: id, kind: 'cycle', role: 'lead', agent: 'A', status: status, started_at: started, ref: { log: id }, stem: id, age_s: 1, duration_ms: 1000 }; }
// t=10 a running turn; t=20 a newer finished turn → running sits on top
upsertActivity(item('turn:old', 'running', '2026-01-01T00:00:10+00:00'), list);
upsertActivity(item('turn:new', 'finished', '2026-01-01T00:00:20+00:00'), list);
var oldRow = ACT.rows['turn:old'].row;
appendActLine(ACT.rows['turn:old'], 'line one'); appendActLine(ACT.rows['turn:old'], 'line two');
var before = list.children.map(function (r) { return r.dataset.id; });
// the old turn ends → its record says finished (same id, same started_at)
upsertActivity(item('turn:old', 'finished', '2026-01-01T00:00:10+00:00'), list);
var after = list.children.map(function (r) { return r.dataset.id; });
// and a newer running turn appears → on top
upsertActivity(item('turn:run2', 'running', '2026-01-01T00:00:05+00:00'), list);
var after2 = list.children.map(function (r) { return r.dataset.id; });
// a terminal → running flip (a lingering marker re-claims a stem) moves it back up
upsertActivity(item('turn:new', 'running', '2026-01-01T00:00:20+00:00'), list);
var after3 = list.children.map(function (r) { return r.dataset.id; });
var RESULT = { before: before, after: after, after2: after2, after3: after3,
               sameNode: ACT.rows['turn:old'].row === oldRow, lines: ACT.rows['turn:old'].lines,
               boxKids: ACT.rows['turn:old'].box.children.length, oldStatus: ACT.rows['turn:old'].statusEl.textContent,
               oldKey: oldRow.dataset.key, rowsInDom: list.children.length, count: Object.keys(ACT.rows).length };
""")
        assert res["before"] == ["turn:old", "turn:new"]
        assert res["after"] == ["turn:new", "turn:old"], res            # running → terminal: moved below the newer terminal row
        assert res["after2"] == ["turn:run2", "turn:new", "turn:old"]   # a running row always sits on top
        assert res["after3"] == ["turn:new", "turn:run2", "turn:old"]   # terminal → running (newer started) moves up
        assert res["sameNode"] is True and res["lines"] == ["line one", "line two"] and res["boxKids"] == 2
        assert res["oldStatus"].startswith("done") and res["oldKey"].startswith("0|")
        assert res["rowsInDom"] == 3 and res["count"] == 3

    def test_source_guard_reinserts_on_key_change(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        start = js.index("function upsertRow("); end = js.index("function insertKeyed(")
        body = js[start:end]
        assert "storeSortKey(store, it)" in body and "insertRow(store, rec)" in body, \
            "an existing row must be re-inserted when its sort key changes"


class TestUxPassWords:
    """UX pass 2026-08-17: the page speaks the arbiter's words; the CLI's names
    live in tooltips and the confirm modal."""

    def test_outcome_labels_are_plain_words(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        m = re.search(r"var OUTCOME_LABEL = \{([^}]*)\};", js)
        vals = dict(re.findall(r"(\w+):\s*'([^']*)'", m.group(1)))
        assert vals == {"running": "working", "finished": "done", "cancelled": "cancelled", "failed": "failed",
                        "timed_out": "timed out", "process_gone": "process disappeared",
                        "orphaned": "no result recorded"}

    def test_strip_and_cards_avoid_engine_jargon(self):
        """User-facing strings in the shipped JS must not use the engine's
        words for the primary path. (Tooltips / confirm bodies may name the CLI.)"""
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        html = (WEB / "cockpit.html").read_text(encoding="utf-8")
        # visible labels that must be gone
        for bad in ("in flight:", "no turn owed", "· owed ", "owed to ", "Start headless", "no watcher", "Interject</button>",
                    "Dispatch is on hold", "nothing is dispatching", "In-flight pointer", "Talk to the lead"):
            assert bad not in js and bad not in html, bad
        # and the words that replace them
        for good in ("Start the watcher", "Turns are paused", "ready on the Roadmap tab", "Leave note", "Rounds"):   # Phase 69: the Start card's "Chat with" left with it
            assert good in js or good in html, good
        # Phase 68: who-has-the-ball is worded ONCE, server-side (cockpit_api.headline) — in the same plain
        # words, with none of the engine's. (Was: "is working" / "waiting on" / "watcher: on|off" in the JS.)
        import itertools
        from tagteam import cockpit_api as capi
        texts = set()
        for status, inflight, paused, running, mode, beat in itertools.product(
                ("ready", "escalated", "needs-human", "done"),
                (None, {"kind": "cycle", "role": "reviewer", "agent": "codex", "round": 1, "type": "impl",
                        "liveness": "running"}, {"kind": "gate", "round": 1, "liveness": "lost"}),
                (None, {"by": "you"}), (True, False), ("headless", "iterm2", "notify", None), ("fresh", "stale", "none")):
            facts = {"state": {"status": status, "turn": "reviewer" if status == "ready" else None, "seq": 1,
                               "phase": "p", "type": "impl", "result": "approved"},
                     "agents": {"lead": "claude", "reviewer": "codex"}, "inflight": inflight,
                     "turn_kind": (inflight or {}).get("kind"), "paused": paused,
                     "owed": {"role": "reviewer", "agent": "codex", "age_s": 1.0} if status == "ready" else None,
                     "watcher": {"running": running, "mode": mode, "beat": {"state": beat, "age_s": 1.0}}}
            texts.add(capi.headline(facts)["text"])
        joined = "\n".join(sorted(texts))
        for good in ("Waiting on codex", "codex is reviewing", "the watcher is off", "Paused by you", "Waiting on you"):
            assert good in joined, good
        for bad in ("in flight", "in-flight", "owed to", "dispatch", "slot", "marker", "seq", "pid"):
            assert bad not in joined.lower(), (bad, joined)

    def test_version_meta_is_injected_in_cockpit_mode(self, project):
        from tagteam import __version__
        with Served(project, mode="cockpit") as s:
            html = s.client.get("/")["raw"].decode()
            assert f'<meta name="tagteam-version" content="{__version__}">' in html
        with Served(project, mode="legacy") as s:
            assert "tagteam-version" not in s.client.get("/")["raw"].decode()


class TestLanesBehaviour:
    """Phase 45: the two lanes, driven through the real code under the DOM stub."""

    def test_reviewer_lane_ascending_streams_and_gets_its_verdict(self):
        res = _run_activity_harness(r"""
NOW = { agents: { lead: 'Claude', reviewer: 'Codex' } };
function decided(round, action, ts, text) { return { round: round, submissions: [], gate: null, events: [{ kind: 'decision', action: action, by: 'Codex', ts: ts, text: text, state: null }] }; }
function whole(reviews) { return { complete: true, problems: [], notes_ok: true, roster: {}, cycle: {}, reviews: reviews }; }
function item(id, role, kind, status, started, round, extra) { var o = { id: id, kind: kind, role: role, agent: role === 'reviewer' ? 'Codex' : (role === 'lead' ? 'Claude' : null), status: status, started_at: started, ref: { log: id }, stem: id, age_s: 1, duration_ms: 1000, round: round, phase: 'feat', type: 'impl' }; Object.keys(extra || {}).forEach(function (k) { o[k] = extra[k]; }); return o; }
CYCLE_ID = 'feat_impl'; setLaneCycle(CYCLE_ID);
var rl = $('reviewer-timeline'), ll = $('lead-timeline');
// two rounds arrive newest-first from the API; the lane must be ascending
[item('turn:rev-r2', 'reviewer', 'cycle', 'running', '2026-01-01T00:20:00+00:00', 2),
 item('turn:gate-r2', 'gatekeeper', 'gate', 'finished', '2026-01-01T00:15:00+00:00', 2, { raw_status: 'pass' }),
 item('turn:lead-r2', 'lead', 'cycle', 'finished', '2026-01-01T00:10:00+00:00', 2),
 item('turn:rev-r1', 'reviewer', 'cycle', 'finished', '2026-01-01T00:05:00+00:00', 1),
 item('turn:lead-r1', 'lead', 'cycle', 'finished', '2026-01-01T00:00:00+00:00', 1)].forEach(function (it) {
  upsertRow(ACT, it); if (inReviewerLane(it)) upsertRow(RLANE, it); if (inLeadLane(it)) upsertRow(LLANE, it); if (inChecks(it)) upsertRow(CHECKS, it);
});
var revOrder = rl.children.map(function (r) { return r.dataset.id; });       // before the record is read: the lane itself
var leadOrder = ll.children.map(function (r) { return r.dataset.id; });
var running = RLANE.rows['turn:rev-r2']; var runningNode = running.row;
openBlock(running, false);                                      // Phase 92: a log opens only when asked here
appendActLine(running, '[codex] reading the diff');
// the rounds arrive: round 1 was REQUEST_CHANGES, round 2 approves once it ends
applyReview('feat_impl', whole([decided(1, 'REQUEST_CHANGES', '2026-01-01T00:05:00.500+00:00', 'Please fix the postal code case.'),
                                decided(2, 'APPROVE', '2026-01-01T00:20:00.500+00:00', 'Approved.')]));
var v1 = RLANE.rows['turn:rev-r1'].verdictEl.textContent;
var v2running = RLANE.rows['turn:rev-r2'].verdictEl.textContent;   // still running: no verdict yet
var gateV = CHECKS.rows['turn:gate-r2'].verdictEl.textContent; renderChecks();
var chips = $('checks-chips').children.map(function (c) { return c.className + ' | ' + c.textContent; });
// the review ends → same node, verdict word, lines intact, still at the foot
upsertRow(RLANE, item('turn:rev-r2', 'reviewer', 'cycle', 'finished', '2026-01-01T00:20:00+00:00', 2));
var v2 = RLANE.rows['turn:rev-r2'].verdictEl.textContent;
toggleActText(RLANE.rows['turn:rev-r1']);
var RESULT = { revOrder: revOrder, leadOrder: leadOrder, v1: v1, v2running: v2running, gateV: gateV, v2: v2,
               sameNode: RLANE.rows['turn:rev-r2'].row === runningNode, lines: RLANE.rows['turn:rev-r2'].lines,
               inCard: RLANE.rows['turn:rev-r2'].row.parentNode === REVIEW.cards[2].turns, text: RLANE.rows['turn:rev-r1'].textEl.textContent,
               chips: chips, stripHidden: $('lane-checks').classList.contains('hidden'), gateInRev: !!RLANE.rows['turn:gate-r2'],
               actCount: Object.keys(ACT.rows).length, revCount: Object.keys(RLANE.rows).length, leadCount: Object.keys(LLANE.rows).length };
""")
        # Phase 68b (changed on purpose): the pre-check is not the reviewer's — it lives in the checks strip
        assert res["revOrder"] == ["turn:rev-r1", "turn:rev-r2"] and res["gateInRev"] is False
        assert res["chips"] == ["check-chip ok | pre-check r2 — passed · 1s"] and res["stripHidden"] is False
        assert res["leadOrder"] == ["turn:lead-r1", "turn:lead-r2"]                    # only the lead's turns, ascending
        assert res["v1"] == "changes requested" and res["v2running"] == "" and res["gateV"] == "passed"
        assert res["v2"] == "approved" and res["sameNode"] is True and res["lines"] == ["[codex] reading the diff"]
        assert res["inCard"] is True and res["text"] == "Please fix the postal code case."
        assert (res["actCount"], res["revCount"], res["leadCount"]) == (5, 2, 2)      # role split: nothing crosses lanes

    def test_lead_lane_merges_chat_and_turns_in_time_without_wiping(self):
        res = _run_activity_harness(r"""
NOW = { agents: { lead: 'Claude', reviewer: 'Codex' } };
LEAD.cfg = { ok: true, agent: 'Claude' };
var ll = $('lead-timeline');
LEAD.conv = { id: 'c-1', turns: [
  { n: 1, ts: '2026-01-01T00:00:00+00:00', user_text: 'plan it', status: 'ok', reply: 'Here is the plan', finished_at: '2026-01-01T00:01:00+00:00' },
  { n: 2, ts: '2026-01-01T00:30:00+00:00', user_text: '/handoff start x', status: 'running' } ] };
renderLeadTimeline();
var card = { id: 'turn:lead-r1', kind: 'cycle', role: 'lead', agent: 'Claude', status: 'finished', started_at: '2026-01-01T00:10:00+00:00', ref: { log: 'turn:lead-r1' }, stem: 'turn:lead-r1', age_s: 1, duration_ms: 240000, round: 1, type: 'plan' };
upsertRow(LLANE, card);
var order = ll.children.map(function (r) { return r.dataset.id; });
var row2 = LEAD.msgRows['msg:c-1:2'].row;
// lines stream into the running message; a re-render keeps them
leadLines('c-1', 2).push('[claude] reading the roadmap');
LEAD.conv.turns[1] = { n: 2, ts: '2026-01-01T00:30:00+00:00', user_text: '/handoff start x', status: 'ok', reply: 'Cycle opened.', finished_at: '2026-01-01T00:31:00+00:00' };
renderLeadTimeline();
var sameRow = LEAD.msgRows['msg:c-1:2'].row === row2;
var rec2 = LEAD.msgRows['msg:c-1:2']; var boxNode = rec2.box;
var hasDetails = { open: !rec2.folded, stream: rec2.box.children.map(function (c) { return c.textContent; }), prompt: rec2.promptEl.textContent, close: rec2.closeEl.textContent,
                   earlierFolded: LEAD.msgRows['msg:c-1:1'].folded && LEAD.msgRows['msg:c-1:1'].box.children.length === 0 };
renderLeadTimeline(); hasDetails.sameStreamNode = LEAD.msgRows['msg:c-1:2'].box === boxNode && boxNode.children.length === 1;
var order2 = ll.children.map(function (r) { return r.dataset.id; });
// switching conversation removes the other's messages, keeps the lead's cards
LEAD.conv = { id: 'c-2', turns: [ { n: 1, ts: '2026-01-01T00:40:00+00:00', user_text: 'hi', status: 'ok', reply: 'hello', finished_at: '2026-01-01T00:41:00+00:00' } ] };
renderLeadTimeline();
var order3 = ll.children.map(function (r) { return r.dataset.id; });
var RESULT = { order: order, sameRow: sameRow, hasDetails: hasDetails, order2: order2, order3: order3, kids: ll.children.length };
""")
        assert res["order"] == ["msg:c-1:1", "turn:lead-r1", "msg:c-1:2"]     # merged in time: message · card · message
        # Phase 68b (changed on purpose): a chat turn is a block — newest open with its kept lines in ONE keyed
        # stream node that a re-render does not rebuild; the earlier one is folded and holds no stream DOM
        assert res["sameRow"] is True
        assert res["hasDetails"] == {"open": True, "stream": ["[claude] reading the roadmap"], "prompt": "you ▸ /handoff start x",
                                     "close": "Claude ▸ Cycle opened.", "earlierFolded": True, "sameStreamNode": True}
        assert res["order2"] == ["msg:c-1:1", "turn:lead-r1", "msg:c-1:2"]
        assert res["order3"] == ["turn:lead-r1", "msg:c-2:1"] and res["kids"] == 2

    def test_lead_lane_prompt_yields_to_the_leads_turns(self):
        """Phase 68b (reversed on purpose — was "…prompt_stays_with_cards…"): the
        lane is a terminal first. With the lead's turn blocks in it, the two-line
        "No messages yet …" prompt took the stream's room (seen live: three lines of
        output left); it shows only while the lane is empty. The status line under
        the lane still says a first message starts a chat."""
        res = _run_activity_harness(r"""
NOW = { agents: { lead: 'Claude', reviewer: 'Codex' } };
LEAD.cfg = { ok: true, agent: 'Claude' };
LEAD.conv = null;
renderLeadTimeline();
var promptNoConv = !$('lead-empty').classList.contains('hidden');
upsertRow(LLANE, { id: 'turn:lead-r1', kind: 'cycle', role: 'lead', agent: 'Claude', status: 'finished', started_at: '2026-01-01T00:10:00+00:00', ref: { log: 'turn:lead-r1' }, stem: 'turn:lead-r1', age_s: 1, duration_ms: 1000, round: 1, type: 'plan' });
renderLeadEmpty();
var promptWithCard = !$('lead-empty').classList.contains('hidden');
var cards = $('lead-timeline').children.length;
// an empty conversation (created, nothing said yet) → still the prompt
LEAD.conv = { id: 'c-1', turns: [] }; renderLeadTimeline();
var promptEmptyConv = !$('lead-empty').classList.contains('hidden');
// the first message → the prompt goes
LEAD.conv = { id: 'c-1', turns: [ { n: 1, ts: '2026-01-01T00:20:00+00:00', user_text: 'hi', status: 'ok', reply: 'hello', finished_at: '2026-01-01T00:21:00+00:00' } ] }; renderLeadTimeline();
var promptAfterMsg = !$('lead-empty').classList.contains('hidden');
var RESULT = { promptNoConv: promptNoConv, promptWithCard: promptWithCard, cards: cards, promptEmptyConv: promptEmptyConv, promptAfterMsg: promptAfterMsg, kids: $('lead-timeline').children.length };
""")
        assert res["promptNoConv"] is True
        assert res["promptWithCard"] is False and res["cards"] == 1
        assert res["promptEmptyConv"] is False            # the lead's turn block is still in the lane: same rule
        assert res["promptAfterMsg"] is False and res["kids"] == 2


class TestViewportFit:
    def test_lanes_fit_the_viewport_and_the_start_card_is_compact(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        css = (WEB / "cockpit.css").read_text(encoding="utf-8")
        assert "function fitLanes(" in js and "window.addEventListener('resize', fitLanes)" in js
        # Phase 68: renderOwedChip is gone; renderNow now ends at the watcher-button handler
        assert "fitLanes();" in js[js.index("function renderNow("):js.index("$('btn-watcher').addEventListener(")]
        # Phase 69: the Start card is gone (every Start lives on the Roadmap tab)
        assert "scard.classList.add('compact')" not in js
        assert ".lanes .lane { min-height: 0; overflow: hidden; }" in css


class TestReviewerLanePerCycle:
    """Phase 58: the reviewer lane shows the current cycle; earlier cycles sit
    behind "Show last session"; verdict chips belong to the cycle they came from."""

    _ITEM = r"""
function rev(id, phase, type, round, started) { return { id: id, kind: 'cycle', role: 'reviewer', agent: 'Codex', status: 'finished', started_at: started, ref: { log: id }, stem: id, age_s: 1, duration_ms: 1000, round: round, phase: phase, type: type }; }
function vis(store) { return Object.keys(store.rows).filter(function (id) { return !store.rows[id].row.classList.contains('hidden'); }).sort(); }
function useCycle(c) { CYCLE_ID = c; setLaneCycle(c); }
function whole(reviews) { return { complete: true, problems: [], notes_ok: true, roster: {}, cycle: {}, reviews: reviews }; }
"""

    def test_scope_empty_state_and_toggle(self):
        res = _run_activity_harness(self._ITEM + r"""
useCycle('alpha_impl');
upsertRow(RLANE, rev('turn:a1', 'alpha', 'impl', 1, '2026-01-01T00:00:00+00:00'));
upsertRow(RLANE, rev('turn:a2', 'alpha', 'impl', 2, '2026-01-01T00:10:00+00:00'));
renderReviewerLaneScope();
var onA = { vis: vis(RLANE), btnHidden: $('btn-reviewer-last').classList.contains('hidden'), emptyHidden: $('reviewer-empty').classList.contains('hidden') };
useCycle('beta_plan');                                      // a new cycle: blank by default
var unread = $('reviewer-empty').textContent;               // Phase 92: "No reviews yet" needs a record that was read
applyReview('beta_plan', whole([]));
var onB = { vis: vis(RLANE), btnHidden: $('btn-reviewer-last').classList.contains('hidden'), btn: $('btn-reviewer-last').textContent,
            empty: $('reviewer-empty').textContent, emptyHidden: $('reviewer-empty').classList.contains('hidden') };
toggleLastSession();
var shown = { vis: vis(RLANE), btn: $('btn-reviewer-last').textContent, label: RLANE.rows['turn:a1'].cycleEl.textContent,
              dim: RLANE.rows['turn:a1'].row.classList.contains('other-cycle'), emptyHidden: $('reviewer-empty').classList.contains('hidden') };
upsertRow(RLANE, rev('turn:b1', 'beta', 'plan', 1, '2026-01-01T01:00:00+00:00'));   // a patch keeps the scope classes
upsertRow(RLANE, rev('turn:a1', 'alpha', 'impl', 1, '2026-01-01T00:00:00+00:00'));
var afterPatch = vis(RLANE);
useCycle('gamma_impl');                                     // switching again hides earlier rows again
applyReview('gamma_impl', whole([]));
var onC = { vis: vis(RLANE), btn: $('btn-reviewer-last').textContent, empty: $('reviewer-empty').textContent };
var RESULT = { unread: unread, onA: onA, onB: onB, shown: shown, afterPatch: afterPatch, onC: onC };
""")
        assert res["onA"] == {"vis": ["turn:a1", "turn:a2"], "btnHidden": True, "emptyHidden": True}
        assert res["unread"] == "Reading the review record…"
        assert res["onB"]["vis"] == [] and res["onB"]["btnHidden"] is False and res["onB"]["btn"] == "Show last session"
        assert res["onB"]["empty"] == "No reviews yet for beta · plan." and res["onB"]["emptyHidden"] is False
        assert res["shown"]["vis"] == ["turn:a1", "turn:a2"] and res["shown"]["btn"] == "Hide last session"
        assert res["shown"]["label"] == "alpha · impl" and res["shown"]["dim"] is True and res["shown"]["emptyHidden"] is True
        assert res["afterPatch"] == ["turn:a1", "turn:a2", "turn:b1"]
        assert res["onC"] == {"vis": [], "btn": "Show last session", "empty": "No reviews yet for gamma · impl."}

    def test_verdict_cache_is_bound_to_its_cycle(self):
        res = _run_activity_harness(self._ITEM + r"""
function one(action, ts, text) { return whole([{ round: 1, submissions: [], gate: null, events: [{ kind: 'decision', action: action, by: 'Codex', ts: ts, text: text, state: null }] }]); }
var A = one('REQUEST_CHANGES', '2026-01-01T00:00:00.500+00:00', 'A says fix');
var B = one('APPROVE', '2026-01-01T01:00:00.500+00:00', 'B approves');
function chip(id) { return RLANE.rows[id].verdictEl.textContent; }
useCycle('alpha_impl');
upsertRow(RLANE, rev('turn:a1', 'alpha', 'impl', 1, '2026-01-01T00:00:00+00:00'));
var appliedA = applyReview('alpha_impl', A);
var aChip = chip('turn:a1');
useCycle('beta_impl');
upsertRow(RLANE, rev('turn:b1', 'beta', 'impl', 1, '2026-01-01T01:00:00+00:00'));
var beforeB = chip('turn:b1');                               // B has not loaded: no chip (never A's round 1)
var aAfterSwitch = chip('turn:a1');                          // A's row lost its chip with its cache
var lateA = applyReview('alpha_impl', A);                    // a slow A response lands after the switch
var afterLateA = chip('turn:b1');
var appliedB = applyReview('beta_impl', B);
var bChip = chip('turn:b1'), aChipOnB = chip('turn:a1');
var staleAgain = applyReview('alpha_impl', A);               // out of order: B, then a stale A
var RESULT = { appliedA: appliedA, aChip: aChip, beforeB: beforeB, aAfterSwitch: aAfterSwitch, lateA: lateA,
               afterLateA: afterLateA, appliedB: appliedB, bChip: bChip, aChipOnB: aChipOnB, staleAgain: staleAgain,
               bStill: chip('turn:b1'), cache: REVIEW.cycle };
""")
        assert res["appliedA"] is True and res["aChip"] == "changes requested"
        assert res["beforeB"] == "" and res["aAfterSwitch"] == ""
        assert res["lateA"] is False and res["afterLateA"] == ""
        assert res["appliedB"] is True and res["bChip"] == "approved" and res["aChipOnB"] == ""
        assert res["staleAgain"] is False and res["bStill"] == "approved" and res["cache"] == "beta_impl"

    def test_button_and_markup_present(self):
        html = (WEB / "cockpit.html").read_text(encoding="utf-8")
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        assert 'id="btn-reviewer-last"' in html and "Show last session" in html
        assert "ROUNDS_BY_N" not in js and "applyRounds" not in js        # Phase 92: one record, derived server-side
        assert "$('btn-reviewer-last').addEventListener('click'" in js


# ---------------------------------------------------------------------------
# Phase 68 — the turn bar and the watcher drawer, run for real under node
# ---------------------------------------------------------------------------

_P68_PRELUDE = r"""
Node.prototype.setAttribute = function (k, v) { this.attrs = this.attrs || {}; this.attrs[k] = String(v); };
document.addEventListener = function () {};
var START = null;
var FETCHED = [];
var EVENTS_BODY = { events: [] };
getJSON = function (path) { FETCHED.push(path); return Promise.resolve({ ok: true, body: path.indexOf('/api/watcher/events') === 0 ? EVENTS_BODY : {} }); };
function setInterval() { return 1; }
function clearInterval() {}
function fitLanes() {}
function lastTurnText(lt) { return 'last: ' + lt.kind; }
fmtAge = function (s) { return s + 's'; };
function texts(node) { return node.children.map(function (c) { return c.textContent; }); }
function rows() { return $('wd-rows').children.map(function (r) { return r.className + ' | ' + (r.children.length ? texts(r).join(' | ') : r.textContent); }); }
var DONE = null;   // a test that needs to wait sets DONE to a promise
// A toy layout: every row is 100px tall, stacked in order, in a scroll box that sits 57px down the
// page with a 1px border — so a row's page position is NOT its position in the box. (The real
// layout — offsetParent, wrapped rows — is exercised in Chromium: TestDrawerScrollInARealBrowser.)
Node.prototype.getBoundingClientRect = function () {
  var p = this.parentNode;
  if (p && p.id === 'wd-rows') { var i = p.children.indexOf(this); return { top: 57 + 1 + i * 100 - p.scrollTop, height: 100 }; }
  return { top: 57, height: this.clientHeight || 0 };
};
Object.defineProperty(Node.prototype, 'offsetTop', { get: function () { throw new Error('offsetTop is relative to the offsetParent, not the scroll box — use rowTopIn()'); } });
"""


def _run_p68(js_body: str) -> dict:
    import shutil
    import subprocess
    import tempfile
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed — the behavioural turn-bar test needs it")
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    block = js[js.index("// ---------- Phase 68: Turn bar + watcher drawer"):js.index("// ---------- end Phase 68")]
    prog = (_DOM_STUB + _P68_PRELUDE + "\n" + block + "\n" + js_body
            + "\nPromise.resolve(DONE).then(function () { process.stdout.write(JSON.stringify(RESULT)); });\n")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "p68.js"
        f.write_text(prog, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


class TestTurnBarAndDrawer:
    def test_the_slice_is_self_contained_and_never_uses_innerhtml(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        block = js[js.index("// ---------- Phase 68: Turn bar + watcher drawer"):js.index("// ---------- end Phase 68")]
        assert "innerHTML" not in block and "insertAdjacentHTML" not in block
        # the bar presents the server's sentence; it must not work out who has the ball itself
        for derived in ("n.owed.agent", "inflight.agent", "is working", "waiting on", "Waiting on"):
            assert derived not in block, derived
        assert "n.headline" in block and "/api/watcher/events" in block

    def test_bar_shows_the_servers_sentence_its_tone_and_one_ticking_age(self):
        r = _run_p68(r"""
          renderTurnBar({ headline: { state: 'working', tone: 'working', text: 'codex is reviewing · round 2', age_s: 61.4, role: 'reviewer' } });
          var a = { cls: $('turn-bar').className, state: $('turn-bar').dataset.state, text: $('turn-text').textContent, age: $('turn-age').textContent };
          tickTurnBar(); tickTurnBar();
          var ticked = $('turn-age').textContent;
          renderTurnBar({ headline: { state: 'approved', tone: 'ok', text: 'Approved — p1, plan', age_s: null, role: null } });
          tickTurnBar();
          var b = { cls: $('turn-bar').className, age: $('turn-age').textContent, text: $('turn-text').textContent };
          renderTurnBar({});
          var RESULT = { a: a, ticked: ticked, b: b, none: $('turn-bar').className };
        """)
        assert r["a"] == {"cls": "turn-bar tone-working role-reviewer", "state": "working",
                          "text": "codex is reviewing · round 2", "age": "· 61s"}
        assert r["ticked"] == "· 63s"                                  # the age lives in one place and ticks locally
        assert r["b"] == {"cls": "turn-bar tone-ok", "age": "", "text": "Approved — p1, plan"}
        assert r["none"] == "turn-bar tone-idle"

    def test_drawer_hides_chatter_until_asked_and_fetches_nothing_while_closed(self):
        r = _run_p68(r"""
          EVENTS_BODY = { events: [
            { ts: '2026-09-21T06:33:46+00:00', kind: 'start', msg: 'Watching handoff-state.json' },
            { ts: '2026-09-21T06:33:46+00:00', kind: 'info', msg: 'Lead: claude | Reviewer: codex' },
            { ts: '2026-09-21T06:33:47+00:00', kind: 'turn', msg: ">> codex's turn" },
            { ts: '2026-09-21T06:33:48+00:00', kind: 'send-failed', msg: '   FAILED: Could not send <b>x</b>' },
            { ts: '2026-09-21T06:34:00+00:00', kind: 'gate', msg: '   gate: bounced' } ] };
          var RESULT = {};
          DONE = loadWatcherEvents().then(function () {
            RESULT.closedFetches = FETCHED.slice();
            setDrawer(true);
            return Promise.resolve().then(function () { return Promise.resolve(); });
          }).then(function () {
            RESULT.open = { hidden: $('watcher-drawer').classList.contains('hidden'), expanded: $('turn-bar').attrs['aria-expanded'],
                            fetches: FETCHED.slice(), rows: rows() };
            $('wd-all').checked = true; DRAWER.all = true; renderDrawerRows(DRAWER.events);
            RESULT.all = rows().length;
            return loadWatcherEvents().then(function () { RESULT.allFetch = FETCHED[FETCHED.length - 1]; });
          }).then(function () {
            renderDrawerRows([{ ts: '2026-09-21T06:50:19+00:00', kind: 'turn', msg: ">> codex's turn", repeat: 46, last_ts: '2026-09-21T06:57:50+00:00' }]);
            RESULT.folded = rows()[0];
            setDrawer(false);
            RESULT.closed = { hidden: $('watcher-drawer').classList.contains('hidden'), expanded: $('turn-bar').attrs['aria-expanded'] };
          });
        """)
        assert r["closedFetches"] == []
        assert r["open"]["hidden"] is False and r["open"]["expanded"] == "true"
        assert r["open"]["fetches"] == ["/api/watcher/events?n=200&chatter=0"]      # the server drops chatter BEFORE counting
        assert r["open"]["rows"] == [
            "wd-row f-dispatch | 06:33:46 | start | Watching handoff-state.json",
            "wd-row f-dispatch | 06:33:47 | turn | >> codex's turn",
            "wd-row f-problem | 06:33:48 | send-failed | FAILED: Could not send <b>x</b>",     # text, never markup
            "wd-row f-check | 06:34:00 | gate | gate: bounced"]
        assert r["all"] == 5 and r["allFetch"] == "/api/watcher/events?n=200&chatter=1"
        assert r["folded"] == "wd-row f-dispatch | 06:50:19 | turn | >> codex's turn   (×46, until 06:57:50)"
        assert r["closed"] == {"hidden": True, "expanded": "false"}

    def test_drawer_empty_states(self):
        r = _run_p68(r"""
          DRAWER.open = true;
          renderDrawerRows([]);
          var none = rows();
          renderDrawerRows([{ ts: '', kind: 'info', msg: 'chatter' }]);
          var RESULT = { none: none, onlyInfo: rows() };
        """)
        assert "No watcher history yet" in r["none"][0] and "3.14.5" in r["none"][0]
        assert "show everything" in r["onlyInfo"][0]

    _SCROLL_SETUP = r"""
          var box = $('wd-rows'); box.clientHeight = 300; box.clientTop = 1;
          Object.defineProperty(box, 'scrollHeight', { get: function () { return box.children.length * 100; } });
          function ev(i, extra) { var e = { ts: 't' + i, kind: 'sent', seq: i, msg: 'e' + i }; for (var k in (extra || {})) e[k] = extra[k]; return e; }
          function range(a, b) { var o = []; for (var i = a; i < b; i++) o.push(ev(i)); return o; }
          function cue() { return !$('wd-new').classList.contains('hidden'); }
          function topRow() { var a = topAnchor(box); return a ? a.key.split('|')[3] + '+' + a.delta : null; }
    """

    def test_drawer_follows_new_rows_only_while_at_the_bottom(self):
        r = _run_p68(self._SCROLL_SETUP + r"""
          renderDrawerRows(range(0, 5));
          renderDrawerRows(range(0, 6));                                   // was at the bottom → follows
          var followed = { top: box.scrollTop, cue: cue() };
          box.scrollTop = 140;                                             // the arbiter scrolls back: row e1, 40px in
          renderDrawerRows(range(0, 7));
          var RESULT = { followed: followed, held: { top: box.scrollTop, row: topRow(), cue: cue() } };
        """)
        assert r["followed"] == {"top": 600, "cue": False}
        assert r["held"] == {"top": 140, "row": "e1+40", "cue": True}

    def test_a_full_window_still_shows_news_and_keeps_the_reader_on_the_same_event(self):
        """impl r1: the API returns a rolling 200-row window. At capacity the
        length never changes, and the same pixel offset becomes another event."""
        r = _run_p68(self._SCROLL_SETUP + r"""
          renderDrawerRows(range(0, 200));
          box.scrollTop = 5040;                                            // reading e50, 40px in
          renderDrawerRows(range(1, 201));                                 // e0 dropped out, e200 arrived: same length
          var rolled = { len: box.children.length, top: box.scrollTop, row: topRow(), cue: cue() };
          renderDrawerRows(range(60, 260));                                // the reader's event is gone from the window
          var gone = { top: box.scrollTop, cue: cue() };
          var RESULT = { rolled: rolled, gone: gone };
        """)
        assert r["rolled"] == {"len": 200, "top": 4940, "row": "e50+40", "cue": True}   # one row up, same event
        assert r["gone"] == {"top": 4940, "cue": True}                                  # stays put rather than jumping

    def test_the_unread_cue_is_sticky_until_the_reader_catches_up(self):
        r = _run_p68(self._SCROLL_SETUP + r"""
          renderDrawerRows(range(0, 10)); box.scrollTop = 100;
          var quiet = (renderDrawerRows(range(0, 10)), cue());             // an identical refresh is not news
          renderDrawerRows(range(0, 11));
          var news = cue();
          renderDrawerRows(range(0, 11)); renderDrawerRows(range(0, 11));  // …and further unchanged refreshes keep the cue
          var kept = cue();
          // a folded row growing in place is news too, with no change in length
          drawerCaughtUp();
          var folded = range(0, 11); folded[10] = ev(10, { repeat: 2, last_ts: 't10b' });
          renderDrawerRows(folded);
          var grew = { cue: cue(), len: box.children.length, row: topRow() };
          box.scrollTop = box.scrollHeight;                                // the reader scrolls to the bottom
          renderDrawerRows(folded);
          var RESULT = { quiet: quiet, news: news, kept: kept, grew: grew, caughtUp: cue(), unread: DRAWER.unread };
        """)
        assert r == {"quiet": False, "news": True, "kept": True, "grew": {"cue": True, "len": 11, "row": "e1+0"},
                     "caughtUp": False, "unread": False}

    def test_facts_and_the_reason_the_page_cannot_run_turns(self):
        r = _run_p68(r"""
          function facts() { var d = $('wd-facts').children, o = {}; for (var i = 0; i < d.length; i += 2) o[d[i].textContent] = d[i + 1].textContent + (d[i + 1].className ? ' [' + d[i + 1].className + ']' : ''); return o; }
          START = { headless: { ok: false, errors: ['not set up: no docs/roadmap.md'] } };
          renderDrawerFacts({ owed: { role: 'reviewer' }, watcher: { running: false, beat: { state: 'none', text: 'never (no heartbeat recorded)' } } });
          var off = { facts: facts(), btn: $('btn-watcher').textContent, title: $('btn-watcher').title, note: $('wd-note').textContent,
                      body: watcherStartBody(watcherStartMode()) };
          START = { headless: { ok: true, errors: [] } };
          renderDrawerFacts({ paused: { by: 'jack', reason: 'reading the plan' }, last_turn: { kind: 'gate' },
            watcher: { running: true, mode: 'iterm2', pid: 35417, source: 'scan', started_at: '2026-09-21T06:15:24+00:00',
                       beat: { state: 'stale', text: 'STALE: 6m ago, expected every 10s' } } });
          var on = { facts: facts(), btnHidden: $('btn-watcher').classList.contains('hidden'), note: $('wd-note').textContent,
                     body: watcherStartBody(watcherStartMode()) };
          renderDrawerFacts({ watcher: { running: true, mode: 'headless', pid: 9, source: 'pidfile', beat: { state: 'fresh', text: '2s ago' } } });
          var RESULT = { off: off, on: on, headless: { note: $('wd-note').textContent, noteHidden: $('wd-note').classList.contains('hidden'),
                                                         btn: $('btn-watcher').textContent, btnHidden: $('btn-watcher').classList.contains('hidden') } };
        """)
        off, on = r["off"], r["on"]
        assert off["facts"] == {"watcher": "not running [warn]", "last look": "never (no heartbeat recorded)", "turns": "not paused"}
        assert off["btn"] == "Start the watcher" and off["title"].endswith("--mode notify --pidfile")
        assert off["note"] == "This page cannot run the agents itself yet: not set up: no docs/roadmap.md."
        assert "only NOTIFIES" in off["body"] and "not set up: no docs/roadmap.md" in off["body"]
        assert on["facts"] == {"watcher": "running — iterm2, pid 35417, since 06:15:24",
                               "last look": "STALE: 6m ago, expected every 10s [danger]",
                               "turns": "paused by jack — reading the plan [warn]", "last turn": "gate"}
        assert on["btnHidden"] is True                       # not ours to stop: found by the process scan
        assert on["note"] == "Agents are running in their terminals (iterm2). The lanes show only turns the cockpit runs itself."
        assert on["body"].startswith("From then on each waiting turn runs by itself")
        assert r["headless"] == {"note": "", "noteHidden": True, "btn": "Stop the watcher", "btnHidden": False}


# ---------------------------------------------------------------------------
# Phase 68 (impl r2) — the drawer's scroll anchor in a REAL layout engine.
# The node stub cannot know that a row's offsetParent is `.wd-history`, not the
# scroll box; headless Chromium with the shipped CSS and markup can.
# ---------------------------------------------------------------------------

def _find_chromium() -> str | None:
    import glob
    import shutil
    env = os.environ.get("TAGTEAM_TEST_CHROME")
    if env:
        return env if Path(env).exists() else None
    home = Path.home()
    cands = sorted(glob.glob(str(home / "Library/Caches/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")),
                   reverse=True)
    cands += sorted(glob.glob(str(home / ".cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")),
                    reverse=True)
    cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Chromium.app/Contents/MacOS/Chromium"]
    for c in cands:
        if Path(c).exists():
            return c
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome-headless-shell"):
        found = shutil.which(name)
        if found:
            return found
    return None


_BROWSER_SHIMS = r"""
function $(id) { return document.getElementById(id); }
function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function fmtAge(s) { return s + 's'; }
function fmtTime(ts) { return String(ts || ''); }
function getJSON() { return Promise.resolve({ ok: false }); }
function lastTurnText(lt) { return 'last: x'; }
function fitLanes() {}
function act() {}
var START = null, NOW = {};
"""


def _run_in_chromium(scenario_js: str) -> dict:
    import re
    import subprocess
    import tempfile
    chrome = _find_chromium()
    if not chrome:
        pytest.skip("no Chromium/Chrome found (set TAGTEAM_TEST_CHROME) — the real-layout drawer test needs one")
    html = (WEB / "cockpit.html").read_text(encoding="utf-8")
    css = (WEB / "cockpit.css").read_text(encoding="utf-8")
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    header = html[html.index('<header class="now" id="now">'):html.index("</header>") + len("</header>")]
    header = header.replace('class="watcher-drawer hidden"', 'class="watcher-drawer"')       # the shipped markup, drawer open
    block = js[js.index("// ---------- Phase 68: Turn bar + watcher drawer"):js.index("// ---------- end Phase 68")]
    page = ("<!DOCTYPE html><html><head><meta charset='utf-8'><style>" + css + "</style></head><body>" + header
            + "<pre id='RESULT'></pre><script>" + _BROWSER_SHIMS + block + "\n" + scenario_js
            + "\ndocument.getElementById('RESULT').textContent = JSON.stringify(RESULT);</script></body></html>")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "drawer.html"
        f.write_text(page, encoding="utf-8")
        r = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                            "--window-size=1200,900", f"--user-data-dir={d}/profile", "--dump-dom", f.as_uri()],
                           capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-2000:]
    m = re.search(r"<pre id=\"RESULT\">(.*?)</pre>", r.stdout, re.S)
    assert m and m.group(1).strip(), "the page produced no RESULT — a script error? " + r.stderr[-1500:]
    import html as _html
    return json.loads(_html.unescape(m.group(1)))


class TestDrawerScrollInARealBrowser:
    def test_the_reader_stays_on_the_same_event_when_the_oldest_row_drops_out(self):
        r = _run_in_chromium(r"""
          var box = $('wd-rows');
          // variable heights: every third message wraps over several lines in the real column width
          function ev(i) { var long = (i % 3 === 1) ? ' ' + new Array(40).join('a very long watcher message that wraps ') : '';
                           return { ts: 't' + i, kind: 'sent', seq: i, msg: 'event ' + i + long }; }
          function range(a, b) { var o = []; for (var i = a; i < b; i++) o.push(ev(i)); return o; }
          // measured independently of the code under test
          function firstVisible() {
            var edge = box.getBoundingClientRect().top + box.clientTop;
            for (var i = 0; i < box.children.length; i++) {
              var rc = box.children[i].getBoundingClientRect();
              if (rc.bottom > edge + 0.5) return { seq: +box.children[i].dataset.key.split('|')[2], into: Math.round(edge - rc.top) };
            }
          }
          renderDrawerRows(range(0, 200));
          var row0 = box.children[0], row1 = box.children[1];
          var h0 = row0.getBoundingClientRect().height, h1 = row1.getBoundingClientRect().height;
          box.scrollTop = Math.round(h0 + 30);                    // 30px into event 1 (a wrapped, tall row)
          var before = firstVisible();
          var trap = { offsetParentIsTheBox: row0.offsetParent === box, offsetParentClass: row0.offsetParent && row0.offsetParent.className,
                       offsetTopOfRow0: row0.offsetTop };
          var anchor = topAnchor(box);
          renderDrawerRows(range(1, 201));                        // event 0 drops out, event 200 arrives
          var after = firstVisible();
          renderDrawerRows(range(1, 201));                        // an unchanged refresh must not move the reader either
          var RESULT = { h0: Math.round(h0), h1: Math.round(h1), before: before, after: after, again: firstVisible(),
                         anchor: { seq: +anchor.key.split('|')[2], delta: Math.round(anchor.delta) }, padTop: parseFloat(getComputedStyle(box).paddingTop),
                         trap: trap, rows: box.children.length, scrollTop: Math.round(box.scrollTop),
                         cue: !$('wd-new').classList.contains('hidden') };
        """)
        # the trap is real under the shipped CSS: rows are positioned against `.wd-history`, not the scroll box
        assert r["trap"]["offsetParentIsTheBox"] is False and "wd-history" in r["trap"]["offsetParentClass"]
        assert r["trap"]["offsetTopOfRow0"] > 0
        assert r["h1"] > r["h0"] * 2                                     # the rows really do wrap to different heights
        into = 30 - round(r["padTop"])                                    # the box's own padding sits above row 0
        assert r["before"] == {"seq": 1, "into": into} and into > 0
        assert r["anchor"] == {"seq": 1, "delta": into}                   # the code under test sees what the reader sees
        assert r["after"] == {"seq": 1, "into": into}                     # same event, same offset into it
        assert r["again"] == r["after"] and r["rows"] == 200
        assert r["scrollTop"] == 30                                       # event 0's height is gone from above the reader
        assert r["cue"] is True


# ---------------------------------------------------------------------------
# Phase 68b — lanes read as terminals: turn blocks, the checks strip, one story
# ---------------------------------------------------------------------------

_P68B_PRELUDE = r"""
// the Phase 43 slice now leans on two helpers of the Phase 68 slice (same closure in the page)
function atBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 8; }
function rowTopIn(box, row) { return row.getBoundingClientRect().top - box.getBoundingClientRect().top - (box.clientTop || 0) + box.scrollTop; }
function setDrawer(open) { DRAWER_OPENED = !!open; }
var DRAWER_OPENED = false;
Node.prototype.setAttribute = function (k, v) { this.attrs = this.attrs || {}; this.attrs[k] = String(v); };
Node.prototype.querySelectorAll = function (sel) {
  var cls = sel.replace(/^\./, ''), out = [];
  (function walk(n) { n.children.forEach(function (c) { if (c.classList.contains(cls)) out.push(c); walk(c); }); })(this);
  return out;
};
// a toy layout: every leaf line / header is 20px, stacked in document order inside its timeline
function flat(list) { var out = []; (function walk(n) { n.children.forEach(function (c) { if (c.classList.contains('hidden')) return; if (c.children.length) walk(c); else out.push(c); }); })(list); return out; }
function timelineOf(n) { while (n && !(n.id === 'lead-timeline' || n.id === 'reviewer-timeline')) n = n.parentNode; return n; }
Node.prototype.getBoundingClientRect = function () {
  var list = timelineOf(this);
  if (!list || list === this) return { top: 0, height: this.clientHeight || 0 };
  var leaves = flat(list), me = this;
  while (me.children.length) me = me.children[0];
  var i = leaves.indexOf(me); if (i < 0) i = 0;
  return { top: i * 20 - list.scrollTop, height: 20 };
};
function grow(list) { Object.defineProperty(list, 'scrollHeight', { configurable: true, get: function () { return flat(list).length * 20; } }); list.clientHeight = 200; }
var TAILS = {};            // stem -> {lines, path} | a function returning a promise
var FETCHES = [];
getJSON = function (path) {
  FETCHES.push(path);
  var m = /stem=([^&]+)/.exec(path); var t = m && TAILS[decodeURIComponent(m[1])];
  if (typeof t === 'function') return t();
  return Promise.resolve({ ok: true, body: t || { lines: [] } });
};
// a scriptable EventSource: window.EventSource instances are recorded; emit(key, type, data) drives them
var SOURCES = [];
window.EventSource = function (u) { this.url = u; this.ls = {}; this.closed = false; SOURCES.push(this); };
window.EventSource.prototype.addEventListener = function (t, fn) { (this.ls[t] = this.ls[t] || []).push(fn); };
window.EventSource.prototype.close = function () { this.closed = true; };
var EventSource = window.EventSource;     // the page constructs the bare global
function emit(src, type, data) { (src.ls[type] || []).forEach(function (fn) { fn({ data: JSON.stringify(data) }); }); }
var REFRESHES = []; refreshAll = function (why) { REFRESHES.push(why); };
function item(id, role, kind, status, started, round, extra) {
  var o = { id: id, kind: kind, role: role, agent: role === 'reviewer' ? 'Codex' : (role === 'lead' ? 'Claude' : null), status: status,
            started_at: started, round: round, phase: 'feat', type: 'impl', stem: id.replace('turn:', ''), ref: { log: id }, age_s: 1, duration_ms: 1000 };
  for (var k in (extra || {})) o[k] = extra[k]; return o;
}
function streamOf(rec) { return rec.box.children.map(function (c) { return c.textContent; }); }
NOW = { agents: { lead: 'Claude', reviewer: 'Codex' } };
"""


def _run_68b(js_body: str) -> dict:
    import shutil
    import subprocess
    import tempfile
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed — the behavioural lane tests need it")
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    block = js[js.index("// ---------- Phase 43: Cycle region + Activity log"):js.index("// ---------- Live connection: SSE with polling fallback")]
    prog = (_DOM_STUB + _P68B_PRELUDE + "\n" + block + "\nvar DONE = null;\n" + js_body
            + "\nPromise.resolve(DONE).then(function () { process.stdout.write(JSON.stringify(RESULT)); });\n")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "p68b.js"
        f.write_text(prog, encoding="utf-8")
        r = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


class TestTurnBlocks:
    """Phase 92: these rules are the LEAD lane's (newest opens by itself, output is followed), so the examples
    are lead turns. The reviewer lane's own rules are in tests/test_cockpit_review.py."""
    SETUP = r"""
      CYCLE_ID = 'feat_impl'; setLaneCycle(CYCLE_ID);
      var rl = $('reviewer-timeline'), ll = $('lead-timeline'); grow(rl); grow(ll);
    """

    def test_newest_block_open_earlier_folded_and_a_running_block_is_never_folded(self):
        r = _run_68b(self.SETUP + r"""
          TAILS['rev-r1'] = { lines: ['old 1', 'old 2'], path: '/p/.tagteam/turns/rev-r1.log' };
          TAILS['rev-r2'] = { lines: ['new 1'], path: '/p/.tagteam/turns/rev-r2.log' };
          upsertRow(LLANE, item('turn:rev-r1', 'lead', 'cycle', 'finished', '2026-01-01T00:05:00+00:00', 1));
          upsertRow(LLANE, item('turn:rev-r2', 'lead', 'cycle', 'finished', '2026-01-01T00:20:00+00:00', 2));
          applyLeadPolicy();
          var RESULT = {};
          DONE = Promise.resolve().then(function () { return Promise.resolve(); }).then(function () {
            var a = LLANE.rows['turn:rev-r1'], b = LLANE.rows['turn:rev-r2'];
            RESULT.first = { r1: [a.folded, streamOf(a)], r2: [b.folded, streamOf(b)] };
            // a third turn starts: it opens and streams; the one before it folds and drops its stream
            upsertRow(LLANE, item('turn:rev-r3', 'lead', 'cycle', 'running', '2026-01-01T00:30:00+00:00', 3));
            applyLeadPolicy();
            var c = LLANE.rows['turn:rev-r3'];
            emit(SOURCES[SOURCES.length - 1], 'line', { id: 10, text: 'live 1' });
            RESULT.then = { r2: [b.folded, b.box.children.length, b.lines.length], r3: [c.folded, streamOf(c)] };
            foldBlock(c, true);                                    // a refresh-driven fold of a RUNNING block: refused
            RESULT.runningStays = [c.folded, streamOf(c)];
            // the arbiter opens an earlier one: it stays open through the next policy pass
            toggleActLines(a); applyLeadPolicy();
            return Promise.resolve().then(function () { RESULT.userOpened = [a.folded, streamOf(a)]; });
          });
        """)
        assert r["first"] == {"r1": [True, []], "r2": [False, ["new 1"]]}
        assert r["then"] == {"r2": [True, 0, 0], "r3": [False, ["live 1"]]}
        assert r["runningStays"] == [False, ["live 1"]]
        assert r["userOpened"] == [False, ["old 1", "old 2"]]

    def test_fold_drops_the_stream_and_late_arrivals_and_reopen_is_one_clean_read(self):
        r = _run_68b(self.SETUP + r"""
          // (a) a finished block whose tail answers only AFTER it was folded
          var release; TAILS['rev-r1'] = function () { return new Promise(function (ok) { release = function () { ok({ ok: true, body: { lines: ['late a', 'late b'], path: '/p/x.log' } }); }; }); };
          upsertRow(LLANE, item('turn:rev-r1', 'lead', 'cycle', 'finished', '2026-01-01T00:05:00+00:00', 1));
          var a = LLANE.rows['turn:rev-r1'];
          openBlock(a, false); foldBlock(a, false);
          var RESULT = {};
          DONE = Promise.resolve().then(function () { release(); return Promise.resolve().then(function () { return Promise.resolve(); }); }).then(function () {
            RESULT.lateTail = [a.folded, a.box.children.length, a.lines.length];
            // fold → open → fold → open: the tail is rendered once each time
            TAILS['rev-r1'] = { lines: ['t1', 't2', 't3'], path: '/p/x.log' };
            openBlock(a, false);
            return Promise.resolve().then(function () { return Promise.resolve(); });
          }).then(function () {
            RESULT.open1 = streamOf(a); foldBlock(a, false); RESULT.folded = a.box.children.length; openBlock(a, false);
            return Promise.resolve().then(function () { return Promise.resolve(); });
          }).then(function () {
            RESULT.open2 = streamOf(a);
            // (b) a running block: a line and the end frame that arrive after the fold change nothing
            upsertRow(LLANE, item('turn:rev-r2', 'lead', 'cycle', 'running', '2026-01-01T00:20:00+00:00', 2));
            var b = LLANE.rows['turn:rev-r2']; var src = SOURCES[SOURCES.length - 1];
            emit(src, 'line', { id: 1, text: 'one' }); emit(src, 'line', { id: 2, text: 'two' });
            var handlers = STREAMS['log:rev-r2'].handlers.line['llane:turn:rev-r2'];     // a frame already dispatched to the old handler
            foldBlock(b, false);
            handlers({ id: 3, text: 'three (late)' });
            RESULT.lateLine = [b.folded, b.box.children.length, b.lines.length];
            // reopen: a FRESH read from the start into an empty block — no splice, no duplicates
            var before = SOURCES.length; openBlock(b, false);
            var src2 = SOURCES[SOURCES.length - 1];
            RESULT.reopenUrl = [SOURCES.length - before, src2.url.indexOf('after=') < 0];
            ['one', 'two', 'three'].forEach(function (t, i) { emit(src2, 'line', { id: i + 1, text: t }); });
            RESULT.reopened = streamOf(b);
          });
        """)
        assert r["lateTail"] == [True, 0, 0]
        assert r["open1"] == ["t1", "t2", "t3"] and r["folded"] == 0 and r["open2"] == ["t1", "t2", "t3"]
        assert r["lateLine"] == [True, 0, 0]
        assert r["reopenUrl"] == [1, True]
        assert r["reopened"] == ["one", "two", "three"]

    def test_reopen_with_another_consumer_attached_replays_the_shared_buffer_once(self):
        """plan approval note: STREAMS is shared with the all-activity list. A
        reopen must not reset that consumer, must not duplicate lines, and a
        REPLAYED end must not re-trigger the turn-end refresh."""
        r = _run_68b(self.SETUP + r"""
          var it = item('turn:rev-r2', 'lead', 'cycle', 'running', '2026-01-01T00:20:00+00:00', 2);
          upsertRow(ACT, it); upsertRow(LLANE, it);
          var act = ACT.rows['turn:rev-r2'], b = LLANE.rows['turn:rev-r2'];
          var n0 = SOURCES.length, src = SOURCES[SOURCES.length - 1];
          emit(src, 'line', { id: 1, text: 'one' }); emit(src, 'line', { id: 2, text: 'two' });
          foldBlock(b, false);
          emit(src, 'line', { id: 3, text: 'three' });                     // the other consumer keeps receiving
          var mid = { act: act.lines.slice(), lane: b.lines.slice(), sources: SOURCES.length - n0, closed: src.closed };
          openBlock(b, false);                                             // replays the SHARED buffer from its start
          var reopened = { lane: streamOf(b), act: act.lines.slice(), sources: SOURCES.length - n0 };
          emit(src, 'end', { id: '9:end' });
          var ended = REFRESHES.slice();
          foldBlock(b, false); REFRESHES.length = 0;
          var RESULT = { mid: mid, reopened: reopened, ended: ended };
        """)
        assert r["mid"] == {"act": ["one", "two", "three"], "lane": [], "sources": 0, "closed": False}
        assert r["reopened"] == {"lane": ["one", "two", "three"], "act": ["one", "two", "three"], "sources": 0}
        assert r["ended"].count("activity-end") >= 1

    def test_a_replayed_end_does_not_retrigger_the_refresh(self):
        r = _run_68b(self.SETUP + r"""
          var it = item('turn:rev-r2', 'lead', 'cycle', 'running', '2026-01-01T00:20:00+00:00', 2);
          upsertRow(ACT, it); upsertRow(LLANE, it);
          var b = LLANE.rows['turn:rev-r2'], src = SOURCES[SOURCES.length - 1];
          emit(src, 'line', { id: 1, text: 'one' });
          foldBlock(b, false);
          STREAMS['log:rev-r2'].buffer.push({ type: 'end', data: { id: '1:end' } });   // the stream ended while folded; ACT keeps the key alive
          REFRESHES.length = 0;
          b.item.status = 'running'; openBlock(b, false);
          var RESULT = { lane: streamOf(b), refreshes: REFRESHES.slice(), attached: !!b.streamKey };
        """)
        assert r == {"lane": ["one"], "refreshes": [], "attached": False}

    def test_cap_for_a_running_cycle_block_with_the_honest_note(self):
        r = _run_68b(self.SETUP + r"""
          var it = item('turn:rev-r2', 'lead', 'cycle', 'running', '2026-01-01T00:20:00+00:00', 2, { log_path: '/p/.tagteam/turns/rev-r2.log' });
          upsertRow(LLANE, it); var b = LLANE.rows['turn:rev-r2'], src = SOURCES[SOURCES.length - 1];
          for (var i = 0; i < 2050; i++) emit(src, 'line', { id: i, text: 'L' + i });
          var kids = b.box.children;
          var RESULT = { kept: b.lines.length, dom: kids.length, note: kids[0].textContent, noteCls: kids[0].className,
                         first: kids[1].textContent, last: kids[kids.length - 1].textContent };
        """)
        assert r["kept"] == 2000 and r["dom"] == 2001
        assert r["noteCls"] == "bl-note" and r["note"] == "showing the last 2,000 lines — the whole log: /p/.tagteam/turns/rev-r2.log"
        assert (r["first"], r["last"]) == ("L50", "L2049")

    def test_a_finished_tail_at_exactly_the_cap_says_it_may_be_longer(self):
        r = _run_68b(self.SETUP + r"""
          var lines = []; for (var i = 0; i < 2000; i++) lines.push('T' + i);
          TAILS['rev-r1'] = { lines: lines, path: '/p/.tagteam/turns/rev-r1.log' };
          upsertRow(LLANE, item('turn:rev-r1', 'lead', 'cycle', 'finished', '2026-01-01T00:05:00+00:00', 1));
          var a = LLANE.rows['turn:rev-r1']; openBlock(a, false);
          var RESULT = {};
          DONE = Promise.resolve().then(function () { return Promise.resolve(); }).then(function () {
            RESULT = { url: FETCHES[FETCHES.length - 1], note: a.box.children[0].textContent, dom: a.box.children.length };
          });
        """)
        assert r["url"].endswith("&lines=2000") and r["dom"] == 2001
        assert r["note"] == "showing the last 2,000 lines (the log may be longer) — the whole log: /p/.tagteam/turns/rev-r1.log"

    def test_following_is_the_readers_intent_and_scrolling_back_holds_their_line(self):
        r = _run_68b(self.SETUP + r"""
          upsertRow(LLANE, item('turn:rev-r2', 'lead', 'cycle', 'running', '2026-01-01T00:20:00+00:00', 2));
          var b = LLANE.rows['turn:rev-r2'], src = SOURCES[SOURCES.length - 1];
          function cue() { return !$('lead-new').classList.contains('hidden'); }
          function top() { var f = firstVisibleLine(ll); return f ? f.node.textContent + '+' + f.delta : null; }
          for (var i = 0; i < 30; i++) emit(src, 'line', { id: i, text: 'L' + i });
          var following = { atFoot: ll.scrollTop === ll.scrollHeight, cue: cue() };
          // a block opening / a header patch changes the height with NO scroll event: still following, no cue
          patchActRow(b); emit(src, 'line', { id: 30, text: 'L30' });
          var stillFollowing = { atFoot: ll.scrollTop === ll.scrollHeight, cue: cue() };
          // the reader scrolls back (a real scroll event): held on their line while output arrives
          ll.scrollTop = 205; onLaneScroll(ll); var before = top();
          for (var j = 31; j < 40; j++) emit(src, 'line', { id: j, text: 'L' + j });
          var held = { before: before, after: top(), cue: cue(), follows: laneFollows(ll) };
          ll.scrollTop = ll.scrollHeight - ll.clientHeight; onLaneScroll(ll);          // back at the foot
          var RESULT = { following: following, stillFollowing: stillFollowing, held: held, caughtUp: { cue: cue(), follows: laneFollows(ll) } };
        """)
        assert r["following"] == {"atFoot": True, "cue": False}
        assert r["stillFollowing"] == {"atFoot": True, "cue": False}
        assert r["held"]["before"] == r["held"]["after"] and r["held"]["cue"] is True and r["held"]["follows"] is False
        assert r["caughtUp"] == {"cue": False, "follows": True}

    def test_when_the_cap_trims_the_readers_line_the_view_rests_on_the_oldest_kept_line(self):
        r = _run_68b(self.SETUP + r"""
          upsertRow(LLANE, item('turn:rev-r2', 'lead', 'cycle', 'running', '2026-01-01T00:20:00+00:00', 2));
          var b = LLANE.rows['turn:rev-r2'], src = SOURCES[SOURCES.length - 1];
          for (var i = 0; i < 2000; i++) emit(src, 'line', { id: i, text: 'L' + i });
          function top() { var f = firstVisibleLine(ll); return f ? f.node.textContent : null; }
          ll.scrollTop = rowTopIn(ll, b.box.children[5]); onLaneScroll(ll);          // reading L5
          var reading = top();
          for (var j = 2000; j < 2003; j++) emit(src, 'line', { id: j, text: 'L' + j });   // L0..L2 trimmed: L5 survives
          var survived = top();
          for (var k = 2003; k < 2020; k++) emit(src, 'line', { id: k, text: 'L' + k });   // now L5 itself is trimmed
          var RESULT = { reading: reading, survived: survived, rests: top(), oldest: firstLineOf(b).textContent,
                         atFoot: ll.scrollTop >= ll.scrollHeight - ll.clientHeight, cue: !$('lead-new').classList.contains('hidden') };
        """)
        assert r["reading"] == "L5" and r["survived"] == "L5"
        assert r["rests"] == r["oldest"] == "L20" and r["atFoot"] is False and r["cue"] is True


class TestChatBlocks:
    SETUP = r"""
      LEAD.cfg = { ok: true, agent: 'Claude' };
      var ll = $('lead-timeline'); grow(ll);
      function turn(n, status, extra) { var t = { n: n, ts: '2026-01-01T00:' + (10 + n) + ':00+00:00', user_text: 'message ' + n, status: status }; for (var k in (extra || {})) t[k] = extra[k]; return t; }
    """

    def test_a_chat_turn_is_a_block_and_polling_never_rebuilds_its_stream(self):
        r = _run_68b(self.SETUP + r"""
          LEAD.conv = { id: 'c-1', turns: [turn(1, 'ok', { reply: 'done', finished_at: '2026-01-01T00:11:30+00:00', continuity: 'resumed session' }), turn(2, 'running')] };
          renderLeadTimeline();
          var rec = LEAD.msgRows['msg:c-1:2'], box = rec.box;
          appendChatLine('c-1', 2, '→ Bash: ls'); appendChatLine('c-1', 2, '← README.md');
          var first = box.children[0];
          renderLeadTimeline(); renderLeadTimeline();                       // polls while it runs
          var polled = { sameBox: LEAD.msgRows['msg:c-1:2'].box === box, sameLineNode: box.children[0] === first, stream: box.children.map(function (c) { return c.textContent; }) };
          LEAD.conv.turns[1] = turn(2, 'failed', { error: 'exit 1', finished_at: '2026-01-01T00:13:00+00:00', log_path: '/p/chat.log' });
          renderLeadTimeline();
          var one = LEAD.msgRows['msg:c-1:1'];
          var RESULT = { polled: polled, head: [rec.kindEl.textContent, rec.promptEl.textContent], close: rec.closeEl.textContent, closeCls: rec.closeEl.className,
                         keptAfterFail: box.children.length, earlier: [one.folded, one.box.children.length, one.contEl.textContent, one.closeEl.textContent] };
        """)
        assert r["polled"] == {"sameBox": True, "sameLineNode": True, "stream": ["→ Bash: ls", "← README.md"]}
        assert r["head"] == ["chat #2", "you ▸ message 2"]
        assert "No reply came" in r["close"] and "the output above shows what Claude did" in r["close"] and "fail" in r["closeCls"]
        assert r["keptAfterFail"] == 2
        assert r["earlier"] == [True, 0, "same session", "Claude ▸ done"]              # reply and continuity kept

    def test_a_running_chat_block_is_capped_and_a_folded_one_holds_no_dom(self):
        r = _run_68b(self.SETUP + r"""
          LEAD.conv = { id: 'c-1', turns: [turn(1, 'running', { log_path: '/p/chat-1.log' })] };
          renderLeadTimeline();
          var rec = LEAD.msgRows['msg:c-1:1'];
          for (var i = 0; i < 2050; i++) appendChatLine('c-1', 1, 'C' + i);
          var capped = { kept: leadLines('c-1', 1).length, dom: rec.box.children.length, note: rec.box.children[0].textContent,
                         first: rec.box.children[1].textContent, last: rec.box.children[rec.box.children.length - 1].textContent };
          LEAD.conv.turns[0] = turn(1, 'ok', { reply: 'ok', finished_at: '2026-01-01T00:12:00+00:00', log_path: '/p/chat-1.log' });
          renderLeadTimeline();
          foldChatBlock(rec, false);
          appendChatLine('c-1', 1, 'late');                                  // arrives after the fold
          var folded = { dom: rec.box.children.length, kept: leadLines('c-1', 1).length };
          openChatBlock(rec); var n1 = rec.box.children.length; foldChatBlock(rec, false); openChatBlock(rec);
          var RESULT = { capped: capped, folded: folded, reopen: [n1, rec.box.children.length, rec.box.children[rec.box.children.length - 1].textContent] };
        """)
        assert r["capped"] == {"kept": 2000, "dom": 2001, "note": "showing the last 2,000 lines — the whole log: /p/chat-1.log",
                               "first": "C50", "last": "C2049"}
        assert r["folded"] == {"dom": 0, "kept": 2000}
        assert r["reopen"] == [2001, 2001, "late"]                           # one consistent render, no duplicates


class TestOneStory:
    def test_lanes_say_the_headline_and_liveness_decides_gone(self):
        r = _run_68b(r"""
          function lanes(n) { renderLanes(n); return { lead: [$('lane-lead-state').textContent, $('lane-lead').className], rev: [$('lane-reviewer-state').textContent, $('lane-reviewer').className] }; }
          var base = { agents: { lead: 'Claude', reviewer: 'Codex' }, state: { phase: 'feat', type: 'impl', status: 'ready' }, owed: { role: 'reviewer', agent: 'Codex', age_s: 5 } };
          function withH(h, extra) { var n = JSON.parse(JSON.stringify(base)); n.headline = h; for (var k in (extra || {})) n[k] = extra[k]; return n; }
          var RESULT = {
            working: lanes(withH({ state: 'working', tone: 'working', role: 'reviewer', text: 'Codex is reviewing · round 2', age_s: 61 })),
            // a pre-check: the child-pid flag is false for its whole run — and nothing may read it
            gate: lanes(withH({ state: 'working', tone: 'working', role: 'gatekeeper', text: 'Pre-check running · round 1', age_s: 9 }, { inflight: { kind: 'gate', role: 'gatekeeper', pid: null, pid_alive: false, liveness: 'no-child' } })),
            starting: lanes(withH({ state: 'working', tone: 'working', role: 'lead', text: 'Claude is implementing · round 1', age_s: 1 }, { inflight: { kind: 'cycle', role: 'lead', pid: null, pid_alive: false, liveness: 'starting' } })),
            lost: lanes(withH({ state: 'turn-lost', tone: 'danger', role: 'lead', text: "Claude's turn was abandoned — the process running it is gone", age_s: 300 }, { inflight: { role: 'lead', liveness: 'lost' } })),
            stalled: lanes(withH({ state: 'stalled', tone: 'danger', role: 'reviewer', text: 'Stalled: Codex is owed a turn and the watcher has stopped looking', age_s: 36 }))
          };
        """)
        # Phase 92 (changed on purpose): the turn bar says who is reviewing; the reviewer's header repeats only trouble
        assert r["working"]["rev"][0] == "" and "running" in r["working"]["rev"][1]
        assert r["working"]["lead"][0] == "waiting"
        for lane in (r["gate"]["lead"], r["gate"]["rev"], r["starting"]["rev"]):
            assert "gone" not in lane[1] and "disappeared" not in lane[0]
        assert "running" in r["starting"]["lead"][1] and "gone" not in r["starting"]["lead"][1]
        assert "gone" in r["lost"]["lead"][1] and r["lost"]["lead"][0].startswith("Claude's turn was abandoned")
        assert r["stalled"]["rev"][0].startswith("Stalled: Codex is owed a turn") and "trouble" in r["stalled"]["rev"][1]

    def test_cockpit_js_never_reads_the_child_pid_flag(self):
        js = (WEB / "cockpit.js").read_text(encoding="utf-8")
        assert "pid_alive" not in js
        assert "liveness === 'lost'" in js

    def test_checks_strip_routes_and_opens_a_run(self):
        r = _run_68b(TestTurnBlocks.SETUP + r"""
          [item('turn:gate-r1', 'gatekeeper', 'gate', 'finished', '2026-01-01T00:01:00+00:00', 1, { raw_status: 'bounce' }),
           item('turn:gate-r2', 'gatekeeper', 'gate', 'running', '2026-01-01T00:09:00+00:00', 2),
           item('turn:gate-old', 'gatekeeper', 'gate', 'finished', '2025-12-01T00:00:00+00:00', 4, { raw_status: 'pass', phase: 'other' }),
           item('turn:lens', 'reviewer', 'panel_lens', 'finished', '2026-01-01T00:05:00+00:00', 1, { detail: 'scope' })].forEach(function (it) {
            if (inReviewerLane(it)) upsertRow(RLANE, it); if (inLeadLane(it)) upsertRow(LLANE, it); if (inChecks(it)) upsertRow(CHECKS, it);
          });
          renderChecks();
          function chips() { return $('checks-chips').children.map(function (c) { return c.className + ' | ' + c.textContent; }); }
          var before = { chips: chips(), lane: rl.children.length, log: $('checks-log').classList.contains('hidden') };
          toggleCheck('turn:gate-r1');
          var RESULT = {};
          DONE = Promise.resolve().then(function () { return Promise.resolve(); }).then(function () {
            RESULT = { before: before, open: { chips: chips(), log: $('checks-log').classList.contains('hidden'), stream: streamOf(CHECKS.rows['turn:gate-r1']) } };
            toggleCheck('turn:gate-r1');
            RESULT.closed = { log: $('checks-log').classList.contains('hidden'), dom: CHECKS.rows['turn:gate-r1'].box.children.length };
          });
        """)
        assert r["before"]["lane"] == 0 and r["before"]["log"] is True                   # nothing of the machinery's in the reviewer's lane
        assert r["before"]["chips"] == ["check-chip warn | pre-check r1 — bounced · 1s", "check-chip | review lens (scope) r1 — done · 1s",
                                        "check-chip running | pre-check r2 — running · 1s"]          # this cycle only, oldest first
        assert r["open"]["log"] is False and r["open"]["chips"][0].startswith("check-chip warn open")
        # the stub has no log for it: the block says so, and where the verdict is
        assert len(r["open"]["stream"]) == 1 and "left no log" in r["open"]["stream"][0] and "Rounds tab" in r["open"]["stream"][0]
        assert r["closed"] == {"log": True, "dom": 0}


_LANE_BROWSER_SHIMS = r"""
function $(id) { return document.getElementById(id); }
function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function esc(s) { return String(s == null ? '' : s); }
function fmtAge(s) { return s + 's'; }
function fmtTs(ts) { return String(ts || ''); }
function fmtTime(ts) { return String(ts || '').slice(11, 19); }
function url(p) { return p; }
function getJSON() { return Promise.resolve({ ok: true, body: { lines: [] } }); }
function postJSON() { return Promise.resolve({ ok: false }); }
function toast() {} function act() {} function refreshAll() {} function showTab() {} function fitLanes() {}
function lastTurnText() { return ''; }
var START = null, NOW = { agents: { lead: 'Claude', reviewer: 'Codex' } }, CYCLE_ID = null;
var SOURCES = [];
window.EventSource = function (u) { this.url = u; this.ls = {}; SOURCES.push(this); };
window.EventSource.prototype.addEventListener = function (t, fn) { (this.ls[t] = this.ls[t] || []).push(fn); };
window.EventSource.prototype.close = function () {};
function emit(src, type, data) { (src.ls[type] || []).forEach(function (fn) { fn({ data: JSON.stringify(data) }); }); }
"""


def _run_lanes_in_chromium(scenario_js: str) -> dict:
    import html as _html
    import re
    import subprocess
    import tempfile
    chrome = _find_chromium()
    if not chrome:
        pytest.skip("no Chromium/Chrome found (set TAGTEAM_TEST_CHROME) — the real-layout lane test needs one")
    html = (WEB / "cockpit.html").read_text(encoding="utf-8")
    css = (WEB / "cockpit.css").read_text(encoding="utf-8")
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    body = html[html.index('<header class="now" id="now">'):html.index("<script")]           # the shipped header + main markup
    p68 = js[js.index("// ---------- Phase 68: Turn bar + watcher drawer"):js.index("// ---------- end Phase 68")]
    lanes = js[js.index("// ---------- Phase 43: Cycle region + Activity log"):js.index("// ---------- Live connection: SSE with polling fallback")]
    page = ("<!DOCTYPE html><html><head><meta charset='utf-8'><style>" + css + "</style></head><body>" + body
            + "<pre id='RESULT'></pre><script>var RESULT = null;\ntry {\n" + _LANE_BROWSER_SHIMS + p68 + "\n" + lanes + "\n" + scenario_js
            + "\n} catch (e) { RESULT = { scriptError: String(e && e.stack || e) }; }"
            + "\ndocument.getElementById('RESULT').textContent = JSON.stringify(RESULT);</script></body></html>")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "lanes.html"
        f.write_text(page, encoding="utf-8")
        r = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                            "--window-size=1300,900", f"--user-data-dir={d}/profile", "--dump-dom", f.as_uri()],
                           capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    m = re.search(r"<pre id=\"RESULT\">(.*?)</pre>", r.stdout, re.S)
    assert m and m.group(1).strip(), "the page produced no RESULT — a script error? " + r.stderr[-1500:]
    out = json.loads(_html.unescape(m.group(1)))
    assert not (isinstance(out, dict) and out.get("scriptError")), out
    return out


class TestLanesInARealBrowser:
    """Phase 68b: the lane is the ONE scroller and follows like a terminal. Run
    with the shipped CSS + markup, because the node model cannot know what the
    layout engine does (Phase 68's scroll anchor was wrong for exactly that reason)."""

    MEASURE = r"""
      $('lanes').style.height = '520px';
      var LONG = ' ' + new Array(30).join('a long line of agent output that wraps in the lane ');
      function text(i) { return 'L' + i + (i % 3 === 1 ? LONG : ''); }
      // measured independently of the code under test: the first line whose bottom is below the scroller's top edge
      function firstSeen(list) {
        var edge = list.getBoundingClientRect().top + list.clientTop, nodes = list.querySelectorAll('.bl');
        for (var i = 0; i < nodes.length; i++) { var rc = nodes[i].getBoundingClientRect(); if (rc.bottom > edge + 0.5) return { line: nodes[i].textContent.split(' ')[0], into: Math.round(edge - rc.top) }; }
        return null;
      }
      function atFoot(list) { return Math.abs(list.scrollHeight - list.clientHeight - list.scrollTop) < 2; }
      function cueShown(id) { return !$(id).classList.contains('hidden'); }
    """

    def test_a_cycle_block_follows_holds_and_survives_the_cap(self):
        r = _run_lanes_in_chromium(self.MEASURE + r"""
          CYCLE_ID = 'feat_impl'; setLaneCycle(CYCLE_ID);
          var list = $('lead-timeline');
          upsertRow(LLANE, { id: 'turn:rev-r1', kind: 'cycle', role: 'lead', agent: 'Claude', status: 'running', started_at: '2026-01-01T00:05:00+00:00',
                             round: 1, phase: 'feat', type: 'impl', stem: 'rev-r1', ref: { log: 'x' }, age_s: 1 });
          var rec = LLANE.rows['turn:rev-r1'], src = SOURCES[SOURCES.length - 1];
          for (var i = 0; i < 80; i++) emit(src, 'line', { id: i, text: text(i) });
          var cs = getComputedStyle(rec.box);
          var layout = { boxMax: cs.maxHeight, boxOverflow: cs.overflowY, laneScrolls: list.scrollHeight > list.clientHeight + 200,
                         boxScrolls: rec.box.scrollHeight > rec.box.clientHeight + 2 };
          var following = { foot: atFoot(list), cue: cueShown('lead-new') };
          // the reader scrolls back into the middle of a WRAPPED line; output keeps arriving
          var target = list.querySelectorAll('.bl')[40];
          list.scrollTop = rowTopIn(list, target) + 17; onLaneScroll(list);            // what the scroll event does
          var before = firstSeen(list);
          for (var j = 80; j < 110; j++) emit(src, 'line', { id: j, text: text(j) });
          var held = { before: before, after: firstSeen(list), cue: cueShown('lead-new'), foot: atFoot(list) };
          // the cap rolls over while they read: older lines are trimmed ABOVE them — same line, same offset
          BLOCK_CAP = 100;
          for (var k = 110; k < 125; k++) emit(src, 'line', { id: k, text: text(k) });
          var rolled = { after: firstSeen(list), kept: rec.lines.length, note: rec.box.firstChild.className };
          // …until their own line is trimmed: the view rests on the oldest kept line, not at the foot
          for (var m = 125; m < 200; m++) emit(src, 'line', { id: m, text: text(m) });
          var oldest = firstLineOf(rec).textContent.split(' ')[0];
          var trimmed = { seen: firstSeen(list), oldest: oldest, foot: atFoot(list), cue: cueShown('lead-new') };
          $('lead-new').click();
          var RESULT = { layout: layout, following: following, held: held, rolled: rolled, trimmed: trimmed,
                         caughtUp: { foot: atFoot(list), cue: cueShown('lead-new') } };
        """)
        assert r["layout"] == {"boxMax": "none", "boxOverflow": "visible", "laneScrolls": True, "boxScrolls": False}   # one scroller
        assert r["following"] == {"foot": True, "cue": False}
        assert r["held"]["before"] == {"line": "L40", "into": 17}
        assert r["held"]["after"] == r["held"]["before"] and r["held"]["cue"] is True and r["held"]["foot"] is False
        assert r["rolled"] == {"after": {"line": "L40", "into": 17}, "kept": 100, "note": "bl-note"}
        assert r["trimmed"]["seen"]["line"] == r["trimmed"]["oldest"] == "L100"
        assert r["trimmed"]["foot"] is False and r["trimmed"]["cue"] is True
        assert r["caughtUp"] == {"foot": True, "cue": False}

    def test_a_chat_block_follows_and_holds_the_same_way(self):
        r = _run_lanes_in_chromium(self.MEASURE + r"""
          LEAD.cfg = { ok: true, agent: 'Claude' };
          LEAD.conv = { id: 'c-1', turns: [{ n: 1, ts: '2026-01-01T00:10:00+00:00', user_text: 'start the phase', status: 'running' }] };
          renderLeadTimeline();
          var list = $('lead-timeline'), rec = LEAD.msgRows['msg:c-1:1'];
          for (var i = 0; i < 80; i++) appendChatLine('c-1', 1, text(i));
          var following = { foot: atFoot(list), cue: cueShown('lead-new'), prompt: rec.promptEl.textContent };
          var target = list.querySelectorAll('.bl')[40];
          list.scrollTop = rowTopIn(list, target) + 9; onLaneScroll(list);
          var before = firstSeen(list), keptNode = target;
          for (var j = 80; j < 110; j++) appendChatLine('c-1', 1, text(j));
          renderLeadTimeline();                                                        // a poll while it runs
          var held = { before: before, after: firstSeen(list), sameNode: list.querySelectorAll('.bl')[40] === keptNode, cue: cueShown('lead-new') };
          BLOCK_CAP = 100;
          for (var k = 110; k < 125; k++) appendChatLine('c-1', 1, text(k));
          var RESULT = { following: following, held: held, rolled: { after: firstSeen(list), kept: leadLines('c-1', 1).length } };
        """)
        assert r["following"] == {"foot": True, "cue": False, "prompt": "you ▸ start the phase"}
        assert r["held"]["before"] == {"line": "L40", "into": 9}
        assert r["held"]["after"] == r["held"]["before"] and r["held"]["sameNode"] is True and r["held"]["cue"] is True
        assert r["rolled"] == {"after": {"line": "L40", "into": 9}, "kept": 100}


class TestLeadLaneIsOneSequence:
    """impl review r1: the lead's chat turns and cycle turns are ONE chronological
    sequence with one open/fold policy, and a folded chat is one header line."""

    SETUP = TestChatBlocks.SETUP + r"""
      CYCLE_ID = 'feat_impl'; setLaneCycle(CYCLE_ID);
      function state() { return leadBlocks().map(function (b) { return (b.chat ? 'chat#' + b.rec.turn.n : b.rec.item.id.replace('turn:', '')) + ':' + (b.rec.folded ? 'folded' : 'open'); }); }
      function cyc(id, status, mm) { return item('turn:' + id, 'lead', 'cycle', status, '2026-01-01T00:' + mm + ':00+00:00', 1); }
    """

    def test_a_finished_chat_folds_when_a_newer_cycle_turn_starts_and_vice_versa(self):
        r = _run_68b(self.SETUP + r"""
          TAILS['lead-r1'] = { lines: ['did the work'], path: '/p/l1.log' };
          LEAD.conv = { id: 'c-1', turns: [turn(1, 'ok', { reply: 'hello', finished_at: '2026-01-01T00:11:30+00:00' })] };
          renderLeadTimeline();
          var s1 = state();
          upsertRow(LLANE, cyc('lead-r1', 'running', '20')); applyLeadPolicy();          // a cycle turn starts after the chat
          var s2 = state(), chat1 = LEAD.msgRows['msg:c-1:1'];
          var folded = { dom: chat1.box.children.length, rowOpen: chat1.row.classList.contains('open'), excerpt: chat1.excerptEl.textContent,
                         promptKept: chat1.promptEl.textContent, replyKept: chat1.closeEl.textContent };
          upsertRow(LLANE, cyc('lead-r1', 'finished', '20')); applyLeadPolicy();
          var s3 = state();
          LEAD.conv.turns.push(turn(30, 'running')); renderLeadTimeline();                // then the arbiter chats again
          var RESULT = {};
          DONE = Promise.resolve().then(function () { return Promise.resolve(); }).then(function () {
            RESULT = { s1: s1, s2: s2, folded: folded, s3: s3, s4: state(), cycleDom: LLANE.rows['turn:lead-r1'].box.children.length };
          });
        """)
        assert r["s1"] == ["chat#1:open"]
        assert r["s2"] == ["chat#1:folded", "lead-r1:open"]                  # not two "newest" blocks
        assert r["folded"] == {"dom": 0, "rowOpen": False, "excerpt": "you ▸ message 1", "promptKept": "you ▸ message 1",
                               "replyKept": "Claude ▸ hello"}               # kept for reopening, not shown
        assert r["s3"] == ["chat#1:folded", "lead-r1:open"]
        assert r["s4"] == ["chat#1:folded", "lead-r1:folded", "chat#30:open"] and r["cycleDom"] == 0

    def test_the_arbiters_choices_and_running_blocks_are_respected(self):
        r = _run_68b(self.SETUP + r"""
          LEAD.conv = { id: 'c-1', turns: [turn(1, 'ok', { reply: 'one', finished_at: 'x' }), turn(2, 'ok', { reply: 'two', finished_at: 'y' })] };
          renderLeadTimeline();
          LEAD.msgRows['msg:c-1:1'].openBtn.ls = null;
          var one = LEAD.msgRows['msg:c-1:1'], two = LEAD.msgRows['msg:c-1:2'];
          one.userOpened = true; openChatBlock(one);                                   // he opened the old one…
          two.userClosed = true; foldChatBlock(two, false);                            // …and closed the newest
          upsertRow(LLANE, cyc('lead-r1', 'running', '40')); applyLeadPolicy(); renderLeadTimeline();
          var RESULT = { after: state() };
          foldBlock(LLANE.rows['turn:lead-r1'], true);                                  // a refresh may not fold a running block
          RESULT.running = LLANE.rows['turn:lead-r1'].folded;
        """)
        assert r["after"] == ["chat#1:open", "chat#2:folded", "lead-r1:open"] and r["running"] is False


class TestChecksStayClosed:
    def test_a_closed_running_check_is_not_reopened_by_refreshes_or_late_frames(self):
        r = _run_68b(TestTurnBlocks.SETUP + r"""
          var lens = item('turn:lens', 'reviewer', 'panel_lens', 'running', '2026-01-01T00:05:00+00:00', 1, { detail: 'scope' });
          var gate = item('turn:gate-r1', 'gatekeeper', 'gate', 'finished', '2026-01-01T00:01:00+00:00', 1, { raw_status: 'pass' });
          [lens, gate].forEach(function (it) { upsertRow(CHECKS, it); }); renderChecks();
          var rec = CHECKS.rows['turn:lens'];
          var idle = { folded: rec.folded, key: rec.streamKey, sources: SOURCES.length };         // running, but not selected: no stream
          toggleCheck('turn:lens');
          var src = SOURCES[SOURCES.length - 1]; emit(src, 'line', { id: 1, text: 'lens 1' });
          var open = { folded: rec.folded, stream: streamOf(rec) };
          var late = STREAMS['log:lens'].handlers.line['checks:turn:lens'];
          toggleCheck('turn:lens');                                                          // the arbiter closes it
          for (var i = 0; i < 3; i++) { upsertRow(CHECKS, lens); renderChecks(); late({ id: 10 + i, text: 'late ' + i }); }   // refreshes + late frames
          var closed = { folded: rec.folded, open: CHECK_OPEN, dom: rec.box.children.length, lines: rec.lines.length, key: rec.streamKey,
                         logHidden: $('checks-log').classList.contains('hidden') };
          // selecting another run folds the previous one; a cycle change folds whatever was open
          toggleCheck('turn:lens'); toggleCheck('turn:gate-r1');
          var switched = { lens: rec.folded, lensKey: rec.streamKey, open: CHECK_OPEN };
          var RESULT = {};
          DONE = Promise.resolve().then(function () { return Promise.resolve(); }).then(function () {
            var g = CHECKS.rows['turn:gate-r1']; var gateOpen = streamOf(g);
            CYCLE_ID = 'next_plan'; setLaneCycle(CYCLE_ID); renderChecks();
            RESULT = { idle: idle, open: open, closed: closed, switched: switched, gateOpen: gateOpen,
                       cycleChange: { open: CHECK_OPEN, gateFolded: g.folded, gateDom: g.box.children.length, stripHidden: $('lane-checks').classList.contains('hidden') } };
          });
        """)
        assert r["idle"] == {"folded": True, "key": None, "sources": 0}
        assert r["open"] == {"folded": False, "stream": ["lens 1"]}
        assert r["closed"] == {"folded": True, "open": None, "dom": 0, "lines": 0, "key": None, "logHidden": True}
        assert r["switched"] == {"lens": True, "lensKey": None, "open": "turn:gate-r1"}
        assert len(r["gateOpen"]) == 1 and "left no log" in r["gateOpen"][0]
        assert r["cycleChange"] == {"open": None, "gateFolded": True, "gateDom": 0, "stripHidden": True}


class TestAGateNeverAsksForAStream:
    def test_repeated_refreshes_of_an_open_running_gate_in_checks_and_in_the_flat_list(self):
        """impl review r2: the no-turn-log line guarded one path; the next refresh
        took openBlock's already-open fast path (and the flat list its own) and
        requested /api/activity/log/<gate stem>/events — a 404."""
        r = _run_68b(TestTurnBlocks.SETUP + r"""
          var gate = item('turn:gate-r1', 'gatekeeper', 'gate', 'running', '2026-01-01T00:01:00+00:00', 1);
          upsertRow(CHECKS, gate); upsertRow(ACT, gate); renderChecks();
          toggleCheck('turn:gate-r1');
          var first = { sources: SOURCES.length, fetches: FETCHES.length, checks: streamOf(CHECKS.rows['turn:gate-r1']).length };
          for (var i = 0; i < 4; i++) { upsertRow(CHECKS, gate); upsertRow(ACT, gate); renderChecks(); }      // the next activity refreshes
          openBlock(ACT.rows['turn:gate-r1'], false); openBlock(ACT.rows['turn:gate-r1'], false);             // and the flat list's own open
          var running = { sources: SOURCES.map(function (x) { return x.url; }), fetches: FETCHES.slice(),
                          checks: streamOf(CHECKS.rows['turn:gate-r1']), act: streamOf(ACT.rows['turn:gate-r1']) };
          // it finishes: one read of its own log per open block, still no stream (Phase 93)
          var done = item('turn:gate-r1', 'gatekeeper', 'gate', 'finished', '2026-01-01T00:01:00+00:00', 1, { raw_status: 'pass' });
          upsertRow(CHECKS, done); upsertRow(ACT, done); renderChecks(); openBlock(ACT.rows['turn:gate-r1'], false);
          var RESULT = { first: first, running: running, finished: { sources: SOURCES.length, fetches: FETCHES.slice(), checks: streamOf(CHECKS.rows['turn:gate-r1']).length,
                                                                      act: streamOf(ACT.rows['turn:gate-r1']).length, key: CHECKS.rows['turn:gate-r1'].streamKey } };
        """)
        assert r["first"] == {"sources": 0, "fetches": 0, "checks": 1}
        assert r["running"]["sources"] == [] and r["running"]["fetches"] == []
        assert r["running"]["checks"] == r["running"]["act"] == ["The test output appears here when the pre-check ends."]
        assert r["finished"] == {"sources": 0, "fetches": ["/api/tail?kind=gate&stem=gate-r1&lines=2000"] * 2, "checks": 1, "act": 1, "key": None}


class TestLeadLaneTurnoverInARealBrowser:
    def test_a_long_finished_chat_folds_to_one_line_under_a_newer_chat_and_a_newer_cycle_turn(self):
        r = _run_lanes_in_chromium(TestLanesInARealBrowser.MEASURE + r"""
          CYCLE_ID = 'feat_impl'; setLaneCycle(CYCLE_ID);
          LEAD.cfg = { ok: true, agent: 'Claude' };
          var reply = []; for (var i = 0; i < 99; i++) reply.push('reply line ' + i);
          LEAD.conv = { id: 'c-1', turns: [{ n: 1, ts: '2026-01-01T00:10:00+00:00', user_text: 'a long question\nwith a second line', status: 'ok',
                                             reply: reply.join('\n'), finished_at: '2026-01-01T00:11:00+00:00' }] };
          renderLeadTimeline();
          var one = LEAD.msgRows['msg:c-1:1'];
          function shape(rec) { return { h: Math.round(rec.row.getBoundingClientRect().height), reply: getComputedStyle(rec.closeEl).display, prompt: getComputedStyle(rec.promptEl).display,
                                         excerpt: getComputedStyle(rec.excerptEl).display }; }
          var openShape = shape(one);
          // (a) another chat follows
          LEAD.conv.turns.push({ n: 2, ts: '2026-01-01T00:20:00+00:00', user_text: 'next', status: 'running' });
          renderLeadTimeline();
          var underChat = shape(one), two = LEAD.msgRows['msg:c-1:2'];
          // (b) a cycle turn follows the chats
          LEAD.conv.turns[1] = { n: 2, ts: '2026-01-01T00:20:00+00:00', user_text: 'next', status: 'ok', reply: 'short', finished_at: '2026-01-01T00:21:00+00:00' };
          renderLeadTimeline();
          upsertRow(LLANE, { id: 'turn:lead-r1', kind: 'cycle', role: 'lead', agent: 'Claude', status: 'running', started_at: '2026-01-01T00:30:00+00:00',
                             round: 1, phase: 'feat', type: 'impl', stem: 'lead-r1', ref: { log: 'x' }, age_s: 1 });
          applyLeadPolicy();
          var underCycle = { one: shape(one), two: shape(two), cycleOpen: !LLANE.rows['turn:lead-r1'].folded };
          // reopening brings the kept prompt and reply back, once
          one.openBtn.click();
          var RESULT = { openShape: openShape, underChat: underChat, underCycle: underCycle, reopened: shape(one), replyText: one.closeEl.textContent.split('\n').length };
        """)
        assert r["openShape"]["h"] > 1500 and r["openShape"]["reply"] == "block" and r["openShape"]["excerpt"] == "none"
        for folded in (r["underChat"], r["underCycle"]["one"], r["underCycle"]["two"]):
            assert folded["h"] < 45 and folded["reply"] == "none" and folded["prompt"] == "none" and folded["excerpt"] != "none", folded
        assert r["underCycle"]["cycleOpen"] is True
        assert r["reopened"]["h"] > 1500 and r["reopened"]["reply"] == "block" and r["replyText"] == 99
