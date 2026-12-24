"""Phase 92: the reviewer lane shows the review. First the record (`cockpit_api.review_record`): who
decided what, what is still open, what the gate recorded, and whether anything is missing."""

from __future__ import annotations

import html as _html
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tagteam import cockpit_api as capi
from tagteam import controls, cycle as cycle_mod
from tests.test_cockpit_sessions import WEB, network  # noqa: F401  (real answers for the other endpoints)
from tests.test_headless import project, fake_path, _init_cycle  # noqa: F401

HANDOFFS = Path(__file__).resolve().parent.parent / "docs" / "handoffs"
ROSTER = {"lead": "claude", "reviewer": "codex"}


def at(minute):
    return f"2026-12-24T20:{minute:02d}:00+00:00"


def entry(role, action, minute=None, text="words", **more):
    return {"role": role, "action": action, "ts": at(minute) if minute is not None else "", "content": text, **more}


SUBMIT = entry("lead", "SUBMIT_FOR_REVIEW", 0)


def rnd(n, *entries, notes=()):
    return {"round": n, "entries": list(entries),
            "interjections": [{"id": i, "ts": ts, "note": note} for i, (ts, note) in enumerate(notes, 1)]}


def record(rounds, state="in-progress", ready_for="reviewer", n=1, report=None, **status):
    return capi.review_record(rounds, {"state": state, "ready_for": ready_for, "round": n, **ROSTER, **status}, report)


def events(rec, i=-1):
    return [(e["kind"], e["action"], e["state"]) for e in rec["reviews"][i]["events"]]


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    """This repo's own cycles, read from a copy: its live database is never opened."""
    root = tmp_path_factory.mktemp("recorded")
    shutil.copytree(HANDOFFS, root / "docs" / "handoffs")
    return lambda name: capi.rounds_payload(root, *name.rsplit("_", 1))["record"]


class TestWho:
    def test_ruling_then_updated_by_then_the_cycles_roster_then_unknown(self):
        def by(e, **status):
            return record([rnd(1, SUBMIT, e)], "approved", None, **status)["reviews"][0]["events"][0]["by"]
        ruling = entry("reviewer", "APPROVE", 1, "[ARBITER RULING by greg] Ship it.", updated_by="web:greg")
        assert by(ruling) == "greg"
        assert by(entry("reviewer", "APPROVE", 1, updated_by="codex panel")) == "codex panel"
        assert by(entry("reviewer", "APPROVE", 1)) == "codex"
        assert by(entry("reviewer", "APPROVE", 1), reviewer=None) is None

    def test_a_ruling_keeps_its_text_without_the_prefix(self):
        e = record([rnd(1, SUBMIT, entry("reviewer", "APPROVE", 1, "[ARBITER RULING by greg] Ship\nit."))],
                   "approved", None)["reviews"][0]["events"][0]
        assert (e["kind"], e["text"]) == ("ruling", "Ship\nit.")

    def test_a_role_swap_does_not_rewrite_history(self, real):
        """Phase 89 was reviewed by Codex, Phase 90 by Claude; tagteam.yaml names today's roles."""
        def reviewers(slug):
            return {e["by"].lower() for t in ("plan", "impl") if (HANDOFFS / f"{slug}_{t}_rounds.jsonl").exists()
                    for r in real(f"{slug}_{t}")["reviews"] for e in r["events"]}
        assert reviewers("cockpit-beside-terminal") == {"codex"}
        assert reviewers("reviewer-view-direction") == {"claude"}


ANSWER = "[ARBITER ANSWER by greg] Use the first one."


class TestQuestions:
    def test_only_the_second_question_is_open_after_the_first_is_answered(self):
        rec = record([rnd(1, SUBMIT, entry("reviewer", "NEED_HUMAN", 1), entry("reviewer", "NEED_HUMAN", 5),
                          notes=[(at(3), ANSWER)])], "needs-human", "human")
        assert events(rec) == [("question", "NEED_HUMAN", "answered"), ("answer", None, None),
                               ("question", "NEED_HUMAN", "open")]
        a = rec["reviews"][0]["events"][1]
        assert (a["by"], a["text"]) == ("greg", "Use the first one.")

    @pytest.mark.parametrize("notes", [(), [(at(3), "Look at the parser too.")]])
    def test_no_answer_in_the_notes_is_unknown(self, notes):
        rec = record([rnd(1, SUBMIT, entry("reviewer", "NEED_HUMAN", 1), notes=notes)])
        assert events(rec) == [("question", "NEED_HUMAN", "unknown")]
        assert rec["complete"] is True                 # a missing note, not a damaged record

    @pytest.mark.parametrize("asked, answered", [(3, at(3)), (None, at(3)), (1, None)])
    def test_equal_or_missing_times_pair_nothing(self, asked, answered):
        rec = record([rnd(1, SUBMIT, entry("reviewer", "NEED_HUMAN", asked), notes=[(answered, ANSWER)])])
        assert sorted(e[0::2] for e in events(rec)) == [("answer", None), ("question", "unknown")]

    def test_two_questions_and_no_answer_leave_only_the_last_open(self):
        rec = record([rnd(1, SUBMIT, entry("reviewer", "NEED_HUMAN", 1), entry("reviewer", "NEED_HUMAN", 5))], "needs-human", "human")
        assert [e[2] for e in events(rec)] == ["unknown", "open"]

    def test_a_question_followed_by_a_decision_is_not_open(self):
        rec = record([rnd(1, SUBMIT, entry("reviewer", "NEED_HUMAN", 1), entry("reviewer", "APPROVE", 9),
                          notes=[(at(3), ANSWER)])], "approved", None)
        assert events(rec) == [("question", "NEED_HUMAN", "answered"), ("answer", None, None), ("decision", "APPROVE", None)]

    def test_automatic_escalation_and_its_answer(self):
        rc = entry("reviewer", "REQUEST_CHANGES", 1)
        assert events(record([rnd(1, SUBMIT, rc)], "escalated", "human")) == [("decision", "REQUEST_CHANGES", "open")]
        assert events(record([rnd(1, SUBMIT, rc)], ready_for="lead")) == [("decision", "REQUEST_CHANGES", None)]
        for role in ("lead", "reviewer"):
            rec = record([rnd(1, SUBMIT, rc, notes=[(at(3), ANSWER)])], ready_for=role)
            assert events(rec)[0] == ("decision", "REQUEST_CHANGES", "answered") and rec["complete"] is True
        assert events(record([rnd(1, SUBMIT, rc)])) == [("decision", "REQUEST_CHANGES", "unknown")]

    @pytest.mark.parametrize("stop", ["NEED_HUMAN", "ESCALATE", "REQUEST_CHANGES"])
    @pytest.mark.parametrize("ruling, state, turn", [("APPROVE", "approved", None), ("REQUEST_CHANGES", "in-progress", "lead")])
    def test_a_ruling_settles_what_it_was_asked(self, stop, ruling, state, turn):
        rec = record([rnd(1, SUBMIT, entry("reviewer", stop, 1),
                          entry("reviewer", ruling, 2, "[ARBITER RULING by greg] ok"))], state, turn)
        assert [e[0] for e in events(rec)][1] == "ruling" and events(rec)[0][2] == "answered" and events(rec)[1][2] is None
        assert rec["complete"] is True

    @pytest.mark.parametrize("ask", ["NEED_HUMAN", "ESCALATE"])
    @pytest.mark.parametrize("to", ["lead", "reviewer"])
    def test_through_the_real_commands(self, project, ask, to):  # noqa: F811
        _init_cycle(project)
        cycle_mod.add_round("feat-x", "plan", "reviewer", ask, 1, "Which one?", str(project), updated_by="Codex")
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert events(rec) == [("question", ask, "open")] and rec["complete"] is True
        assert controls.rule_command(["answer", "--to", to, "--by", "greg", "--content", "The first."], project_root=project) == 0
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert events(rec) == [("question", ask, "answered"), ("answer", None, None)]
        assert rec["complete"] is True and rec["notes_ok"] is True

    def test_notes_that_cannot_be_read(self, project, monkeypatch):  # noqa: F811
        _init_cycle(project)
        cycle_mod.add_round("feat-x", "plan", "reviewer", "NEED_HUMAN", 1, "Which one?", str(project), updated_by="Codex")
        controls.rule_command(["answer", "--by", "greg", "--content", "The first."], project_root=project)
        from tagteam import db

        def broken(*a, **k):
            raise OSError("no database")
        monkeypatch.setattr(db, "get_interjections", broken)
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert rec["notes_ok"] is False and events(rec) == [("question", "NEED_HUMAN", "unknown")]


def gate(text, action="GATE_PASS", *after):
    g = record([rnd(1, SUBMIT, entry("gatekeeper", action, 1, text), *after)],
               ready_for="lead" if action == "GATE_BOUNCE" else "reviewer")["reviews"][0]["gate"]
    return g["outcome"], g["tests"], g["commit"], g["before_amendment"]


class TestGate:
    def test_each_wording(self):
        head = "\nchecked: HEAD 2d5c8d9"
        assert gate("GATE: PASS | scope 5 paths | plan-doc ok | tests ok (2842 passed, 7 skipped, 1m19s)" + head) \
            == ("passed", "2842 passed, 7 skipped", "2d5c8d9", False)
        assert gate("GATE: PASS | tests ok (1m25s)" + head)[:2] == ("passed", "tests ok (1m25s)")
        assert gate("GATE: PASS | scope 1 path | tests skipped (--skip-tests)")[:3] \
            == ("passed", "tests skipped (--skip-tests)", None)
        assert gate("GATE: BOUNCE | tests FAILED (2 failed, 90 passed, exit 1, 9s)" + head, "GATE_BOUNCE") \
            == ("failed", "2 failed, 90 passed", "2d5c8d9", False)
        assert gate("GATE: something new")[0] == "unknown"

    @pytest.mark.parametrize("prior, outcome", [(0, "failed"), (9, "allowed")])
    def test_failures_as_the_gate_writes_them(self, prior, outcome):
        """`gatekeeper.decide` puts the bounce-cap notice on a line of its own, above the results."""
        from tagteam import gatekeeper
        spec = SimpleNamespace(max_bounces=2)
        checks = [{"id": "scope", "status": "ok", "summary": "scope 3 paths", "detail": ""},
                  {"id": "tests", "status": "fail", "summary": "tests FAILED (2 failed, 90 passed, exit 1, 9s)",
                   "detail": "--- tests ---\n40 passed | tests ok (1 passed)\nchecked: HEAD aaaaaaa"}]
        said = gatekeeper.decide({"checks": checks, "head": "2d5c8d9"}, spec, prior)
        assert gate(said["content"], said["action"]) == (outcome, "2 failed, 90 passed", "2d5c8d9", False)

    def test_the_two_recorded_gates_that_could_not_complete(self, real):
        for name, n in (("reviewer-context-parity_impl", 1), ("safe-framework-migration_impl", 4)):
            g = next(r["gate"] for r in real(name)["reviews"] if r["round"] == n)
            assert (g["outcome"], g["tests"]) == ("incomplete", None)

    def test_none_and_older_than_an_amendment(self):
        assert record([rnd(1, SUBMIT)])["reviews"][0]["gate"] is None
        amend = entry("lead", "AMEND", 2)
        assert gate("GATE: PASS | tests ok (9 passed, 1s)", "GATE_PASS", amend)[3] is True
        rec = record([rnd(1, SUBMIT, amend, entry("gatekeeper", "GATE_PASS", 3, "GATE: PASS | tests ok (1s)"))])
        assert rec["reviews"][0]["gate"]["before_amendment"] is False
        assert [s["action"] for s in rec["reviews"][0]["submissions"]] == ["SUBMIT_FOR_REVIEW", "AMEND"]


def _write(root, *lines):
    p = root / "docs" / "handoffs" / "feat-x_plan_rounds.jsonl"
    p.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n", encoding="utf-8")


def _lines(root):
    return (root / "docs" / "handoffs" / "feat-x_plan_rounds.jsonl").read_text(encoding="utf-8").splitlines()


def _status(root, **more):
    p = root / "docs" / "handoffs" / "feat-x_plan_status.json"
    p.write_text(json.dumps({**json.loads(p.read_text(encoding="utf-8")), **more}), encoding="utf-8")


class TestIncomplete:
    @pytest.mark.parametrize("action", ["NEED_HUMAN", "REQUEST_CHANGES", "APPROVE", "ESCALATE"])
    @pytest.mark.parametrize("damage", ["cut", "gone"])
    def test_a_missing_decision_is_noticed(self, project, action, damage):  # noqa: F811
        _init_cycle(project)
        cycle_mod.add_round("feat-x", "plan", "reviewer", action, 1, "words", str(project), updated_by="Codex")
        assert capi.rounds_payload(project, "feat-x", "plan")["record"]["complete"] is True
        lines = _lines(project)
        _write(project, *lines[:-1], *([lines[-1][:40]] if damage == "cut" else []))
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert rec["complete"] is False and "the last entry of round 1 is missing" in rec["problems"]
        assert ("1 line could not be read" in rec["problems"]) is (damage == "cut")

    def test_a_damaged_line_in_an_earlier_round(self, project):  # noqa: F811
        _init_cycle(project)
        cycle_mod.add_round("feat-x", "plan", "reviewer", "REQUEST_CHANGES", 1, "fix", str(project), updated_by="Codex")
        cycle_mod.add_round("feat-x", "plan", "lead", "SUBMIT_FOR_REVIEW", 2, "fixed", str(project), updated_by="Claude")
        lines = _lines(project)
        _write(project, lines[0], lines[1][:30], lines[2])
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert rec["complete"] is False and rec["problems"] == ["1 line could not be read"]

    def test_a_record_behind_its_cycle_and_a_failed_read(self, project, monkeypatch):  # noqa: F811
        assert record([rnd(1, SUBMIT)], n=2)["problems"] == ["round 2 is not in the record"]
        _init_cycle(project)

        def broken(*a, **k):
            raise OSError("no")
        monkeypatch.setattr(cycle_mod, "tail_rounds", broken)
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert rec["complete"] is False and rec["problems"] == ["the record could not be read"]

    def test_a_read_between_the_two_writes_is_read_once_more(self, project, monkeypatch):  # noqa: F811
        _init_cycle(project)
        whole = cycle_mod.tail_rounds
        cycle_mod.add_round("feat-x", "plan", "reviewer", "APPROVE", 1, "ok", str(project), updated_by="Codex")
        reads = []

        def early(*a):
            reads.append(1)
            rounds = whole(*a)
            if len(reads) == 1:
                rounds[0]["entries"].pop()
            return rounds
        monkeypatch.setattr(cycle_mod, "tail_rounds", early)
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert len(reads) == 2 and rec["complete"] is True and events(rec) == [("decision", "APPROVE", None)]

    def test_complete_without_a_review(self, project):  # noqa: F811
        _init_cycle(project)
        rec = capi.rounds_payload(project, "feat-x", "plan")["record"]
        assert rec["complete"] is True and rec["reviews"][0]["events"] == []
        bounce = entry("gatekeeper", "GATE_BOUNCE", 1, "GATE: BOUNCE | tests FAILED (exit 1, 9s)")
        assert record([rnd(1, SUBMIT, bounce)], ready_for="lead")["complete"] is True
        passed = entry("gatekeeper", "GATE_PASS", 1, "GATE: PASS | tests ok (1s)")
        assert record([rnd(1, SUBMIT, passed, entry("lead", "AMEND", 2))])["complete"] is True

    def test_a_cycle_that_is_gone_is_not_a_new_one(self, project):  # noqa: F811
        """After a cycle write the state says a record exists; before the first one it is a `start` command."""
        def problems():
            return capi.rounds_payload(project, "feat-x", "plan")["record"]["problems"]
        for action in ("SUBMIT_FOR_REVIEW", "REQUEST_CHANGES", "NEED_HUMAN", "ESCALATE", "APPROVE"):
            if action == "SUBMIT_FOR_REVIEW":
                _init_cycle(project)
            else:
                _status(project, state="in-progress", ready_for="reviewer")
                cycle_mod.add_round("feat-x", "plan", "reviewer", action, 1, "words", str(project), updated_by="Codex")
            kept = {p: p.read_text(encoding="utf-8") for p in (project / "docs" / "handoffs").glob("feat-x_plan_*")}
            assert problems() == [], action
            hidden = [(d, d.with_name(d.name + ".away")) for d in (project / ".tagteam").glob("tagteam.db*")]
            for a, b in hidden:
                a.rename(b)
            for p in kept:
                p.unlink()
            assert problems() == ["the cycle's record is missing"], action
            for d in (project / ".tagteam").glob("tagteam.db*"):
                if not d.name.endswith(".away"):
                    d.unlink()
            for a, b in hidden:
                b.rename(a)
            for p, text in kept.items():
                p.write_text(text, encoding="utf-8")
            assert problems() == [], action

    @pytest.mark.parametrize("state", [
        {"phase": "feat-x", "type": "impl", "round": 2, "turn": "lead", "status": "ready", "command": "/tagteam:handoff start feat-x impl"},
        {"phase": "other", "type": "impl", "round": 1, "turn": "reviewer", "status": "ready"}, None])
    def test_a_cycle_not_opened_yet_is_empty_and_whole(self, tmp_path, state):
        if state:
            (tmp_path / "handoff-state.json").write_text(json.dumps(state), encoding="utf-8")
        assert capi.rounds_payload(tmp_path, "feat-x", "impl")["record"]["complete"] is True

    def test_rounds_without_their_status(self, project):  # noqa: F811
        _init_cycle(project)
        assert capi.review_record([rnd(1, SUBMIT)], None)["problems"] == ["the cycle's status is missing"]

    def test_a_state_the_table_does_not_know_is_not_judged(self):
        assert record([rnd(1, SUBMIT)], "aborted", None)["complete"] is True


class TestEveryRecordedCycle:
    def test_derives_whole_and_loses_no_text(self, real):
        """The cycle being worked on is left out: its files change while the suite runs."""
        from tagteam.parser import RULING_PREFIX
        names = sorted(p.name[:-len("_rounds.jsonl")] for p in HANDOFFS.glob("*_rounds.jsonl"))
        assert len(names) > 100
        checked = 0
        for name in names:
            status = json.loads((HANDOFFS / f"{name}_status.json").read_text(encoding="utf-8"))
            if status["state"] != "approved":
                continue
            checked += 1
            rec = real(name)
            assert rec["complete"] is True, (name, rec["problems"])
            written = [json.loads(l) for l in (HANDOFFS / f"{name}_rounds.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            said = [e["content"] for e in written if e["role"] == "reviewer"]
            assert not any(t.startswith(RULING_PREFIX) for t in said)
            assert [e["text"] for r in rec["reviews"] for e in r["events"] if e["kind"] != "answer"] == said, name
            assert all(e["by"] for r in rec["reviews"] for e in r["events"]), name
        assert checked > 100

    def test_a_markdown_cycle_has_its_text_and_no_time(self):
        rec = capi.review_record([{"round": 1, "lead_text": "the plan", "reviewer_text": "fine", "action": "APPROVE"}], None)
        e = rec["reviews"][0]["events"][0]
        assert (e["text"], e["ts"], e["by"], e["id"]) == ("fine", None, None, "v1") and rec["complete"] is True


# ---------------------------------------------------------------------------------------------------
# The page: the shipped cockpit in Chromium, only the network stubbed
# ---------------------------------------------------------------------------------------------------

_STUBS = r"""
var ERRORS = [], ASKED = [], HOLD = null, ANSWER = null, ACTIVITY = [], BRIEFS = null, SOURCES = [], CHANGE = [];
window.addEventListener('error', function (e) { ERRORS.push(String(e.message)); });
window.addEventListener('unhandledrejection', function (e) { ERRORS.push(String(e.reason)); });
window.EventSource = function (u) { this.url = u; this.ls = {}; SOURCES.push(this);
  this.addEventListener = function (n, f) { if (n === 'change') CHANGE.push(f); (this.ls[n] = this.ls[n] || []).push(f); };
  this.close = function () { this.closed = true; }; };
window.EventSource.CLOSED = 2;
function copy(v) { return JSON.parse(JSON.stringify(v)); }
function reply(body, status) { status = status || 200; body = copy(body);
  return { ok: status < 400, status: status, json: function () { return Promise.resolve(body); } }; }
var NOWP = NETWORK['/api/now'];
function cycle(phase, type, state, turn, round) {
  NOWP.state = { phase: phase, type: type, round: round || 1, status: state === 'approved' ? 'done' : 'ready', turn: turn };
  NOWP.cycle = { state: state }; NOWP.agents = { lead: 'claude', reviewer: 'codex' };
}
cycle('feat', 'impl', 'in-progress', 'reviewer');
window.fetch = function (path) {
  ASKED.push(path); path = path.split('?')[0];
  if (/^\/api\/rounds\//.test(path)) {
    var a = ANSWER, h = HOLD; HOLD = null;
    var give = function () { if (a && a.reject) throw new TypeError('Failed to fetch'); return a && a.status ? reply({}, a.status) : reply(rounds(a)); };
    return h ? h.then(give) : Promise.resolve().then(give);
  }
  if (path === '/api/activity') return Promise.resolve(reply({ items: ACTIVITY, truncated: false, limit: 50 }));
  if (path === '/api/tail') return TAIL ? TAIL() : Promise.resolve(reply({ lines: LINES, path: '/p/t.log' }));
  if (path === '/api/briefs' && BRIEFS) return BRIEFS;
  if (path === '/api/briefs') return Promise.resolve(reply({ briefs: [] }));
  if (path === '/api/brief/current') return Promise.resolve(reply({ event: { role: 'reviewer', ts: t(1), content: 'Which?' }, brief: null, attempts: [] }));
  var body = NETWORK[path];
  return Promise.resolve(reply(body || { error: 'not stubbed' }, body ? 200 : 404));
};
var LINES = ['one', 'two'], TAIL = null;
function hold() { var go; HOLD = new Promise(function (r) { go = r; }); return go; }
// ---- records, in the shape review_record() returns
function t(min, s) { return '2026-12-24T20:' + String(min).padStart(2, '0') + ':' + String(s || 0).padStart(2, '0') + '+00:00'; }
function ev(kind, action, min, text, more) { return Object.assign({ kind: kind, action: action, by: kind === 'decision' || kind === 'question' ? 'codex' : 'greg', ts: t(min), text: text, state: null, id: 'e' + min }, more || {}); }
var GATE = { outcome: 'passed', tests: '2915 passed, 7 skipped', commit: 'eb11200', line: 'GATE: PASS', ts: t(1), before_amendment: false, id: 'g' };
function review(n, events, more) { return Object.assign({ round: n, submissions: [{ action: 'SUBMIT_FOR_REVIEW', ts: t(0), id: 's' + n }], events: events, gate: copy(GATE) }, more || {}); }
function rec(reviews, state, turn, more) { return Object.assign({ complete: true, problems: [], notes_ok: true, roster: {}, reviews: reviews,
  cycle: { round: reviews.length ? reviews[reviews.length - 1].round : 0, state: state || 'in-progress', ready_for: turn === undefined ? 'reviewer' : turn } }, more || {}); }
// the same story as the Rounds tab's entries: ids there are r<round>-<index>-<ts>
function rounds(r) { return { html: '', record: r, rounds: ((r && r.reviews) || []).map(function (v) { return { round: v.round, rulings: [], interjections: [],
  entries: [{ role: 'lead', action: 'SUBMIT_FOR_REVIEW', ts: t(0), content: 'submission of round ' + v.round + ' ' + new Array(60).join('word ') }]
    .concat(v.events.filter(function (e) { return e.kind !== 'answer'; }).map(function (e) { return { role: 'reviewer', action: e.action, ts: e.ts, content: e.text }; })) }; }) }; }
function turn(id, n, status, from, secs, more) { return Object.assign({ id: 'turn:' + id, kind: 'cycle', role: 'reviewer', agent: 'codex', status: status, started_at: t(from),
  ended_at: status === 'running' ? null : t(from, secs), duration_ms: status === 'running' ? null : secs * 1000, round: n, phase: 'feat', type: 'impl', stem: id, ref: { log: id }, age_s: 5 }, more || {}); }
var LONG = new Array(60).join('A sentence of the review that goes on for a while. ');
// ---- the page
function $(id) { return document.getElementById(id); }
function wait(ms) { return new Promise(function (r) { setTimeout(r, ms || 60); }); }
function lane() { return $('reviewer-timeline'); }
async function refresh(answer) { if (answer !== undefined) ANSWER = answer; CHANGE.forEach(function (f) { f({}); }); await wait(); }
function shown(node) { return !!node && node.checkVisibility(); }
function text(node) { return shown(node) ? node.textContent : ''; }
function card(n) { return lane().querySelector('.rv-card[data-round="' + n + '"]'); }
function word(n) { return card(n) ? card(n).querySelector('.rv-word').textContent : null; }
function part(n, cls) { return card(n) ? [].map.call(card(n).querySelectorAll('.' + cls), text).filter(Boolean) : null; }
function offset(node) { return Math.round(node.getBoundingClientRect().top - lane().getBoundingClientRect().top); }
function warning() { return text($('reviewer-warning')); }
function cue() { return text($('reviewer-new')); }
function chips() { return [].map.call(lane().querySelectorAll('.verdict'), text); }
function emit(src, type, data) { (src.ls[type] || []).forEach(function (f) { f({ data: JSON.stringify(data) }); }); }
function logButton(n, i) { return card(n).querySelectorAll('.act-row')[i || 0].querySelectorAll('.link-btn')[1]; }
"""


@pytest.fixture
def page(network):  # noqa: F811
    from tests.test_cockpit_activity import _find_chromium
    chrome = _find_chromium()

    def run(scenario, first="null", frame_width=None):
        """`first`: the record the first load gets (null: the request fails with a 500)."""
        if not chrome:
            pytest.skip("no Chromium/Chrome found (set TAGTEAM_TEST_CHROME)")
        doc = (WEB / "cockpit.html").read_text(encoding="utf-8")
        css, script = '<link rel="stylesheet" href="/cockpit.css">', '<script src="/cockpit.js"></script>'
        assert css in doc and script in doc
        doc = doc.replace(css, "<style>" + (WEB / "cockpit.css").read_text(encoding="utf-8") + "</style>")
        doc = doc.replace(script, "<pre id='RESULT' class='hidden'></pre><script>var NETWORK = "
                          + json.dumps(network).replace("<", "\\u003c") + ";" + _STUBS
                          + f"ANSWER = ({first}) || {{ status: 500 }};</script><script>"
                          + (WEB / "cockpit.js").read_text(encoding="utf-8")
                          + "</script><script>(async function () { var RESULT = {}; try { await wait(120);\n" + scenario
                          + "\nRESULT.errors = ERRORS; } catch (e) { RESULT = { scriptError: String(e && e.stack || e), errors: ERRORS }; }"
                          "\n$('RESULT').textContent = JSON.stringify(RESULT);"
                          " if (window.parent !== window) window.parent.postMessage(JSON.stringify(RESULT), '*'); })();</script>")
        if frame_width:       # a browser window has a minimum width, an iframe does not
            doc = ("<!DOCTYPE html><html><body><pre id='RESULT'></pre><script>window.addEventListener('message', function (e) {"
                   " document.getElementById('RESULT').textContent = e.data; });</script>"
                   f"<iframe style='width:{frame_width}px;height:900px;border:0' srcdoc=\"{_html.escape(doc, quote=True)}\"></iframe></body></html>")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "page.html"
            f.write_text(doc, encoding="utf-8")
            r = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--window-size=1500,1000",
                                "--virtual-time-budget=5000", f"--user-data-dir={d}/profile", "--dump-dom", f.as_uri()],
                               capture_output=True, text=True, timeout=90)
        assert r.returncode == 0, r.stderr[-2000:]
        m = re.search(r"<pre id=\"RESULT\"[^>]*>(.*?)</pre>", r.stdout, re.S)
        assert m and m.group(1).strip(), "the page produced no RESULT " + r.stderr[-1500:]
        out = json.loads(_html.unescape(m.group(1)))
        assert not out.get("scriptError"), out
        assert out["errors"] == []
        return out
    return run


CHANGES = "review(1, [ev('decision', 'REQUEST_CHANGES', 5, 'Round 1: please fix. ' + LONG)])"
APPROVED = "review(2, [ev('decision', 'APPROVE', 15, 'Round 2: approved. ' + LONG)])"


class TestTheReviewIsShown:
    def test_a_terminal_review_with_no_activity(self, page):
        r = page("""RESULT.word = word(1); RESULT.meta = part(1, 'rv-meta'); RESULT.gate = part(1, 'rv-gate'); RESULT.text = part(1, 'rv-text');
                    RESULT.log = part(1, 'rv-log-label'); RESULT.empty = text($('reviewer-empty')); RESULT.warning = warning(); RESULT.head = text($('lane-reviewer-state'));
                    RESULT.clock = new Date(t(5)).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });""",
                 "rec([review(1, [ev('decision', 'APPROVE', 5, 'First line.\\n\\nAnd the rest.')])], 'approved', null)")
        assert r["word"] == "Approved" and r["text"] == ["First line.\n\nAnd the rest."]
        assert r["meta"] == ["Implementation · Round 1 · codex · " + r["clock"]]
        assert r["gate"] == ["Gate passed · 2915 passed, 7 skipped · eb11200"] and r["log"] == ["No captured log"]
        assert r["empty"] == r["warning"] == r["head"] == ""

    def test_the_words(self, page):
        r = page("""async function on(events, state, turn, more) { await refresh(rec([review(1, events, more)], state, turn));
                      return [word(1), part(1, 'rv-note').join(' '), part(1, 'rv-gate').join(' ')]; }
                    var q = function (s) { return ev('question', 'NEED_HUMAN', 2, 'Which?', { state: s }); }, rc = function (s) { return ev('decision', 'REQUEST_CHANGES', 2, 'fix', { state: s }); };
                    RESULT.open = await on([q('open')], 'needs-human', 'human');
                    RESULT.answered = await on([q('answered'), ev('answer', null, 3, 'This one.')]);
                    RESULT.unknown = await on([q('unknown')]);
                    RESULT.escalated = await on([rc('open')], 'escalated', 'human', { gate: null });
                    RESULT.changes = await on([rc(null)], 'in-progress', 'lead', { gate: Object.assign({}, GATE, { outcome: 'incomplete', tests: null, commit: null }) });
                    RESULT.ruling = await on([rc('answered'), ev('ruling', 'APPROVE', 4, 'Ship it.')], 'approved', null, { gate: Object.assign({}, GATE, { outcome: 'allowed', tests: '2 failed', before_amendment: true }) });
                    RESULT.waiting = await on([]);
                    RESULT.bounced = await on([], 'in-progress', 'lead', { gate: Object.assign({}, GATE, { outcome: 'failed', tests: '2 failed, 9 passed' }) });
                    RESULT.odd = await on([ev('decision', 'APPROVE', 5, 'ok', { by: null })], 'approved', null, { gate: Object.assign({}, GATE, { outcome: 'unknown', line: 'GATE: new', commit: null }) });
                    RESULT.meta = part(1, 'rv-meta')[0];""", "rec([])")
        assert r["open"][:2] == ["Question for you", "Waiting for you."]
        assert r["answered"][:2] == ["Answered", "Waiting for review"]
        assert r["unknown"][:2] == ["Question", "Answer not found in the record. Waiting for review"]
        assert r["escalated"] == ["Changes requested", "Escalated: waiting for you.", "No gate result recorded"]
        assert r["changes"] == ["Changes requested", "", "Gate did not complete"]
        assert r["ruling"] == ["Ruling: approved", "Escalated to you. You replied.",
                               "Gate let failed checks through (bounce cap) · 2 failed · eb11200 · ran before the amendment"]
        assert r["waiting"][0] == "Waiting for review" and r["bounced"][0] == "Returned by the gate"
        assert r["bounced"][2] == "Gate failed · 2 failed, 9 passed · eb11200"
        assert r["odd"][2] == "Gate result not recognized · GATE: new" and "· reviewer ·" in r["meta"]

    def test_a_plan_says_plan(self, page):
        r = page("cycle('feat', 'plan', 'approved', null); await refresh(rec([review(1, [ev('decision', 'APPROVE', 5, 'ok')])], 'approved', null));"
                 "RESULT.word = word(1); RESULT.meta = part(1, 'rv-meta')[0];")
        assert r["word"] == "Plan approved" and r["meta"].startswith("Plan · Round 1")

    def test_order_and_earlier_rounds(self, page):
        r = page("""var d = lane().querySelector('.rv-earlier');
                    RESULT.summary = d.querySelector('summary').textContent; RESULT.open = d.open; RESULT.first = shown(card(1)); RESULT.at = offset(card(2));
                    d.querySelector('summary').click(); await wait(); RESULT.order = [].map.call(lane().querySelectorAll('.rv-card'), function (c) { return c.dataset.round; });
                    RESULT.after = shown(card(1));""", f"rec([{CHANGES}, {APPROVED}, review(3, [])])")
        assert r["summary"] == "Earlier rounds (1)" and r["open"] is r["first"] is False and r["after"] is True
        assert r["at"] <= 1 and r["order"] == ["1", "2", "3"]

    def test_links(self, page):
        r = page("""ANSWER.reviews[0].submissions[0].id = 'r1-0-' + t(0); await refresh();
                    RESULT.links = [].map.call(card(1).querySelectorAll('.rv-links .link-btn'), text);
                    card(1).querySelector('.rv-links .link-btn').click(); await wait();
                    RESULT.tab = document.querySelector('.tab.active').id; var a = document.activeElement;
                    RESULT.entry = a.dataset.entry; RESULT.full = shown(a.querySelector('.feed-full')); var b = a.getBoundingClientRect(); RESULT.inView = b.top >= $('now').getBoundingClientRect().bottom && b.top < innerHeight;
                    card(1).querySelector('.rv-links .link-btn').click(); RESULT.still = shown(document.activeElement.querySelector('.feed-full'));
                    cycle('feat', 'impl', 'needs-human', null); await refresh(rec([review(1, [ev('question', 'NEED_HUMAN', 5, 'Which?', { state: 'open' })])], 'needs-human', 'human'));
                    [].filter.call(card(1).querySelectorAll('.link-btn'), function (b) { return b.textContent === 'Answer in Needs you'; })[0].click();
                    RESULT.needs = !!document.activeElement.closest('#needs-question') && document.activeElement.tagName;""",
                 "rec([review(1, [ev('decision', 'REQUEST_CHANGES', 5, 'x')], { submissions: [{ action: 'SUBMIT_FOR_REVIEW', ts: t(0), id: 's' }, { action: 'AMEND', ts: t(2), id: 'a' }] })], 'in-progress', 'lead')")
        assert r["links"] == ["Submission", "Amendment 1", "Gate entry"]
        assert r["tab"] == "tab-history" and r["entry"].startswith("r1-0-") and r["full"] is r["still"] is r["inView"] is True
        assert r["needs"] == "TEXTAREA"


class TestAttempts:
    def test_a_failed_attempt_then_an_approved_retry(self, page):
        r = page("""ACTIVITY = [turn('b', 1, 'finished', 4, 59, { started_at: t(4) }), turn('a', 1, 'failed', 2, 20, { detail: 'exit 1' })]; await refresh();
                    RESULT.rows = [].map.call(card(1).querySelectorAll('.act-row'), function (r) { return [text(r.querySelector('.status')), text(r.querySelector('.verdict')), text(r.querySelector('.act-detail'))]; });
                    RESULT.label = part(1, 'rv-log-label'); RESULT.logs = shown(card(1).querySelector('.act-lines'));
                    RESULT.flat = [].map.call($('activity').querySelectorAll('.verdict'), function (v) { return v.textContent; });""",
                 "rec([review(1, [ev('decision', 'APPROVE', 4, 'ok', { ts: t(4, 50) })])], 'approved', null)")
        assert r["rows"] == [["failed · 20s", "", "exit 1"], ["done · 59s", "approved", ""]]
        assert r["label"] == ["Turn logs"] and r["logs"] is False and sorted(r["flat"]) == ["", "approved"]

    @pytest.mark.parametrize("activity, event", [
        ("[turn('a', 1, 'finished', 4, 50), turn('b', 1, 'finished', 4, 55)]", "'decision'"),      # two enclose it
        ("[turn('a', 1, 'finished', 4, 50, { duration_ms: null })]", "'decision'"),                # its start is not known
        ("[turn('a', 1, 'finished', 2, 50)]", "'decision'"),                                       # none does
        ("[turn('a', 1, 'finished', 4, 50)]", "'ruling'"),                                         # the arbiter's, not the reviewer's
    ])
    def test_no_verdict_on_any_attempt(self, page, activity, event):
        r = page(f"ACTIVITY = {activity}; await refresh(); RESULT.chips = chips(); RESULT.rows = card(1).querySelectorAll('.act-row').length; RESULT.word = word(1);",
                 f"rec([review(1, [ev({event}, 'APPROVE', 4, 'ok', {{ ts: t(4, 30) }})])], 'approved', null)")
        assert r["rows"] >= 1 and not any(r["chips"]) and "pproved" in r["word"]

    def test_waiting_until_an_attempt_runs(self, page):
        """After the watcher typed the command into a terminal nothing is known to run."""
        r = page("""NOWP.headline = { state: 'working', tone: 'working', role: 'reviewer', text: 'Waiting on codex', age_s: 5 }; await refresh();
                    RESULT.before = word(1); RESULT.head = text($('lane-reviewer-state')); ACTIVITY = [turn('a', 1, 'running', 4)]; await refresh(); RESULT.during = word(1);
                    RESULT.open = shown(card(1).querySelector('.act-lines')); ACTIVITY = [turn('a', 1, 'failed', 4, 9)]; await refresh(); RESULT.after = word(1);""",
                 "rec([review(1, [])])")
        assert (r["before"], r["during"], r["after"]) == ("Waiting for review", "Review in progress", "Waiting for review")
        assert r["open"] is False and r["head"] == ""


class TestTheReadersPlace:
    def test_watch_it_opens_the_running_log(self, page):
        r = page("""NETWORK['/api/lead'] = { conversations: [], slot: { held: true, kind: 'cycle', role: 'reviewer', round: 1 }, lead: { ok: true, agent: 'claude' } };
                    ACTIVITY = [turn('a', 1, 'running', 4)]; await refresh(); RESULT.before = shown(card(1).querySelector('.act-lines'));
                    [].filter.call($('lead-status').querySelectorAll('button'), function (b) { return b.textContent === 'watch it'; })[0].click(); await wait();
                    emit(SOURCES[SOURCES.length - 1], 'line', { id: 1, text: 'live' }); RESULT.lines = part(1, 'bl');""", "rec([review(1, [])])")
        assert r["before"] is False and r["lines"] == ["live"]

    def test_a_running_log_moves_nothing_and_is_followed_only_from_its_end(self, page):
        r = page("""ACTIVITY = [turn('a', 2, 'running', 9)]; await refresh();
                    var list = lane(), line = card(1).querySelector('.rv-text'); RESULT.start = offset(card(1));
                    logButton(2).click(); await wait(); var src = SOURCES[SOURCES.length - 1], i = 0;
                    function out(n) { for (var k = 0; k < n; k++) emit(src, 'line', { id: ++i, text: 'line ' + i }); }
                    function end() { var b = card(2).querySelector('.act-lines').getBoundingClientRect(); return Math.round(b.bottom - list.getBoundingClientRect().top - list.clientHeight); }
                    out(80); await wait(); RESULT.opened = offset(card(1)); RESULT.cue = cue();
                    list.scrollTop = 300; await wait(); var was = offset(line); out(20); await wait(); RESULT.held = offset(line) === was;
                    list.scrollTop += end(); await wait(); out(20); await wait(); RESULT.follows = Math.abs(end()) < 3;
                    list.scrollTop -= 200; await wait(); was = list.scrollTop; out(20); await wait(); RESULT.stopped = list.scrollTop === was;
                    list.scrollTop += end(); await wait(); out(5); await wait(); RESULT.again = Math.abs(end()) < 3;
                    logButton(2).click(); await wait(); logButton(2).click(); await wait(); src = SOURCES[SOURCES.length - 1]; was = list.scrollTop; out(80); await wait(); RESULT.afterFold = list.scrollTop === was;
                    list.scrollTop += end(); await wait(); out(5); await wait(); RESULT.third = Math.abs(end()) < 3;
                    ACTIVITY = [turn('a', 2, 'finished', 9, 50)]; await refresh(); was = list.scrollTop; out(20); await wait(); RESULT.afterEnd = list.scrollTop === was;""",
                 f"rec([{CHANGES}, review(2, [])])")
        assert r["opened"] == r["start"] and r["cue"] == ""
        assert all(r[k] for k in ("held", "follows", "stopped", "again", "afterFold", "third", "afterEnd")), json.dumps(r)

    def test_a_new_decision_in_an_untouched_lane(self, page):
        r = page(f"""RESULT.quiet = $('reviewer-said').textContent; await refresh(rec([{CHANGES}, {APPROVED}], 'approved', null));
                    RESULT.at = offset(card(2)); RESULT.earlier = shown(card(1)); RESULT.cue = cue(); RESULT.said = $('reviewer-said').textContent;
                    RESULT.live = lane().getAttribute('aria-live');""", f"rec([{CHANGES}, review(2, [])])")
        assert r["at"] <= 1 and r["earlier"] is False and r["cue"] == ""
        assert r["quiet"] == "" and r["said"] == "New decision, round 2: Approved" and r["live"] is None

    @pytest.mark.parametrize("touch", [
        "lane().scrollTop = 120;", "card(1).querySelector('.rv-text').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));",
        "card(1).querySelector('.link-btn').focus();", "getSelection().selectAllChildren(card(1).querySelector('.rv-text'));"])
    def test_a_new_decision_while_reading(self, page, touch):
        r = page(f"""{touch} await wait(); var top = lane().scrollTop, text1 = card(1).querySelector('.rv-text'), active = document.activeElement, sel = String(getSelection());
                    await refresh(rec([{CHANGES}, {APPROVED}], 'approved', null)); await refresh();
                    RESULT.same = lane().scrollTop === top && card(1).querySelector('.rv-text') === text1 && document.activeElement === active && String(getSelection()) === sel;
                    RESULT.selected = sel.length; RESULT.cue = cue(); RESULT.word = word(2); RESULT.earlier = shown(card(1));
                    $('reviewer-new').click(); await wait(); RESULT.at = offset(card(2)); RESULT.folded = !shown(card(1)); RESULT.gone = cue(); RESULT.focus = card(2).contains(document.activeElement);
                    await refresh(); RESULT.stays = offset(card(2));
                    await refresh(rec([{CHANGES}, {APPROVED}, review(3, [ev('decision', 'APPROVE', 25, LONG)])], 'approved', null)); RESULT.next = [offset(card(3)), cue()];""", f"rec([{CHANGES}, review(2, [])])")
        assert r["same"] is True and r["cue"] == "New decision · Round 2" and r["word"] == "Approved" and r["earlier"] is True
        assert r["at"] <= 1 and r["stays"] == r["at"] and r["folded"] is r["focus"] is True and r["gone"] == ""
        assert (r["selected"] > 100) is ("getSelection" in touch)
        assert r["next"][0] <= 1 and r["next"][1] == ""          # nothing done since the button: the lane is untouched again

    def test_the_button_folds_an_earlier_round_that_was_opened(self, page):
        r = page(f"""lane().querySelector('summary').click(); lane().querySelector('summary').dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true }}));
                    await wait(); await refresh(rec([{CHANGES}, {APPROVED}, review(3, [ev('decision', 'APPROVE', 25, LONG)])], 'approved', null));
                    RESULT.kept = shown(card(1)); $('reviewer-new').click(); await wait(); RESULT.folded = !shown(card(1)) && !shown(card(2)); RESULT.at = offset(card(3));""",
                 f"rec([{CHANGES}, {APPROVED}], 'approved', null)")
        assert r["kept"] is r["folded"] is True and r["at"] <= 1

    def test_a_turn_that_ends_above_the_reader_does_not_push_their_line(self, page):
        long_ago = "review(1, [ev('decision', 'REQUEST_CHANGES', 5, LONG + LONG + LONG + LONG)])"      # folded, and taller than what is open
        r = page(f"""lane().scrollTop += 60; await wait(); var three = review(3, [ev('decision', 'APPROVE', 25, LONG + LONG)]);
                    await refresh(rec([{long_ago}, {APPROVED}, three], 'approved', null)); var line = card(3).querySelector('.rv-text');
                    lane().scrollTop += offset(line) + 100; await wait(); var was = offset(line), height = card(2).offsetHeight;
                    ACTIVITY = [turn('a', 2, 'failed', 12, 9, {{ detail: 'exit 1' }}), turn('b', 2, 'finished', 14, 59)]; await refresh();
                    RESULT.grew = card(2).offsetHeight - height; RESULT.moved = offset(line) - was;""", f"rec([{long_ago}, {APPROVED}], 'approved', null)")
        assert r["grew"] > 20 and abs(r["moved"]) <= 1

    def test_a_second_decision_in_the_same_round_lands_on_itself(self, page):
        r = page("""var q = ev('question', 'NEED_HUMAN', 2, LONG, { state: 'answered' }), a = ev('answer', null, 3, 'This one.');
                    await refresh(rec([review(1, [q, a, ev('decision', 'APPROVE', 9, LONG)])], 'approved', null));
                    RESULT.at = offset(card(1).querySelectorAll('.rv-event')[2]); RESULT.word = word(1); RESULT.labels = part(1, 'rv-label').map(function (l) { return l.split(' · ').slice(0, 2).join(' '); });""",
                 "rec([review(1, [ev('question', 'NEED_HUMAN', 2, LONG, { state: 'open' })])], 'needs-human', 'human')")
        assert r["at"] <= 1 and r["word"] == "Approved" and r["labels"] == ["Question codex", "Answered greg", "Approved codex"]


QA = "review(1, [ev('question', 'NEED_HUMAN', 2, 'Which?', { state: 'answered' }), ev('answer', null, 3, 'This one.')])"
NO_NOTES = "review(1, [ev('question', 'NEED_HUMAN', 2, 'Which?', { state: 'unknown' })%s])"


class TestNothingIsErased:
    def test_a_failed_refresh_keeps_the_record_and_says_so(self, page):
        r = page("""var feed = $('feed-list').children.length; RESULT.out = [];
                    for (var bad of [{ status: 500 }, { reject: true }, rec([], 'approved', null, { complete: false, problems: ['the record could not be read'] })]) {
                      await refresh(bad); RESULT.out.push([word(1), warning(), $('feed-list').children.length === feed && feed > 0]); RESULT.dropped = RESULT.dropped || (bad.reject && OFFLINE); await refresh(GOOD); RESULT.out.push(warning()); }""",
                 "OFFLINE = false, console.error = function () { OFFLINE = true; }, GOOD = rec([review(1, [ev('decision', 'APPROVE', 5, 'ok')])], 'approved', null)")
        for bad, good in zip(r["out"][::2], r["out"][1::2]):
            assert bad[0] == "Approved" and bad[1].startswith("Could not refresh. This is the record as read at ") and bad[2] is True and good == ""
        assert r["dropped"] is True                   # a lost connection is still the whole refresh's failure

    def test_an_answer_survives_a_failed_notes_read_and_a_new_decision_still_arrives(self, page):
        r = page(f"""await refresh(rec([{NO_NOTES % ""}], 'in-progress', 'reviewer', {{ notes_ok: false }}));
                    RESULT.text = part(1, 'rv-text'); RESULT.warning = warning(); RESULT.word = word(1);
                    await refresh(rec([{NO_NOTES % ", ev('decision', 'APPROVE', 9, 'ok')"}], 'approved', null, {{ notes_ok: false }}));
                    RESULT.then = part(1, 'rv-text'); RESULT.thenWord = word(1); RESULT.note = part(1, 'rv-note'); RESULT.still = warning();
                    await refresh(rec([{QA}], 'approved', null)); RESULT.recovered = warning();""", f"rec([{QA}])")
        assert r["text"] == ["Which?", "This one."] and r["word"] == "Answered"
        assert r["warning"].startswith("Notes could not be read. The answer shown was read at ") and r["still"] == r["warning"]
        assert r["then"] == ["Which?", "This one.", "ok"] and r["thenWord"] == "Approved" and r["note"] == [] and r["recovered"] == ""

    def test_first_loads(self, page):
        r = page("RESULT.w = warning(); RESULT.n = part(1, 'rv-note');", f"rec([{NO_NOTES % ''}], 'in-progress', 'reviewer', {{ notes_ok: false }})")
        assert r["w"] == "Notes could not be read. An answer may be missing here."
        assert r["n"][0] == "Whether it was answered could not be read."
        r = page("RESULT.w = warning(); RESULT.empty = text($('reviewer-empty')); RESULT.word = word(1);",
                 "rec([review(1, [])], 'approved', null, { complete: false, problems: ['1 line could not be read'] })")
        assert r["w"] == "This record is incomplete: 1 line could not be read." and r["empty"] == "" and r["word"] == "No decision in the record"
        r = page("RESULT.w = warning(); RESULT.empty = text($('reviewer-empty')); $('tab-history').click(); RESULT.feed = text($('feed-empty'));"
                 "await refresh(rec([])); RESULT.then = text($('reviewer-empty'));")
        assert r["w"] == "The review record could not be read." and r["empty"] == "" and r["feed"] == "The rounds could not be read."
        assert r["then"] == "No reviews yet for feat · impl."

    def test_a_late_answer_and_another_cycle(self, page):
        r = page("""var go = hold(); ANSWER = rec([review(1, [ev('decision', 'REQUEST_CHANGES', 5, 'old')])]); await refresh();       // asked, not answered
                    RESULT.asked = ASKED.filter(function (p) { return /rounds/.test(p); }).length;
                    cycle('other', 'plan', 'in-progress', 'reviewer'); go(); await wait(); await wait();
                    ANSWER = rec([]); await refresh(); RESULT.cards = lane().querySelectorAll('.rv-card').length; RESULT.empty = text($('reviewer-empty')); RESULT.warning = warning();
                    ANSWER = { status: 500 }; await refresh(); RESULT.after = warning();""",
                 "rec([review(1, [ev('decision', 'APPROVE', 5, 'ok')])], 'approved', null)")
        assert r["cards"] == 0 and r["empty"] == "No reviews yet for other · plan." and r["warning"] == ""
        assert r["after"] == "The review record could not be read."

    def test_an_empty_answer_does_not_replace_a_known_review(self, page):
        """The server found no cycle at all (its files gone): an empty, complete record."""
        r = page("""var gone = rec([], null, null, { cycle: { round: null, state: null, ready_for: null } }), feed = $('feed-list').children.length; RESULT.out = [];
                    for (var a of [gone, gone, GOOD]) { await refresh(a); RESULT.out.push([word(1), warning(), text($('reviewer-empty')), $('feed-list').children.length === feed && feed > 0]); }""",
                 "GOOD = rec([review(1, [ev('decision', 'APPROVE', 5, 'ok')])], 'approved', null)")
        for shown in r["out"][:2]:
            assert shown[0] == "Approved" and shown[1].startswith("Could not refresh. This is the record as read at ") and shown[2:] == ["", True]
        assert r["out"][2] == ["Approved", "", "", True]

    def test_nothing_where_a_record_is_expected(self, page):
        gone = "rec([], null, null, { complete: false, problems: ['the cycle\\'s record is missing'], cycle: { round: null, state: null, ready_for: null } })"
        r = page(f"""RESULT.first = [warning(), text($('reviewer-empty'))]; await refresh(rec([review(1, [])])); RESULT.back = [word(1), warning()];
                    await refresh({gone}); RESULT.lost = [word(1), warning().slice(0, 18)];""", gone)
        assert r["first"] == ["The review record could not be read.", ""]
        assert r["back"] == ["Waiting for review", ""] and r["lost"] == ["Waiting for review", "Could not refresh."]

    @pytest.mark.parametrize("trouble", ["ANSWER = { reject: true };", "BRIEFS = new Promise(function () {}); ANSWER = rec([review(1, [ev('decision', 'REQUEST_CHANGES', 9, 'new')])], 'in-progress', 'lead');",
                                         "ANSWER = { status: 500 };", "BRIEFS = { then: function (f, no) { return Promise.reject(new TypeError('no')).then(f, no); } }; ANSWER = rec([review(1, [])]);"])
    def test_history_never_shows_another_cycles_entries(self, page, trouble):
        r = page(f"""RESULT.before = $('feed-list').textContent.indexOf('the old approval') >= 0; cycle('other', 'plan', 'in-progress', 'reviewer'); {trouble} await refresh();
                    $('tab-history').click(); RESULT.list = $('feed-list').textContent; RESULT.title = $('feed-title').textContent; RESULT.meta = $('feed-meta').textContent; RESULT.empty = text($('feed-empty'));
                    var link = lane().querySelector('.rv-links .link-btn'); if (link) {{ link.click(); await wait(); }} RESULT.opened = document.activeElement.dataset.entry || null; RESULT.errors2 = ERRORS;
                    BRIEFS = null; cycle('feat', 'impl', 'approved', null); await refresh(GOOD);""",
                 "GOOD = rec([review(1, [ev('decision', 'APPROVE', 5, 'the old approval')])], 'approved', null)")
        assert r["before"] is True and r["list"] == "" and r["meta"] == "" and r["opened"] is None
        assert "other" in r["title"] and "feat" not in r["title"]
        assert r["empty"] == ("Reading the rounds…" if "BRIEFS" in trouble else "The rounds could not be read.")

    def test_going_back_to_a_cycle_lists_its_entries_again(self, page):
        r = page("""var n = $('feed-list').children.length; cycle('other', 'plan', 'in-progress', 'reviewer'); await refresh({ status: 500 });
                    cycle('feat', 'impl', 'approved', null); await refresh(GOOD); RESULT.same = n > 0 && $('feed-list').children.length === n;""",
                 "GOOD = rec([review(1, [ev('decision', 'APPROVE', 5, 'ok')])], 'approved', null)")
        assert r["same"] is True

    def test_an_older_answer_does_not_replace_a_newer_one(self, page):
        """A failed briefs request ends the refresh while its rounds request is still out."""
        r = page("""BRIEFS = { then: function (f, no) { return Promise.reject(new TypeError('no')).then(f, no); } }; var go = hold();
                    await refresh(rec([review(1, [])])); BRIEFS = null;
                    await refresh(rec([review(1, [ev('decision', 'APPROVE', 5, 'ok')])], 'approved', null)); RESULT.newer = word(1);
                    go(); await wait(); RESULT.after = word(1);""", "rec([])")
        assert r["newer"] == r["after"] == "Approved"

    def test_slow_briefs_do_not_hold_the_review(self, page):
        r = page("BRIEFS = new Promise(function () {}); await refresh(rec([review(1, [ev('decision', 'APPROVE', 5, 'ok')])], 'approved', null)); RESULT.word = word(1);", "rec([])")
        assert r["word"] == "Approved"


class TestText:
    def test_markup_is_text(self, page):
        r = page("RESULT.text = part(1, 'rv-text'); RESULT.imgs = lane().querySelectorAll('img, b').length;",
                 "rec([review(1, [ev('decision', 'APPROVE', 5, '<b>bold</b> <img src=x onerror=ERRORS.push(1)>', { by: '<img src=x>' })])], 'approved', null)")
        assert r["text"] == ["<b>bold</b> <img src=x onerror=ERRORS.push(1)>"] and r["imgs"] == 0

    @pytest.mark.parametrize("width", [1440, 960, 420])
    def test_the_longest_review_and_a_long_path_fit(self, page, width):
        longest = max((json.loads(l)["content"] for p in HANDOFFS.glob("*_rounds.jsonl") for l in p.read_text(encoding="utf-8").splitlines()
                       if json.loads(l)["role"] == "reviewer"), key=len)
        assert len(longest) >= 6554
        said = json.dumps(longest + "\n/a" + "/very-long-directory-name" * 12).replace("<", "\\u003c")
        r = page("""var list = lane(), body = card(1).querySelector('.rv-text'); RESULT.length = body.textContent.length; RESULT.wide = list.scrollWidth > list.clientWidth;
                    RESULT.clipped = [].filter.call(card(1).querySelectorAll('*'), function (n) { return n.scrollHeight > n.clientHeight + 2 && getComputedStyle(n).overflowY !== 'visible'; }).length;
                    list.scrollTop = 1e6; await wait(); RESULT.end = card(1).getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom + 1; RESULT.width = innerWidth;""",
                 f"rec([review(1, [ev('decision', 'APPROVE', 5, {said})])], 'approved', null)", frame_width=width)
        assert r["length"] == len(json.loads(said)) and r["width"] == width
        assert r["wide"] is False and r["clipped"] == 0 and r["end"] is True


class TestKeyboard:
    def test_every_control_is_reachable_and_shows_focus(self, page):
        r = page("""ACTIVITY = [turn('a', 2, 'finished', 14, 50)]; await refresh(); RESULT.top = lane().scrollTop; lane().scrollTop += 60; await wait(); RESULT.top2 = lane().scrollTop;
                    await refresh(rec([%s, %s, review(3, [ev('decision', 'APPROVE', 20, 'ok')])], 'approved', null));
                    var all = [].slice.call($('lane-reviewer').querySelectorAll('button, summary')).filter(shown);
                    RESULT.controls = all.map(function (b) { return b.textContent; }); RESULT.bad = [];
                    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }));
                    all.forEach(function (b) { b.focus({ focusVisible: true }); if (document.activeElement !== b || b.tabIndex < 0 || getComputedStyle(b).outlineStyle === 'none') RESULT.bad.push(b.textContent); });""" % (CHANGES, APPROVED),
                 f"rec([{CHANGES}, {APPROVED}], 'approved', null)")
        assert {"Submission", "Gate entry", "Earlier rounds (1)", "log", "New decision · Round 3"} <= set(r["controls"]), json.dumps(r)
        assert r["bad"] == []


class TestAPreChecksLog:
    """Phase 93: a pre-check's chip (and its row in the activity list) opens the log the gate wrote."""

    @pytest.fixture
    def strip(self, page):
        setup = """
          function run(status, more) { return Object.assign({ id: 'turn:g1', source: 'gate', kind: 'gate', role: 'gatekeeper', agent: 'gate', status: status, raw_status: status === 'running' ? 'running' : 'pass',
            started_at: t(1), ended_at: null, duration_ms: null, round: 1, phase: 'feat', type: 'impl', stem: 'g1', ref: { log: 'g1' }, detail: status === 'running' ? 'running' : 'pass', age_s: 5 }, more || {}); }
          function tails() { return ASKED.filter(function (p) { return p.indexOf('/api/tail') === 0; }); }
          function chip() { return document.querySelector('#checks-chips .check-chip'); }
          function out(where) { var b = document.querySelector((where || '#checks-log') + ' .act-lines'); return b ? [].map.call(b.children, function (n) { return n.textContent; }) : null; }
          function log(lines, more) { return function () { return Promise.resolve(reply(Object.assign({ path: '/p/g1.log', lines: lines, error: null }, more || {}))); }; }
          var MANY = []; for (var i = 0; i < 200; i++) MANY.push('line ' + i); MANY.push('GATE: PASS | tests ok');
        """
        return lambda scenario: page(setup + scenario, "rec([review(1, [])])")

    def test_the_chip_shows_the_log_from_its_end(self, strip):
        r = strip("""ACTIVITY = [run('finished')]; TAIL = log(MANY); await refresh(); RESULT.before = tails().length;
                     chip().click(); await wait(); await refresh(); await refresh();
                     var l = $('checks-log'); RESULT.n = out().length; RESULT.last = out().pop(); RESULT.asked = tails();
                     RESULT.scrolls = l.scrollHeight > l.clientHeight; RESULT.end = l.scrollTop + l.clientHeight >= l.scrollHeight - 1; RESULT.streams = SOURCES.filter(function (s) { return /g1/.test(s.url); }).length;
                     chip().click(); await wait(); RESULT.closed = out().length;""")
        assert r["before"] == 0 and r["asked"] == ["/api/tail?kind=gate&stem=g1&lines=2000"] and r["streams"] == 0
        assert (r["n"], r["last"], r["closed"]) == (201, "GATE: PASS | tests ok", 0) and r["scrolls"] and r["end"]

    @pytest.mark.parametrize("where", ["#checks-log", "#activity"])
    def test_left_open_while_the_run_ends(self, strip, where):
        r = strip(f"""ACTIVITY = [run('running')]; TAIL = log(['the tests', 'GATE: PASS']); await refresh(); chip().click(); await refresh();
                     RESULT.waiting = out('{where}'); RESULT.asked = tails().length;
                     ACTIVITY = [run('finished')]; await refresh(); RESULT.done = out('{where}'); await refresh(); RESULT.still = out('{where}');""")
        assert r["waiting"] == ["The test output appears here when the pre-check ends."] and r["asked"] == 0
        assert r["done"] == r["still"] == ["the tests", "GATE: PASS"]

    def test_a_run_that_vanished_then_got_its_record(self, strip):
        r = strip("""ACTIVITY = [run('running')]; TAIL = log([], { path: null }); await refresh(); chip().click(); ACTIVITY = []; await refresh(); await refresh(); RESULT.gone = out();
                     TAIL = log(['GATE: PASS']); ACTIVITY = [run('finished')]; await refresh(); RESULT.found = out();""")
        assert r["gone"][0].startswith("This pre-check left no log.") and r["found"] == ["GATE: PASS"]
        assert r["gone"][0].count("the process went away") == 1          # its rows share one item

    def test_the_record_overtakes_the_read_of_a_vanished_run(self, strip):
        r = strip("""var go = []; TAIL = function () { return new Promise(function (ok) { go.push(ok); }); }; var ans = function (l) { return reply({ path: '/p', lines: l, error: null }); };
                     ACTIVITY = [run('running')]; await refresh(); chip().click(); chip().click(); $('checks-log'); [].forEach.call(document.querySelectorAll('#activity .act-row .link-btn'), function (b) { if (b.textContent === 'hide') b.click(); });
                     chip().click(); ACTIVITY = []; await refresh(); ACTIVITY = [run('finished')]; await refresh(); RESULT.n = go.length;
                     go[1](ans(['whole log', 'GATE: PASS'])); await wait(); go[0](ans(['part'])); await wait(); RESULT.out = out();""")
        assert r["n"] == 2 and r["out"] == ["whole log", "GATE: PASS"]

    @pytest.mark.parametrize("item, says", [
        ("run('orphaned', { detail: 'abandoned — runner gone: runner pid 7 is dead' })", "Recorded: abandoned — runner gone: runner pid 7 is dead."),
        ("run('finished', { stem: null, ref: null })", "gatekeeper's entry in the Rounds tab")])
    def test_no_log_says_so(self, strip, item, says):
        r = strip(f"ACTIVITY = [{item}]; TAIL = log([], {{ path: null, message: 'no pre-check log' }}); await refresh(); chip().click(); await wait(); RESULT.out = out(); RESULT.asked = tails().length;")
        assert len(r["out"]) == 1 and r["out"][0].startswith("This pre-check left no log.") and says in r["out"][0]
        assert r["asked"] == (0 if "stem: null" in item else 1)

    @pytest.mark.parametrize("cycle", ["feat", "an-older-phase"])
    def test_a_run_with_no_stem_says_so_in_the_activity_list(self, strip, cycle):
        """An older cycle's run has no chip: the list is the only way to it."""
        r = strip(f"""ACTIVITY = [run('finished', {{ id: 'gate:1', stem: null, ref: null, phase: '{cycle}' }})]; await refresh(); $('all-activity').open = true; await wait(); RESULT.chip = !!chip();
                     var b = [].filter.call(document.querySelectorAll('#activity .link-btn'), shown); RESULT.buttons = b.map(text); b[0].click(); await wait(); RESULT.out = out('#activity');
                     RESULT.shown = shown(document.querySelector('#activity .act-lines')); b[0].click(); await wait(); RESULT.closed = out('#activity');
                     RESULT.asked = tails().length; RESULT.streams = SOURCES.filter(function (s) {{ return /activity/.test(s.url); }}).length;""")
        assert r["chip"] is (cycle == "feat") and r["buttons"] == ["log"] and r["shown"] is True
        assert len(r["out"]) == 1 and r["out"][0].startswith("This pre-check left no log.") and r["closed"] == []
        assert r["asked"] == r["streams"] == 0

    @pytest.mark.parametrize("bad", ["function () { return Promise.reject(new TypeError('no')); }", "function () { return Promise.resolve(reply({}, 500)); }",
                                     "log([], { error: 'Permission denied' })", "function () { return Promise.resolve(reply({})); }"])
    def test_a_failed_read_says_so_and_reopening_tries_again(self, strip, bad):
        r = strip(f"""ACTIVITY = [run('finished')]; TAIL = {bad}; await refresh(); chip().click(); await wait(); await refresh(); RESULT.bad = out(); RESULT.asked = tails().length;
                     TAIL = log(['GATE: PASS']); chip().click(); chip().click(); await wait(); RESULT.again = out();""")
        assert r["bad"] == ["The log could not be read. Close and open it to try again."] and r["asked"] == 1
        assert r["again"] == ["GATE: PASS"]

    def test_a_late_answer_for_a_closed_or_reopened_block_is_dropped(self, strip):
        r = strip("""var go = []; TAIL = function () { return new Promise(function (ok) { go.push(ok); }); }; var ans = function (l) { return reply({ path: '/p', lines: l, error: null }); };
                     ACTIVITY = [run('finished')]; await refresh(); chip().click(); await wait(); RESULT.reading = out(); chip().click(); chip().click(); await wait();
                     go[0](ans(['old'])); await wait(); RESULT.afterOld = out(); go[1](ans(['new'])); await wait(); RESULT.afterNew = out();
                     chip().click(); chip().click(); await wait(); chip().click(); go[2](ans(['late'])); await wait(); RESULT.closed = out();""")
        assert r["reading"] == r["afterOld"] == ["Reading the log…"] and r["afterNew"] == ["new"] and r["closed"] == []

    def test_the_cap_and_an_empty_file(self, strip):
        r = strip("""var L = []; for (var i = 0; i < 2000; i++) L.push('l' + i); ACTIVITY = [run('finished')]; TAIL = log(L); await refresh(); chip().click(); await wait(200);
                     RESULT.note = out()[0]; RESULT.n = out().length; chip().click(); TAIL = log([]); chip().click(); await wait(); RESULT.empty = out();""")
        assert "last 2,000 lines" in r["note"] and "/p/g1.log" in r["note"] and r["n"] == 2001 and r["empty"] == ["(empty log)"]
