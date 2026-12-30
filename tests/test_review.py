"""Phase 99: `tagteam review`, the lead's own session runs the reviewer.

The reviewer is a real process that follows a script (`steps.json`, one step per start)."""

from __future__ import annotations

import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from tagteam import cli, controls, cycle, db, gatekeeper, procs, questions, review, watcher
from tagteam import headless as h
from tagteam.config import read_config, reviewer_runs_inline, validate_config
from tagteam.state import read_state, write_state
from tests.test_headless import REPO, _engine, fake_path, project  # noqa: F401

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
NOTES: list[str] = []
LONG = "Which database should the plan use? " + "Postgres or SQLite, and here is why it matters. " * 20 + "END-OF-QUESTION"

AGENT = r'''
import json, os, subprocess, sys, time
root = sys.argv[1]
prompt = sys.stdin.buffer.read().decode("utf-8")
f = os.path.join(root, "agent.n")
n = int(open(f).read()) if os.path.exists(f) else 0
open(f, "w").write(str(n + 1))
open(os.path.join(root, "prompt-%d.txt" % n), "w", encoding="utf-8").write(prompt)
open(os.path.join(root, "agent.pid"), "w").write(str(os.getpid()))
step = json.load(open(os.path.join(root, "steps.json")))[n]
def cycle(*a):
    subprocess.run([sys.executable, "-m", "tagteam", "cycle", "add", "--phase", "feat-x", "--type", "plan", *a],
                   cwd=root, check=True, stdout=subprocess.DEVNULL)
if step.get("amend"):
    cycle("--role", "lead", "--action", "AMEND", "--round", str(step.get("round", 1)), "--updated-by", "Claude", "--content", "one more thing")
if step.get("pause"):
    subprocess.run([sys.executable, "-m", "tagteam", "pause", "--by", "greg", "--reason", "lunch"], cwd=root, check=True, stdout=subprocess.DEVNULL)
if step.get("do"):
    cycle("--role", "reviewer", "--action", step["do"][0], "--round", str(step.get("round", 1)), "--updated-by", "Codex", "--content", step["do"][1])
if step.get("say") is not None:
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "working on it"}}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": step["say"]}}), flush=True)
time.sleep(step.get("sleep", 0))
sys.exit(step.get("exit", 0))
'''


@pytest.fixture
def proj(project, fake_path, tmp_path, monkeypatch):  # noqa: F811
    src = tmp_path / "scripted.py"
    src.write_text(AGENT)
    if os.name == "nt":
        (fake_path / "codex.cmd").write_text(f'@echo off\r\n"{sys.executable}" "{src}" "{project}"\r\n')
    else:
        (fake_path / "codex").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{src}" "{project}"\n')
        (fake_path / "codex").chmod(0o755)
    monkeypatch.setattr(watcher, "other_live_watcher", lambda *_: None)      # the process scan sees the developer's own
    monkeypatch.setattr(watcher, "_install_sigterm_as_interrupt", lambda: None)
    NOTES.clear()
    monkeypatch.setattr(watcher, "notify_macos", lambda t, m: NOTES.append(m))
    cycle.init_cycle("feat-x", "plan", "Claude", "Codex", "initial", str(project), updated_by="Claude")
    yield project


def steps(root, *s):
    (root / "steps.json").write_text(json.dumps(list(s)))
    (root / "agent.n").unlink(missing_ok=True)


def run(root, *args, stdin="") -> tuple[int, str]:
    out = io.StringIO()
    rc = review.review_command(list(args), project_root=root, out=out, stdin=io.StringIO(stdin))
    text = out.getvalue()
    if "--question" not in args:
        assert text.strip().splitlines()[-1].startswith("review: " + review.WORDS[rc]), text
    return rc, text


def starts(root) -> int:
    f = root / "agent.n"
    return int(f.read_text()) if f.exists() else 0


def prompt(root, n) -> str:
    return (root / f"prompt-{n}.txt").read_text(encoding="utf-8")


def notes_block(text: str) -> str:
    """The arbiter's notes in a prompt: from their header to the next one."""
    parts = text.split("\n" + h.INTERJECTIONS_HEADER + "\n", 1)      # the contract mentions it within a line
    return parts[1].split("\n=== ", 1)[0] if len(parts) == 2 else ""


def rows(root) -> list[dict]:
    conn = db.connect(project_dir=str(root))
    try:
        return questions.answers(conn, "feat-x", "plan")
    finally:
        conn.close()


def qid(root) -> str:
    return questions.current(root).id


def entries(root) -> list[dict]:
    return questions.entries(root, "feat-x", "plan")


def submit(root, n):
    cycle.add_round("feat-x", "plan", "lead", "SUBMIT_FOR_REVIEW", n, f"try {n}", str(root), updated_by="Claude")


def reject(root, n):
    cycle.add_round("feat-x", "plan", "reviewer", "REQUEST_CHANGES", n, f"no {n}", str(root), updated_by="Codex")


def to_the_limit(root) -> int:
    """Four rejections and a fifth submission; the round it is on."""
    for n in range(1, 5):
        reject(root, n)
        submit(root, n + 1)
    return 5


ASK = {"say": LONG}
ASK_RECORDED = {"do": ["NEED_HUMAN", LONG]}
APPROVE = {"do": ["APPROVE", "fine"]}


# ---------------------------------------------------------------------------
class TestAQuestionReachesTheArbiter:
    @pytest.mark.parametrize("ask", [ASK, ASK_RECORDED, {"do": ["ESCALATE", LONG]}], ids=["said", "need-human", "escalate"])
    def test_shown_whole_answered_here_and_delivered(self, proj, ask):
        steps(proj, ask, APPROVE)
        rc, out = run(proj)
        assert rc == review.NEEDS_ARBITER and LONG.strip() in out and qid(proj) in out and NOTES == ["The reviewer needs you"]
        assert len(entries(proj)) == (1 if ask is ASK else 2)          # nothing was recorded for the reviewer
        assert run(proj)[0] == review.NEEDS_ARBITER and starts(proj) == 1   # it does not start over the question

        rc, out = run(proj, "--answer", qid(proj), "--by", "greg", "Use", "SQLite.")
        assert rc == review.APPROVED and "answer: stored" in out and starts(proj) == 2
        block = notes_block(prompt(proj, 1))
        assert "ARBITER ANSWER by greg to q-" in block and "Use SQLite." in block
        assert ("END-OF-QUESTION" in block) == (ask is ASK)            # a recorded one is in the round tail
        assert h.read_pause(proj) is None and rows(proj)[0]["delivered_ts"]

    def test_words_are_not_a_verdict(self, proj):
        steps(proj, {"say": "Looks good, approved."})
        rc, out = run(proj)
        assert rc == review.NEEDS_ARBITER and "without recording a verdict" in out and "Looks good, approved." in out
        assert len(entries(proj)) == 1 and read_state(str(proj))["status"] == "ready"

    def test_silence_is_a_failure(self, proj):
        steps(proj, {})
        rc, out = run(proj)
        assert rc == review.FAILED and "No verdict is recorded" in out and questions.current(proj) is None

    def test_the_answer_may_come_on_stdin(self, proj):
        steps(proj, ASK, APPROVE)
        run(proj)
        assert run(proj, "--answer", qid(proj), stdin='it\'s "SQLite"\n')[0] == 0
        assert 'it\'s "SQLite"' in notes_block(prompt(proj, 1))

    @pytest.mark.parametrize("ask", [ASK, ASK_RECORDED], ids=["said", "recorded"])
    def test_two_in_one_round_and_a_late_answer_to_the_first(self, proj, ask):
        steps(proj, ask, {**ask, "say": "Q2?"} if ask is ASK else {"do": ["NEED_HUMAN", "Q2?"]}, APPROVE)
        with patch.object(h, "_stamp", lambda: "20260101T000000Z"):      # both attempts in one second
            run(proj)
            first = qid(proj)
            rc, _ = run(proj, "--answer", first, "A1")
            assert rc == review.NEEDS_ARBITER
            second = qid(proj)
            assert second != first and len(list((proj / ".tagteam/turns").glob("*.log"))) == 2
            rc, out = run(proj, "--answer", first, "A1 again")
            assert rc == review.REFUSED and "already stored" in out and starts(proj) == 2
            rc, out = run(proj, "--answer", "q-00000000", "for something else")
            assert rc == review.REFUSED and "not stored" in out and second in out and "Q2?" in out
            assert len(rows(proj)) == 1
            assert run(proj, "--answer", second, "A2")[0] == 0
        assert "A2" in notes_block(prompt(proj, 2))

    def test_an_amendment_changes_the_id(self, proj):
        steps(proj, ASK, APPROVE)
        run(proj)
        old = qid(proj)
        cycle.add_round("feat-x", "plan", "lead", "AMEND", 1, "more", str(proj), updated_by="Claude")
        rc, out = run(proj, "--answer", old, "yes")
        assert rc == review.REFUSED and "amended" in out and qid(proj) in out and qid(proj) != old and not rows(proj)
        assert run(proj, "--answer", qid(proj), "yes")[0] == 0

    def test_a_cycle_that_starts_over_does_not_revive_anything(self, proj):
        steps(proj, ASK, APPROVE)
        run(proj)
        old = qid(proj)
        controls.store_answer(proj, text="old", by="greg", to="reviewer", state={}, phase="feat-x", ctype="plan", round_=1,
                              answer={"question": old, "event": "x", "born": questions.born(entries(proj)), "round": 1, "entries": 1})
        h.clear_pause(proj)
        for f in (proj / "docs/handoffs").glob("feat-x_plan*"):
            f.unlink()
        cycle.init_cycle("feat-x", "plan", "Claude", "Codex", "again", str(proj), updated_by="Claude")
        assert questions.current(proj) is None
        assert run(proj)[0] == 0 and notes_block(prompt(proj, 1)) == ""


# ---------------------------------------------------------------------------
class TestPauses:
    def test_a_pause_during_the_run_survives_and_so_does_the_question(self, proj):
        steps(proj, {**ASK, "pause": True}, APPROVE)
        rc, out = run(proj)
        p = h.read_pause(proj)
        assert rc == review.NEEDS_ARBITER and "tagteam resume" in out
        assert p["by"] == "greg" and p["reason"] == "lunch" and p["previous"]["outcome"] == "no_round"
        rc, out = run(proj, "--answer", qid(proj), "yes")
        assert rc == review.REFUSED and "not stored" in out and not rows(proj) and h.read_pause(proj)["pause_id"] == p["pause_id"]
        assert controls.resume_command([], project_root=proj, out=io.StringIO()) == 0
        assert run(proj, "--question") [0] == review.NEEDS_ARBITER
        assert run(proj, "--answer", qid(proj), "yes")[0] == 0

    def test_a_pause_that_replaces_ours_while_answering(self, proj):
        steps(proj, ASK, APPROVE)
        run(proj)
        real = h.claim_turn_slot

        def claim(*a, **k):
            controls.pause_command(["--by", "greg"], project_root=proj, out=io.StringIO())
            return real(*a, **k)
        with patch.object(h, "claim_turn_slot", claim):
            rc, out = run(proj, "--answer", qid(proj), "yes")
        assert rc == review.REFUSED and "not stored" in out and not rows(proj) and starts(proj) == 1
        assert h.read_pause(proj)["by"] == "greg" and h.read_inflight(proj) is None

    def test_the_rules(self, proj):
        h.write_pause(proj, {"reason": "turn 1"})
        one = h.read_pause(proj)["pause_id"]
        assert h.clear_pause(proj, expect="other") is False and h.read_pause(proj)["pause_id"] == one
        controls.pause_command(["--by", "greg"], project_root=proj, out=io.StringIO())
        assert h.read_pause(proj)["previous"]["reason"] == "turn 1" and h.clear_pause(proj, expect=one) is False
        h.write_pause(proj, {"reason": "turn 2", "outcome": "timeout"})
        p = h.read_pause(proj)
        assert p["by"] == "greg" and p["previous"]["reason"] == "turn 2"
        controls.pause_command(["--by", "greg"], project_root=proj, out=io.StringIO())
        assert h.read_pause(proj)["previous"]["reason"] == "turn 2"
        h.pause_path(proj).write_text(json.dumps({"reason": "from an older version"}))
        assert h.clear_pause(proj, expect="x") is False and h.clear_pause(proj) is True

    def test_the_engines_retry_keeps_an_operators_pause(self, proj):
        steps(proj, {"exit": 3, "pause": True}, APPROVE)
        with patch("tagteam.fingerprint.repo_fingerprint", lambda *_: "same"):
            res = _engine(proj, retries=1).run_owed_turn(read_state(str(proj)))
        assert res.outcome == h.OUTCOME_NONZERO and starts(proj) == 1 and h.read_pause(proj)["by"] == "greg"


# ---------------------------------------------------------------------------
class TestTheAnswerIsStoredOnce:
    def test_the_slot_is_taken_between_the_checks_and_the_claim(self, proj):
        steps(proj, ASK, APPROVE)
        run(proj)
        with patch.object(h, "claim_turn_slot", side_effect=h.SlotBusy({"kind": "conversation"}, "a chat is running")):
            rc, out = run(proj, "--answer", qid(proj), "yes")
        assert rc == review.REFUSED and "not stored" in out and "a chat is running" in out and not rows(proj)

    @pytest.mark.parametrize("ask", [ASK, ASK_RECORDED], ids=["said", "recorded"])
    def test_a_failed_start_after_storing(self, proj, ask):
        steps(proj, ask, APPROVE)
        run(proj)
        q = qid(proj)
        with patch.object(h.subprocess, "Popen", side_effect=OSError("no more processes")):
            rc, out = run(proj, "--answer", q, "yes")
        assert rc == review.FAILED and "answer: stored" in out and h.read_inflight(proj) is None
        rc, out = run(proj, "--answer", q, "yes")
        assert rc == review.REFUSED and "already stored" in out and len(rows(proj)) == 1
        assert run(proj)[0] == review.REFUSED                          # that failure paused dispatch
        controls.resume_command([], project_root=proj, out=io.StringIO())
        assert run(proj)[0] == 0 and "yes" in notes_block(prompt(proj, 1)) and len(rows(proj)) == 1

    @pytest.mark.parametrize("ask", [ASK, ASK_RECORDED], ids=["said", "recorded"])
    def test_killed_after_storing(self, proj, ask):
        """Before the re-arm, or before the pause is removed: the next review finishes it."""
        steps(proj, ask, APPROVE)
        run(proj)
        where = (cycle, "rearm") if ask is ASK_RECORDED else (h, "clear_pause")
        with patch.object(*where, side_effect=SystemExit("killed")), pytest.raises(SystemExit):
            run(proj, "--answer", qid(proj), "yes")
        assert len(rows(proj)) == 1 and starts(proj) == 1
        rc, out = run(proj, "--question")
        assert rc == 0 and "is answered" in out
        assert run(proj)[0] == 0 and "yes" in notes_block(prompt(proj, 1)) and len(rows(proj)) == 1

    KILLS = {"state": "_derive_top_level_state", "db": "_shadow_db_after_cycle_write", "export": "_auto_export_cycle_md"}

    def _killed_in_rearm(self, proj, where, ask=ASK_RECORDED):
        steps(proj, ask, APPROVE)
        run(proj)
        q = qid(proj)
        with patch.object(cycle, self.KILLS[where], side_effect=SystemExit("killed")), pytest.raises(SystemExit):
            run(proj, "--answer", q, "ONCE-ONLY")
        assert len(rows(proj)) == 1 and starts(proj) == 1
        h.inflight_path(proj).unlink(missing_ok=True)
        return q

    @pytest.mark.parametrize("ask", [ASK_RECORDED, {"do": ["ESCALATE", LONG]}], ids=["need-human", "escalate"])
    @pytest.mark.parametrize("where", list(KILLS))
    def test_killed_while_handing_the_turn_over(self, proj, where, ask):
        q = self._killed_in_rearm(proj, where, ask)
        rc, out = run(proj, "--question")
        assert rc == 0 and f"{q} is answered" in out
        rc, out = run(proj, "--answer", q, "ONCE-ONLY")
        assert rc == review.REFUSED and "already stored" in out and starts(proj) == 1
        rc, out = run(proj)
        assert rc == 0 and "answer: stored" in out, out
        assert starts(proj) == 2 and notes_block(prompt(proj, 1)).count("ONCE-ONLY") == 1
        assert len(rows(proj)) == 1 and rows(proj)[0]["delivered_ts"]
        assert cycle.read_status("feat-x", "plan", str(proj))["state"] == "approved"

    @pytest.mark.parametrize("where", ["state", "db"])
    def test_that_repair_waits_for_an_operators_pause(self, proj, where):
        self._killed_in_rearm(proj, where)
        before = read_state(str(proj))
        controls.pause_command(["--by", "greg"], project_root=proj, out=io.StringIO())
        rc, out = run(proj)
        assert rc == review.REFUSED and "tagteam resume" in out and read_state(str(proj)) == before
        controls.resume_command([], project_root=proj, out=io.StringIO())
        assert run(proj)[0] == 0 and "ONCE-ONLY" in notes_block(prompt(proj, 1))

    def test_that_repair_leaves_a_later_change_alone(self, proj):
        self._killed_in_rearm(proj, "state")
        write_state({**read_state(str(proj)), "status": "aborted"}, str(proj))
        before = read_state(str(proj))
        rc, out = run(proj)
        assert rc == review.REFUSED and "aborted" in out and read_state(str(proj)) == before and starts(proj) == 1

    def test_no_repair_for_the_answer_to_another_question(self, proj):
        self._killed_in_rearm(proj, "state")
        conn = db.connect(project_dir=str(proj))
        observed = json.loads(rows(proj)[0]["observed_state"])
        observed["answer"]["event"] = "feat-x|plan|1|reviewer|NEED_HUMAN|another time"
        conn.execute("UPDATE interjections SET observed_state = ?", (json.dumps(observed),))
        conn.commit()
        conn.close()
        assert run(proj)[0] == review.REFUSED and starts(proj) == 1

    def test_refusals_store_nothing(self, proj):
        assert "nothing is waiting" in run(proj, "--answer", "q-12345678", "yes")[1]
        steps(proj, ASK)
        run(proj)
        assert "no text" in run(proj, "--answer", qid(proj))[1]
        lock = watcher.acquire_watcher_lock(proj, "headless")
        try:
            rc, out = run(proj, "--answer", qid(proj), "yes")
        finally:
            lock.release()
        assert rc == review.REFUSED and "another watcher" in out and "not stored" in out and not rows(proj)

    def test_notes_that_cannot_be_read_stop_the_start(self, proj):
        steps(proj, ASK, APPROVE)
        run(proj)
        with patch.object(db, "pending_interjections_for", side_effect=RuntimeError("locked")):
            rc, out = run(proj, "--answer", qid(proj), "yes")
        assert rc == review.FAILED and "answer: stored" in out and "not started" in out
        with patch.object(db, "pending_interjections_for", return_value=[]):
            assert "is not among the notes" in run(proj)[1]
        assert starts(proj) == 1 and h.read_inflight(proj) is None
        assert run(proj)[0] == 0 and "yes" in notes_block(prompt(proj, 1))


# ---------------------------------------------------------------------------
class TestAnAnswerEnds:
    def _answered_then_rejected_badly(self, proj, n):
        """The answered review records REQUEST_CHANGES and exits with an error: nothing is stamped as delivered."""
        steps(proj, ASK, {"do": ["REQUEST_CHANGES", "no"], "round": n, "exit": 3}, APPROVE)
        run(proj, *(["--allow-one-more"] if n == 5 else []))
        rc, out = run(proj, "--answer", qid(proj), "OLD-ANSWER")
        assert rc == review.FAILED and "IS recorded" in out and rows(proj)[0]["delivered_ts"] is None
        controls.resume_command([], project_root=proj, out=io.StringIO())
        submit(proj, n + 1)

    def test_not_in_the_next_rounds_prompt(self, proj):
        self._answered_then_rejected_badly(proj, 1)
        assert rows(proj)[0]["retired_ts"] is None                     # as if killed before the bookkeeping
        steps(proj, {"do": ["APPROVE", "ok"], "round": 2})
        assert run(proj)[0] == 0 and "OLD-ANSWER" not in notes_block(prompt(proj, 0))
        assert rows(proj)[0]["retired_ts"]

    def test_no_permission_at_the_limit(self, proj):
        to_the_limit(proj)
        self._answered_then_rejected_badly(proj, 5)
        rc, out = run(proj)
        assert rc == review.NEEDS_ARBITER and "5 times" in out

    def test_a_panel_does_not_get_it_either(self, proj):
        self._answered_then_rejected_badly(proj, 1)
        from tagteam import panel
        sub = gatekeeper.current_submission(str(proj))
        ctx = panel.build_lens_context(str(proj), sub, panel.load_spec(str(proj)))
        assert ctx["interjections"] == []

    def test_the_rule(self):
        r = [{"role": "lead", "round": 1, "ts": "T", "action": "SUBMIT_FOR_REVIEW"}]
        a = {"born": "T", "round": 1, "entries": 1}
        assert questions.is_live(a, r) and questions.is_live(a, r + [{"role": "lead", "round": 1, "action": "AMEND"}])
        assert not questions.is_live(a, r + [{"role": "reviewer", "round": 1}])
        assert not questions.is_live(a, r + [{"role": "lead", "round": 2}])
        assert not questions.is_live({**a, "born": "U"}, r) and not questions.is_live({**a, "entries": 2}, r)
        assert not questions.is_live(a, [])


# ---------------------------------------------------------------------------
class TestTheLimit:
    def test_stop_one_more_stop_again(self, proj):
        n = to_the_limit(proj)
        steps(proj, {"do": ["REQUEST_CHANGES", "no"], "round": n})
        rc, out = run(proj)
        assert rc == review.NEEDS_ARBITER and "4 times" in out and starts(proj) == 0
        assert run(proj, "--question")[0] == review.NEEDS_ARBITER
        assert run(proj, "--allow-one-more", "--by", "greg")[0] == review.LEADS_TURN
        submit(proj, n + 1)
        assert run(proj)[0] == review.NEEDS_ARBITER and starts(proj) == 1

    @pytest.mark.parametrize("said", [True, False])
    def test_a_question_there_needs_no_second_permission(self, proj, said):
        n = to_the_limit(proj)
        steps(proj, ASK if said else {**ASK_RECORDED, "round": n}, {"exit": 3}, {"do": ["REQUEST_CHANGES", "no"], "round": n})
        rc, out = run(proj, "--allow-one-more")
        assert rc == review.NEEDS_ARBITER and "beyond the limit of 4" in out
        assert run(proj, "--answer", qid(proj), "yes")[0] == review.FAILED       # still permitted after this
        controls.resume_command([], project_root=proj, out=io.StringIO())
        assert run(proj)[0] == review.LEADS_TURN and "yes" in notes_block(prompt(proj, 2))
        submit(proj, n + 1)
        assert run(proj)[0] == review.NEEDS_ARBITER and starts(proj) == 3

    @pytest.mark.parametrize("args", [[], ["--allow-one-more"]], ids=["plain", "one-more"])
    def test_another_submission_before_the_claim(self, proj, args):
        n = to_the_limit(proj) if args else 1
        steps(proj, {"do": ["APPROVE", "ok"], "round": n + 1})
        real, done = h.claim_turn_slot, []

        def claim(*a, **k):
            if not done:
                done.append(1)
                reject(proj, n)
                submit(proj, n + 1)
            return real(*a, **k)
        with patch.object(h, "claim_turn_slot", claim):
            rc, out = run(proj, *args)
        assert rc == review.REFUSED and "the submission changed" in out and f"now feat-x_plan is at r{n + 1}" in out
        assert starts(proj) == 0 and h.read_inflight(proj) is None and h.read_pause(proj) is None
        conn = db.connect(project_dir=str(proj))
        try:
            used = conn.execute("SELECT COUNT(*) FROM diagnostics WHERE kind = 'review_limit_extended'").fetchone()[0]
        finally:
            conn.close()
        assert used == 0
        assert run(proj)[0] == (review.NEEDS_ARBITER if args else 0)       # the permission was not carried over

    @pytest.mark.parametrize("args", [[], ["--allow-one-more"]], ids=["plain", "one-more"])
    def test_an_amendment_before_the_claim_is_the_same_submission(self, proj, args):
        n = to_the_limit(proj) if args else 1
        steps(proj, {"do": ["APPROVE", "ok"], "round": n})
        real = h.claim_turn_slot

        def claim(*a, **k):
            cycle.add_round("feat-x", "plan", "lead", "AMEND", n, "LATE-NEWS", str(proj), updated_by="Claude")
            return real(*a, **k)
        with patch.object(h, "claim_turn_slot", claim):
            assert run(proj, *args)[0] == 0
        assert "LATE-NEWS" in prompt(proj, 0)

    def test_what_does_not_count(self, proj):
        for n in range(1, 5):
            cycle.add_round("feat-x", "plan", "reviewer", "ESCALATE", n, "hm", str(proj), updated_by="Codex")
            cycle.add_ruling("feat-x", "plan", "REQUEST_CHANGES", "do it", "greg", str(proj))
            submit(proj, n + 1)
        steps(proj, {"do": ["APPROVE", "ok"], "round": 5})
        assert run(proj)[0] == 0


# ---------------------------------------------------------------------------
class TestResults:
    def test_changes_requested(self, proj):
        steps(proj, {"do": ["REQUEST_CHANGES", LONG]})
        rc, out = run(proj)
        assert rc == review.LEADS_TURN and LONG.strip() in out and out.strip().endswith("review: changes-requested feat-x_plan r1")
        rc, out = run(proj)
        assert rc == review.REFUSED and "not the reviewer's turn" in out and NOTES == []

    def test_stale_rounds_that_escalate(self, proj):
        steps(proj, {"do": ["REQUEST_CHANGES", "same"]})
        with patch.object(cycle, "STALE_ROUND_LIMIT", 10):
            real = cycle.read_status

            def escalated(*a, **k):
                return {**(real(*a, **k) or {}), "state": "escalated", "ready_for": "human"} if starts(proj) else real(*a, **k)
            with patch.object(cycle, "read_status", escalated):
                rc, out = run(proj)
        assert rc == review.NEEDS_ARBITER and "same" in out

    @pytest.mark.parametrize("bad", [{"exit": 3}, {"sleep": 30}], ids=["exit", "timeout"])
    def test_a_verdict_before_a_failure_is_reported_and_not_run_again(self, proj, bad):
        steps(proj, {**APPROVE, **bad})
        real = h.HeadlessEngine.validate

        def short(self, *a):
            self.timeout_s = 3.0
            return real(self, *a)
        with patch.object(h.HeadlessEngine, "validate", short):
            rc, out = run(proj)
        assert rc == review.FAILED and "IS recorded" in out and "APPROVE by Codex" in out
        controls.resume_command([], project_root=proj, out=io.StringIO())
        assert run(proj)[0] == review.REFUSED and starts(proj) == 1

    def test_an_amendment_during_the_review_is_said(self, proj):
        steps(proj, {**APPROVE, "amend": True})
        rc, out = run(proj)
        assert rc == 0 and "may not cover the amendment" in out

    def test_a_cycle_that_moved_on(self, proj):
        steps(proj, {"do": ["REQUEST_CHANGES", "no"]})
        real = review._Run.outcome

        def late(self, result):
            submit(proj, 2)
            return real(self, result)
        with patch.object(review._Run, "outcome", late):
            rc, out = run(proj)
        assert rc == review.FAILED and "moved on" in out


# ---------------------------------------------------------------------------
class TestBeforeTheStart:
    def _while_building(self, monkeypatch, act):
        real, done = h.compose_prompt, []

        def compose(**k):
            if not done:
                done.append(1)
                act()
            return real(**k)
        monkeypatch.setattr(h, "compose_prompt", compose)

    def test_an_amendment_is_in_the_prompt(self, proj, monkeypatch):
        steps(proj, APPROVE)
        self._while_building(monkeypatch, lambda: cycle.add_round("feat-x", "plan", "lead", "AMEND", 1, "LATE-NEWS", str(proj),
                                                                  updated_by="Claude"))
        rc, out = run(proj)
        assert rc == 0 and starts(proj) == 1 and "LATE-NEWS" in prompt(proj, 0) and "may not cover" not in out

    def test_entries_that_keep_arriving_leave_the_turn_owed(self, proj, monkeypatch):
        steps(proj, APPROVE)
        real = h.compose_prompt

        def compose(**k):
            cycle.add_round("feat-x", "plan", "lead", "AMEND", 1, "again", str(proj), updated_by="Claude")
            return real(**k)
        monkeypatch.setattr(h, "compose_prompt", compose)
        eng = _engine(proj)
        assert eng.run_owed_turn(read_state(str(proj))) is None
        assert eng.slot_busy and starts(proj) == 0 and h.read_inflight(proj) is None

    @pytest.mark.parametrize("what", ["pause", "state", "error"])
    def test_nothing_starts_and_the_slot_is_free(self, proj, monkeypatch, what):
        steps(proj, APPROVE)

        def act():
            if what == "pause":
                controls.pause_command(["--by", "greg"], project_root=proj, out=io.StringIO())
            elif what == "state":
                write_state({**read_state(str(proj)), "turn": "lead"}, str(proj))
            else:
                raise RuntimeError("broken template")
        self._while_building(monkeypatch, act)
        rc, out = run(proj)
        assert rc in (review.REFUSED, review.FAILED) and starts(proj) == 0 and h.read_inflight(proj) is None, out
        assert not list((proj / ".tagteam/turns").glob("*.log"))

    def test_confirm_waits_without_the_slot(self, proj, monkeypatch):
        seen = []

        def ask(_):
            seen.append(h.read_inflight(proj))
            raise EOFError
        monkeypatch.setattr("builtins.input", ask)
        assert _engine(proj, confirm=True).run_owed_turn(read_state(str(proj))) is None
        assert seen == [None] and h.read_inflight(proj) is None

    def test_gate_and_panel(self, proj):
        cfg = (proj / "tagteam.yaml").read_text()
        (proj / "tagteam.yaml").write_text(cfg + "gatekeeper:\n  enabled: true\n  on: [plan]\n  tests:\n    command: 'true'\n")
        steps(proj, APPROVE)
        rc, out = run(proj)
        assert rc == review.REFUSED and "tagteam gate run" in out
        (proj / "tagteam.yaml").write_text(cfg + "panel:\n  enabled: true\n  on: [plan]\n")
        rc, out = run(proj)
        assert rc == review.REFUSED and "panel" in out and starts(proj) == 0

    def test_only_the_reviewer_has_to_be_runnable(self, proj, fake_path):  # noqa: F811
        (proj / "tagteam.yaml").write_text("agents:\n  lead:\n    name: somebody\n  reviewer:\n    name: Codex\n")
        steps(proj, APPROVE)
        out = run(proj)[1]
        assert "agents.lead" not in out


# ---------------------------------------------------------------------------
class TestAroundIt:
    def test_question_reads_and_creates_nothing(self, proj, monkeypatch):
        steps(proj, ASK)
        run(proj)
        before = {p: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
        monkeypatch.setenv("TAGTEAM_READ_ONLY", "1")
        rc, out = run(proj, "--question")
        assert rc == review.NEEDS_ARBITER and "END-OF-QUESTION" in out
        after = {p: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
        assert {p for p in after if after[p] != before.get(p)} - {p for p in after if ".db" in p.name} == set()
        assert cli.read_only_refusal(["review", "--question"]) is None
        for bad in ([], ["--answer", "q", "x"], ["--allow-one-more"], ["--question", "--answer", "q"]):
            assert cli.read_only_refusal(["review", *bad])

    @pytest.mark.parametrize("limit", [False, True])
    @pytest.mark.parametrize("base", ["missing", "old"])
    def test_question_leaves_the_database_alone(self, proj, base, limit):
        if limit:
            to_the_limit(proj)
        path = proj / ".tagteam/tagteam.db"
        raw = sqlite3.connect(path)
        raw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        raw.execute("PRAGMA journal_mode = DELETE")
        raw.execute("PRAGMA user_version = 1")
        raw.execute("DROP TABLE interjections")
        raw.commit()
        raw.close()
        if base == "missing":
            path.unlink()

        def files():
            return {p: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
        before = files()
        rc, out = run(proj, "--question")
        assert rc == (review.NEEDS_ARBITER if limit else 0) and ("4 times" if limit else "Nothing is waiting") in out
        assert files() == before and path.exists() == (base == "old")

    def test_a_watcher_is_refused_with_the_reason(self, proj):
        lock = watcher.acquire_watcher_lock(proj, watcher.REVIEW_MODE)
        try:
            text = watcher._refusal(watcher.read_watcher_lock(proj))
        finally:
            lock.release()
        assert "a review is running" in text and "another watcher" not in text

    def test_status_does_not_call_it_a_watcher(self, proj):
        from tagteam import watchlog
        me = os.getpid()
        claim = h.claim_turn_slot(proj, kind="cycle", role="reviewer", fields={
            "stem": "s", "watcher_pid": me, "watcher_ident": procs.identity(me), "pid": me, "child_ident": None, "runner": "review"})
        with patch.object(procs, "list_processes", lambda *_: []):
            text = "\n".join(watchlog.status_lines(proj))
        h.release_turn_slot(claim)
        assert "watcher: not running" in text and "a review is running" in text

    def test_the_setting(self, proj, monkeypatch):
        from tagteam import config
        p = proj / "tagteam.yaml"
        base = p.read_text()
        assert not reviewer_runs_inline(read_config(p))
        for yaml in (True, False):
            monkeypatch.setattr(config, "HAS_YAML", yaml)
            p.write_text(base + "reviewer_runs: inline   # one window\n")
            assert reviewer_runs_inline(read_config(p)) and validate_config(read_config(p)) == []
            p.write_text(base + "reviewer_runs: here\n")
            assert any("reviewer_runs" in e for e in validate_config(read_config(p)))

    @pytest.mark.parametrize("inline", [True, False])
    def test_what_the_gate_says_next(self, proj, inline):
        if inline:
            (proj / "tagteam.yaml").write_text((proj / "tagteam.yaml").read_text() + "reviewer_runs: inline\n")
        out = io.StringIO()
        res = type("R", (), dict(decision=None, event_key="k", status="pass", reason=""))()
        fake = type("S", (), dict(on_submit=True, problems=[], applies_to=lambda self, t: True))()
        with patch.object(gatekeeper, "load_spec", lambda *_: fake), patch.object(gatekeeper, "run_gate", lambda *a, **k: res):
            gatekeeper.on_submit_gate(proj, "feat-x", "plan", reviewer="Codex", out=out, err=io.StringIO())
        assert ("tagteam review" in out.getvalue()) == inline and ("tell Codex" in out.getvalue()) != inline

    def test_only_the_reviewer_is_told_to_record_its_questions(self, proj):
        base = dict(agent_name="x", project_root=proj, state={}, skill_text="", tail_entries=[], tail_n=1)
        assert "record it with NEED_HUMAN" in h.compose_prompt(role="reviewer", **base)
        assert "record it with NEED_HUMAN" not in h.compose_prompt(role="lead", **base)

    @posix
    @pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP", "SIGKILL"])
    def test_stopping_it(self, proj, sig):
        """A stop ends the reviewer and frees the turn. After a kill the turn stays held."""
        steps(proj, {"sleep": 60})
        env = {**os.environ, "PYTHONPATH": str(REPO)}
        p = subprocess.Popen([sys.executable, "-m", "tagteam", "review"], cwd=proj, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
        end = time.monotonic() + 20
        while time.monotonic() < end and not ((proj / "agent.pid").exists() and (h.read_inflight(proj) or {}).get("pid")):
            time.sleep(0.05)
        agent = int((proj / "agent.pid").read_text())
        try:
            p.send_signal(getattr(signal, sig))
            text = p.communicate(timeout=20)[0]
            if sig == "SIGKILL":
                assert procs.pid_alive(agent) and h.slot_hold(h.load_inflight(proj))[0]
                rc, out = run(proj)
                assert rc == review.REFUSED and "cancel-turn" in out and starts(proj) == 1
            else:
                assert p.returncode == review.FAILED and "interrupted" in text and "review: failed" in text
                assert not procs.pid_alive(agent) and h.read_inflight(proj) is None
        finally:
            procs.kill_tree(agent)
