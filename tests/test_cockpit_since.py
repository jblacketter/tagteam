"""Phase 94: "since I last looked". First what the server says was recorded after a line of each cycle's
rounds file (and that asking writes nothing), then the row of the shipped page."""

from __future__ import annotations

import html as _html
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

import pytest

from tagteam import cockpit_api as capi
from tagteam import controls, db
from tests.test_cockpit_review import HANDOFFS, at, entry
from tests.test_cockpit_sessions import WEB, network  # noqa: F401
from tests.test_headless import project, _init_cycle  # noqa: F401

SUBMIT = entry("lead", "SUBMIT_FOR_REVIEW", 0)
STATES = {"APPROVE": ("approved", None), "NEED_HUMAN": ("needs-human", None), "ESCALATE": ("escalated", None),
          "REQUEST_CHANGES": ("in-progress", "lead"), "SUBMIT_FOR_REVIEW": ("in-progress", "reviewer")}


def say(action, minute, n=1, text="words", **more):
    return {**entry("reviewer", action, minute, text), "round": n, **more}


def write(root, cid, *entries, state=None, folder="docs/handoffs", tail=""):
    """A cycle as `cycle init/add` leave it: the rounds file and its status."""
    d = root / folder
    d.mkdir(parents=True, exist_ok=True)
    rows = [{"round": 1, **e} if isinstance(e, dict) else e for e in entries]
    (d / f"{cid}_rounds.jsonl").write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows) + tail)
    last = [r for r in rows if isinstance(r, dict)][-1:]
    st, ready = state or (STATES.get(last[0]["action"], ("in-progress", "reviewer")) if last else ("in-progress", "reviewer"))
    status = {"state": st, "round": last[0]["round"] if last else 1, "lead": "claude", "reviewer": "codex"}
    if ready:
        status["ready_for"] = ready
    (d / f"{cid}_status.json").write_text(json.dumps(status))


def index(root):
    return {c["id"]: c for c in capi.since_payload(root)["cycles"]}


def news(root, *asked):
    return capi.since_payload(root, "/".join(asked))["phases"]


def files(root):
    """Every file with its content. An open database's `-shm` is SQLite's own list of readers: only its name."""
    return {p.relative_to(root).as_posix(): p.name.endswith("-shm") or p.read_bytes() for p in root.rglob("*") if p.is_file()}


class TestTheIndex:
    def test_where_each_record_stands(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, say("APPROVE", 1))
        write(tmp_path, "a_impl", SUBMIT, say("REQUEST_CHANGES", 5), {**SUBMIT, "round": 2, "ts": at(6)})
        write(tmp_path, "b_plan", {**SUBMIT, "ts": at(9)})
        got = capi.since_payload(tmp_path)
        assert got == {"problems": [], "cycles": [
            {"id": "a_impl", "born": at(0), "lines": 3, "last": 2, "ts": at(5), "damaged": 0},
            {"id": "a_plan", "born": at(0), "lines": 2, "last": 2, "ts": at(1), "damaged": 0},
            {"id": "b_plan", "born": at(9), "lines": 1, "last": 0, "ts": None, "damaged": 0}]}

    def test_only_the_reviewers_own_entries_are_news(self, tmp_path):
        write(tmp_path, "a_impl", SUBMIT, say("NEED_HUMAN", 1), say("APPROVE", 2, text="[ARBITER RULING by greg] fine"),
              {**SUBMIT, "action": "AMEND"}, {**entry("gatekeeper", "GATE_PASS", 3), "round": 1})
        assert index(tmp_path)["a_impl"]["last"] == 2

    def test_no_records_is_empty_and_no_folder_listing_is_an_error(self, tmp_path):
        assert capi.since_payload(tmp_path) == {"cycles": [], "problems": []}
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "handoffs").write_text("a file")
        with pytest.raises(OSError):
            capi.since_payload(tmp_path)

    def test_an_unreadable_record_is_named_and_hides_no_other(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, say("APPROVE", 1))
        for name, data in (("b", b"\xff\xfe\n"), ("c", None)):
            f = tmp_path / "docs/handoffs" / f"{name}_plan_rounds.jsonl"
            f.mkdir() if data is None else f.write_bytes(data)
        got = capi.since_payload(tmp_path)
        assert got["problems"] == ["b_plan", "c_plan"] and [c["id"] for c in got["cycles"]] == ["a_plan"]

    def test_a_damaged_line_is_in_the_index_without_any_reviewer_entry(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, "{broken", "[1]", {**SUBMIT, "round": 2})
        c = index(tmp_path)["a_plan"]
        assert (c["last"], c["damaged"], c["lines"]) == (0, 3, 4)
        p, = news(tmp_path, "a_plan:0")
        assert p["text"] == "" and p["problems"] == ["2 lines could not be read"] and p["cycles"][0]["through"] == 4
        assert news(tmp_path, "a_plan:3")[0]["problems"] == []              # said once, then behind the mark

    def test_a_line_still_being_written_is_not_counted_yet(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, tail=json.dumps(say("APPROVE", 1)))
        c = index(tmp_path)["a_plan"]
        assert (c["last"], c["lines"], c["damaged"]) == (0, 1, 0)
        assert news(tmp_path, "a_plan:0")[0]["cycles"][0]["through"] == 1
        (tmp_path / "docs/handoffs/a_plan_rounds.jsonl").open("a").write("\n")
        assert index(tmp_path)["a_plan"]["last"] == 2

    def test_a_half_written_letter_does_not_make_the_record_unreadable(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT)
        (tmp_path / "docs/handoffs/a_plan_rounds.jsonl").open("ab").write('{"x": "é'.encode()[:-1])
        assert capi.since_payload(tmp_path)["problems"] == [] and index(tmp_path)["a_plan"]["lines"] == 1

    def test_the_legacy_folder_is_read_and_docs_wins(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, say("APPROVE", 1), folder=".tagteam/legacy")
        write(tmp_path, "b_plan", SUBMIT, say("APPROVE", 1), folder=".tagteam/legacy")
        write(tmp_path, "b_plan", SUBMIT)
        assert {k: c["last"] for k, c in index(tmp_path).items()} == {"a_plan": 2, "b_plan": 0}


def text(tmp_path, ctype, *entries, after=0, **kw):
    write(tmp_path, f"x_{ctype}", *entries, **kw)
    return news(tmp_path, f"x_{ctype}:{after}")[0]["text"]


class TestTheWords:
    RC, Q, E = (lambda self, n, m=1: say("REQUEST_CHANGES", m, n)), "NEED_HUMAN", "ESCALATE"

    def test_approved_and_sent_back(self, tmp_path):
        ok, rc = (lambda n: say("APPROVE", 9, n)), self.RC
        assert text(tmp_path, "plan", SUBMIT, ok(1)) == "plan approved"
        assert text(tmp_path, "impl", SUBMIT, ok(3)) == "implementation approved (round 3)"
        assert text(tmp_path, "impl", SUBMIT, rc(1), ok(2)) == "implementation sent back once, then approved (round 2)"
        assert text(tmp_path, "plan", SUBMIT, rc(1), rc(2), rc(3), ok(4)) == "plan sent back 3 times, then approved (round 4)"
        assert text(tmp_path, "impl", SUBMIT, rc(1)) == "implementation sent back (round 1)"
        assert text(tmp_path, "impl", SUBMIT, rc(1), rc(2)) == "implementation sent back twice (round 2)"

    def test_only_what_lies_after_the_line_is_said(self, tmp_path):
        assert text(tmp_path, "impl", SUBMIT, self.RC(1), self.RC(2), say("APPROVE", 9, 3), after=2) == \
            "implementation sent back once, then approved (round 3)"

    def test_waiting_for_the_arbiter(self, tmp_path):
        assert text(tmp_path, "plan", SUBMIT, say(self.Q, 1)) == "plan: a question is waiting for you"
        assert text(tmp_path, "plan", SUBMIT, say(self.E, 1)) == "plan escalated to you"
        assert text(tmp_path, "plan", SUBMIT, self.RC(1), say(self.Q, 2, 2)) == "plan: a question is waiting for you, after: sent back once"
        # the tenth stale round escalates by itself, with no entry of its own
        assert text(tmp_path, "impl", SUBMIT, self.RC(1), state=("escalated", None)) == "implementation sent back (round 1), escalated to you"

    def test_ruled_on_is_not_answered(self, tmp_path):
        ruling = say("APPROVE", 5, text="[ARBITER RULING by greg] go")
        assert text(tmp_path, "plan", SUBMIT, say(self.Q, 1), ruling) == "plan: asked you a question, ruled on"
        assert text(tmp_path, "plan", SUBMIT, say(self.E, 1), ruling) == "plan escalated to you, ruled on"
        events = news(tmp_path, "x_plan:0")[0]["cycles"][0]["events"]
        assert [(e["kind"], e["answered_by"]) for e in events] == [("question", "ruling"), ("ruling", None)]
        back = {**ruling, "action": "REQUEST_CHANGES"}
        assert text(tmp_path, "plan", SUBMIT, say(self.E, 1), back, say("APPROVE", 9, 2)) == "plan escalated to you, ruled on, then approved (round 2)"

    def test_without_the_notes_nothing_is_claimed_about_an_answer(self, tmp_path):
        for action, words in ((self.Q, "plan: asked you a question"), (self.E, "plan escalated to you")):
            assert text(tmp_path, "plan", SUBMIT, say(action, 1), state=("in-progress", "reviewer")) == words

    def test_an_action_nobody_listed_keeps_its_name(self, tmp_path):
        assert text(tmp_path, "impl", SUBMIT, say("SHRUG", 1), say("APPROVE", 2)) == "implementation: recorded SHRUG, then approved (round 1)"

    def test_answered_with_a_note(self, project):  # noqa: F811
        from tagteam import cycle
        for phase, action, words in (("q", "NEED_HUMAN", "plan: asked you a question, answered"), ("e", "ESCALATE", "plan escalated to you, answered")):
            _init_cycle(project, phase)
            cycle.add_round(phase, "plan", "reviewer", action, 1, "Which?", str(project), updated_by="Codex")
            assert controls.rule_command(["answer", "--to", "reviewer", "--content", "The second.", "--by", "greg"], project) == 0
            assert news(project, f"{phase}_plan:0")[0]["text"] == words

    def test_every_recorded_cycle_of_this_repo_says_every_entry(self, tmp_path):
        shutil.copytree(HANDOFFS, tmp_path / "docs" / "handoffs")
        got = capi.since_payload(tmp_path)
        assert got["problems"] == [] and len(got["cycles"]) > 100
        for c in got["cycles"]:
            raw = [json.loads(line) for line in (HANDOFFS / f"{c['id']}_rounds.jsonl").read_text().splitlines()]
            said = [(n, e) for n, e in enumerate(raw, 1) if e["role"] == "reviewer" and not e["content"].startswith("[ARBITER")]
            assert c["last"] == (said[-1][0] if said else 0), c["id"]
            for after in {0, c["last"] - 1} - {-1}:
                p, = news(tmp_path, f"{c['id']}:{after}")
                events = [e for e in p["cycles"][0]["events"] if e["kind"] != "ruling"]
                assert [(e["action"], e["ts"]) for e in events] == [(e["action"], e["ts"]) for n, e in said if n > after], c["id"]
                assert bool(p["text"]) == bool(events) and p["problems"] == [], c["id"]
                backs = sum(e["action"] == "REQUEST_CHANGES" for e in events)
                if backs > 1:
                    assert f"sent back {'twice' if backs == 2 else f'{backs} times'}" in p["text"], c["id"]


class TestLinesNotTimes:
    def test_equal_earlier_and_sub_millisecond_times_are_all_news(self, tmp_path):
        base = "2026-12-24T20:01:00.123"
        first, *late = [{**say("REQUEST_CHANGES", 1, n), "ts": ts} for n, ts in
                        enumerate((base + "456+00:00", base + "456+00:00", base + "457+00:00", "2020-01-01T00:00:00+00:00", ""), 1)]
        write(tmp_path, "a_impl", SUBMIT, first, *late)
        c, = news(tmp_path, "a_impl:2")[0]["cycles"]
        assert [e["round"] for e in c["events"]] == [2, 3, 4, 5] and c["through"] == 6

    def test_a_cycle_started_over_has_another_birth(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, say("REQUEST_CHANGES", 1), say("APPROVE", 2, 2))
        old = index(tmp_path)["a_plan"]["born"]
        write(tmp_path, "a_plan", {**SUBMIT, "ts": at(30)}, say("APPROVE", 31))
        assert index(tmp_path)["a_plan"]["born"] != old
        assert news(tmp_path, "a_plan:0")[0]["cycles"][0]["born"] == index(tmp_path)["a_plan"]["born"]

    def test_through_and_events_are_one_read(self, tmp_path, monkeypatch):
        """An entry written while the answer is made is in both or in neither."""
        write(tmp_path, "a_impl", SUBMIT, say("REQUEST_CHANGES", 1))
        f = tmp_path / "docs/handoffs/a_impl_rounds.jsonl"
        real = capi._snapshot

        def then_a_write(path):
            got = real(path)
            with f.open("a") as out:
                out.write(json.dumps(say("APPROVE", 2, 2)) + "\n")
            return got
        monkeypatch.setattr(capi, "_snapshot", then_a_write)
        c, = news(tmp_path, "a_impl:0")[0]["cycles"]
        assert c["through"] == 1 + len(c["events"])


class TestAsking:
    def test_the_order_asked_for_plan_first_and_one_line_of_text(self, tmp_path):
        for p in "ab":
            write(tmp_path, f"{p}_plan", SUBMIT, say("APPROVE", 1, text="\n\n  " + "x" * 300 + "\nmore"))
            write(tmp_path, f"{p}_impl", SUBMIT, say("APPROVE", 2))
        got = news(tmp_path, "b_impl:0", "a_plan:0", "b_plan:0")
        assert [(p["phase"], [c["id"] for c in p["cycles"]]) for p in got] == [("b", ["b_plan", "b_impl"]), ("a", ["a_plan"])]
        assert got[0]["text"] == "plan approved · implementation approved (round 1)"
        assert got[1]["cycles"][0]["events"][0]["first"] == "x" * 160

    @pytest.mark.parametrize("cycles", ["", "a_plan", "a_plan:", "a_plan:-1", "a_plan:1.5", "a_other:1", ":1", "a_plan:1/", "a_plan:٣",
                                        "/".join(f"p{i}_plan:0" for i in range(21))])
    def test_a_malformed_question(self, tmp_path, cycles):
        with pytest.raises(ValueError):
            capi.since_payload(tmp_path, cycles)

    def test_one_unreadable_record_does_not_hide_the_other(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, say("APPROVE", 1))
        write(tmp_path, "a_impl", SUBMIT, say("APPROVE", 1))
        (tmp_path / "docs/handoffs/a_plan_rounds.jsonl").write_bytes(b"\xff\n")
        p, = news(tmp_path, "a_plan:0", "a_impl:0")
        assert p["problems"] == ["the plan record could not be read"] and [c["id"] for c in p["cycles"]] == ["a_impl"]
        assert news(tmp_path, "gone_plan:0")[0]["problems"] == ["the plan record could not be read"]

    def test_the_route(self, tmp_path):
        from types import SimpleNamespace
        from urllib.parse import quote, urlparse
        from tagteam.server import CockpitRouter
        write(tmp_path, "a_plan", SUBMIT, say("APPROVE", 1))

        def get(path):
            sent = []
            h = SimpleNamespace(_send_json=lambda body, status=200: sent.append((status, body)))
            router = CockpitRouter.__new__(CockpitRouter)
            router.project_dir = str(tmp_path)
            u = urlparse(path)
            assert router._cockpit_get(h, u, u.path)
            return sent[0]
        assert get("/api/since") == (200, capi.since_payload(tmp_path))
        assert get("/api/since?cycles=" + quote("a_plan:0", safe="")) == (200, capi.since_payload(tmp_path, "a_plan:0"))
        assert get("/api/since?cycles=nonsense")[0] == 400
        shutil.rmtree(tmp_path / "docs/handoffs")
        (tmp_path / "docs/handoffs").write_text("")
        assert get("/api/since")[0] == 500


class TestItWritesNothing:
    def ask(self, root):
        before = files(root)
        capi.since_payload(root)
        got = news(root, "a_plan:0")
        assert files(root) == before
        return got[0]["text"]

    def test_without_a_database(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, say("NEED_HUMAN", 1), state=("in-progress", "reviewer"))
        assert self.ask(tmp_path) == "plan: asked you a question" and not (tmp_path / ".tagteam").exists()

    def test_with_one_and_with_an_old_one(self, tmp_path):
        write(tmp_path, "a_plan", SUBMIT, say("NEED_HUMAN", 1), state=("in-progress", "reviewer"))
        conn = db.connect(project_dir=str(tmp_path))
        db.add_interjection(conn, ts=at(2), note="[ARBITER ANSWER by greg] two", by="greg", phase="a", cycle_type="plan", round_=1)
        conn.close()
        assert self.ask(tmp_path) == "plan: asked you a question, answered"
        raw = sqlite3.connect(tmp_path / ".tagteam/tagteam.db")
        raw.execute("PRAGMA user_version = 1")
        raw.execute("DROP TABLE interjections")
        raw.commit()
        raw.close()
        assert self.ask(tmp_path) == "plan: asked you a question"
        raw = sqlite3.connect(tmp_path / ".tagteam/tagteam.db")
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 1
        raw.close()


# ---------------------------------------------------------------------------------------------------
# The page: the shipped cockpit in Chromium, only the network stubbed. FILES models the rounds files;
# `test_the_model_answers_like_the_server` keeps it honest.
# ---------------------------------------------------------------------------------------------------

_STUBS = r"""
var ERRORS = [], ASKED = [], CHANGE = [], FILES = {}, BROKEN = [], FAIL = null, HOLD = null, HOOK = null, NOTEXT = false;
window.addEventListener('error', function (e) { ERRORS.push(String(e.message)); });
window.addEventListener('unhandledrejection', function (e) { ERRORS.push(String(e.reason)); });
window.EventSource = function () { this.addEventListener = function (n, f) { if (n === 'change') CHANGE.push(f); }; this.close = function () {}; };
window.EventSource.CLOSED = 2;
function reply(body, status) { status = status || 200; body = JSON.parse(JSON.stringify(body));
  return { ok: status < 400, status: status, json: function () { return Promise.resolve(body); } }; }
function t(min) { return '2026-12-24T20:' + String(min).padStart(2, '0') + ':00+00:00'; }
// one file: {born, rows: [action or null (a submission) or 'BAD']}, times by position
function file(born, rows, min) { return { born: born, rows: rows, min: min || 1 }; }
function newest(f) { for (var i = f.rows.length; i > 0; i--) if (f.rows[i - 1] && f.rows[i - 1] !== 'BAD') return i; return 0; }
function indexOf() {
  var ids = Object.keys(FILES).filter(function (id) { return BROKEN.indexOf(id) < 0; });
  return { problems: BROKEN.slice(), cycles: ids.map(function (id) { var f = FILES[id], n = newest(f);
    return { id: id, born: f.born, lines: f.rows.length, last: n, ts: n ? t(f.min + n) : null, damaged: f.rows.lastIndexOf('BAD') + 1 }; })
    .sort(function (a, b) { return a.ts === b.ts ? 0 : (a.ts || '') < (b.ts || '') ? 1 : -1; }) };
}
function newsOf(asked) {
  var phases = [];
  asked.split('/').forEach(function (item) {
    var cut = item.lastIndexOf(':'), id = item.slice(0, cut), after = +item.slice(cut + 1), f = FILES[id], name = id.replace(/_(plan|impl)$/, '');
    var p = phases.filter(function (x) { return x.phase === name; })[0];
    if (!p) phases.push(p = { phase: name, text: '', cycles: [], problems: [] });
    if (BROKEN.indexOf(id) >= 0) { p.problems.push('the plan record could not be read'); return; }
    var bad = f.rows.filter(function (a, i) { return a === 'BAD' && i + 1 > after; }).length, events = [];
    f.rows.forEach(function (a, i) { if (a && a !== 'BAD' && i + 1 > after) events.push({ round: i, first: 'first line ' + i, kind: 'decision', action: a, by: 'codex', ts: t(f.min + i + 1), state: null, answered_by: null, id: 'r' + i }); });
    if (bad) p.problems.push(bad + ' line could not be read');
    p.text = [p.text].concat(events.map(function (e) { return e.action.toLowerCase(); })).filter(Boolean).join(', ');
    p.cycles.push({ id: id, type: id.slice(-4), born: f.born, through: f.rows.length, events: events });
  });
  return { phases: phases };
}
window.fetch = function (path) {
  ASKED.push(path);
  var bare = path.split('?')[0], q = path.split('?cycles=')[1];
  if (bare === '/api/since') {
    if (FAIL === 'all' || (FAIL === 'news' && q)) return Promise.reject(new TypeError('Failed to fetch'));
    if (FAIL === 500) return Promise.resolve(reply({}, 500));
    var body = q ? newsOf(decodeURIComponent(q)) : indexOf(), h = HOLD; HOLD = null;
    if (HOOK) { var hook = HOOK; HOOK = hook(q) || null; }
    return h ? h.then(function () { return reply(body); }) : Promise.resolve(reply(body));
  }
  if (/^\/api\/rounds\//.test(bare) && !NOTEXT) {
    var f = FILES[decodeURIComponent(bare.slice(12))] || { rows: [] };
    return Promise.resolve(reply({ html: '', rounds: [], record: { complete: true, problems: [], notes_ok: true, roster: {}, cycle: {}, reviews: f.rows.map(function (a, i) {
      return { round: i, submissions: [], gate: null, events: a && a !== 'BAD' ? [{ id: 'r' + i, kind: 'decision', action: a, by: 'codex', ts: t(1), state: null, text: 'first line ' + i + '\n\nthe whole text ' + i }] : [] }; }) } }));
  }
  var b = NETWORK[bare];
  return Promise.resolve(reply(b || { error: 'not stubbed' }, b ? 200 : 404));
};
var KEY = 'tagteam.cockpit.seen:' + NETWORK['/api/now'].project_dir;
function $(id) { return document.getElementById(id); }
function wait(ms) { return new Promise(function (r) { setTimeout(r, ms || 60); }); }
async function refresh() { CHANGE.forEach(function (f) { f({}); }); await wait(); }
function seen(node) { return !!node && node.checkVisibility({ visibilityProperty: true }); }
function line() { return $('since-line').textContent; }
function more() { return $('since-more').textContent; }
function mark() { return JSON.parse(localStorage.getItem(KEY)); }
function put(cycles) { localStorage.setItem(KEY, JSON.stringify({ at: '2026-12-24T19:00:00.000Z', cycles: cycles })); }
function items() { return [].map.call(document.querySelectorAll('.since-item'), function (b) { return b.firstChild.textContent + '|' + b.lastChild.textContent; }); }
async function got() { $('since-got').click(); await wait(); }
var SENT = null, OK = 'APPROVE', RC = 'REQUEST_CHANGES';
"""


@pytest.fixture
def page(network):  # noqa: F811
    from tests.test_cockpit_activity import _find_chromium
    chrome = _find_chromium()

    def run(before, scenario, frame_width=None):
        """`before` runs ahead of the page's own script: the files and what this browser remembers."""
        if not chrome:
            pytest.skip("no Chromium/Chrome found (set TAGTEAM_TEST_CHROME)")
        doc = (WEB / "cockpit.html").read_text(encoding="utf-8")
        css, script = '<link rel="stylesheet" href="/cockpit.css">', '<script src="/cockpit.js"></script>'
        assert css in doc and script in doc
        doc = doc.replace(css, "<style>" + (WEB / "cockpit.css").read_text(encoding="utf-8") + "</style>")
        doc = doc.replace(script, "<pre id='RESULT' class='hidden'></pre><script>var NETWORK = "
                          + json.dumps(network).replace("<", "\\u003c") + ";" + _STUBS + before + "</script><script>"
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


# a: seen up to its submission, then approved. b: seen in full.
STORY = "FILES = { a_impl: file('A', [SENT, OK], 10), b_plan: file('B', [SENT, OK]) }; put({ a_impl: ['A', 1], b_plan: ['B', 2] });"
BUTTONS = "[seen($('since-details')), seen($('since-got'))]"


class TestTheRow:
    def test_news_its_details_and_the_whole_text(self, page):
        r = page(STORY, """RESULT.line = line(); RESULT.more = more(); RESULT.buttons = %s; RESULT.said = $('since-said').textContent;
            RESULT.boxBefore = seen($('since-box')); $('since-details').click(); await wait(); RESULT.items = items();
            var b = document.querySelector('.since-item'); b.click(); await wait(); RESULT.full = b.nextSibling.textContent; RESULT.exp = b.getAttribute('aria-expanded');
            b.click(); RESULT.closed = seen(b.nextSibling); RESULT.tab = document.querySelector('.tab.active').dataset.tab;""" % BUTTONS)
        assert r["line"].startswith("Since ") and r["line"].endswith(" · a: approve") and r["more"] == ""
        assert r["buttons"] == [True, True] and r["said"] == "a: approve" and r["boxBefore"] is False
        assert r["items"] == ["Approved|first line 1"] and r["full"] == "first line 1\n\nthe whole text 1"
        assert r["exp"] == "true" and r["closed"] is False and r["tab"] == "now"

    def test_only_got_it_clears_it(self, page):
        r = page(STORY, """var m = localStorage.getItem(KEY); await refresh(); window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange'));
            window.scrollTo(0, 500); $('since-details').click(); await wait(); $('since-details').click(); await refresh();
            RESULT.kept = localStorage.getItem(KEY) === m; RESULT.line = line(); await got(); RESULT.after = line(); RESULT.mark = mark().cycles;
            RESULT.buttons = %s; RESULT.focus = document.activeElement.id; await refresh(); RESULT.again = line();""" % BUTTONS)
        assert r["kept"] is True and r["line"].endswith("a: approve")
        assert r["after"].startswith("Nothing new since ") and r["again"] == r["after"]
        assert r["mark"] == {"a_impl": ["A", 2], "b_plan": ["B", 2]} and r["buttons"] == [False, False] and r["focus"] == "since"

    def test_a_reload_keeps_the_news_and_then_the_mark(self, page):
        mark = json.dumps(page(STORY, "await got(); RESULT.mark = mark().cycles;")["mark"])
        after = page(STORY + f"put({mark});", "RESULT.line = line();")
        assert after["line"].startswith("Nothing new since ")

    @pytest.mark.parametrize("width", [420, 960, 1440])
    def test_news_does_not_move_the_lanes_or_the_open_list(self, page, width):
        r = page(STORY.replace("['A', 1]", "['A', 2]"), """function at() { var b = $('lanes').getBoundingClientRect(); return [b.top, b.height]; }
            RESULT.none = line(); RESULT.a = at(); FILES.c_plan = file('C', [SENT, RC], 30); await refresh(); RESULT.line = line(); RESULT.b = at();
            $('since-details').click(); await wait(); var list = $('since-list').innerHTML; function item() { return document.querySelector('.since-item').getBoundingClientRect().top; }
            RESULT.open = at().concat(item()); FILES.c_plan.rows.push(SENT, OK); await refresh(); RESULT.open2 = at().concat(item());
            RESULT.frozen = $('since-list').innerHTML === list; RESULT.newer = seen($('since-newer')) && $('since-newer').textContent;""", frame_width=width)
        assert r["none"].startswith("Nothing new") and r["line"].endswith("c: request_changes") and r["a"] == r["b"]
        assert r["frozen"] is True and r["newer"] == "1 newer" and r["open"] == r["open2"]

    def test_got_it_marks_only_the_frozen_list(self, page):
        r = page(STORY, """$('since-details').click(); await wait(); FILES.a_impl.rows.push(SENT, RC); FILES.c_plan = file('C', [SENT, OK], 30); await refresh();
            RESULT.newer = $('since-newer').textContent; await got(); RESULT.mark = mark().cycles; RESULT.line = line(); RESULT.more = more();
            $('since-details').click(); await wait(); RESULT.items = items();""")
        assert r["newer"] == "2 newer" and r["mark"]["a_impl"] == ["A", 2] and "c_plan" not in r["mark"]
        assert "c: approve" in r["line"] and r["more"] == "+ 1 more phase"
        assert r["items"] == ["Plan approved|first line 1", "Changes requested|first line 3"]

    def test_showing_the_newer_ones(self, page):
        r = page(STORY, """$('since-details').click(); await wait(); FILES.a_impl.rows.push(SENT, RC); await refresh(); $('since-newer').click(); await wait();
            RESULT.items = items(); RESULT.button = seen($('since-newer'));""")
        assert r["items"] == ["Approved|first line 1", "Changes requested|first line 3"] and r["button"] is False

    def test_an_entry_recorded_after_the_last_refresh_stays_news(self, page):
        r = page(STORY, "FILES.a_impl.rows.push(SENT, RC); await got(); RESULT.mark = mark().cycles.a_impl; RESULT.line = line();")
        assert r["mark"] == ["A", 2] and r["line"].endswith("a: request_changes")

    def test_an_answer_from_before_the_press_does_not_bring_it_back(self, page):
        r = page(STORY, """var go; HOLD = new Promise(function (r) { go = r; }); await refresh(); $('since-got').click(); await wait(); RESULT.during = line();
            go(); await wait(); RESULT.line = line();""")
        assert "approve" not in r["during"] and r["line"].startswith("Nothing new since ")

    def test_nor_does_the_news_already_asked_for_with_the_old_mark(self, page):
        r = page(STORY, """var go; HOOK = function () { HOLD = new Promise(function (r) { go = r; }); }; await refresh(); RESULT.held = !!go;
            var lines = []; new MutationObserver(function () { lines.push(line()); }).observe($('since-line'), { childList: true, characterData: true, subtree: true });
            $('since-got').click(); await wait(); go(); await wait(); RESULT.lines = lines;""")
        assert r["held"] is True and r["lines"] and not [x for x in r["lines"] if "approve" in x]

    def test_a_text_that_cannot_be_read_can_be_tried_again(self, page):
        r = page(STORY, """NOTEXT = true; $('since-details').click(); await wait(); var b = document.querySelector('.since-item'); b.click(); await wait();
            RESULT.bad = b.nextSibling.textContent; NOTEXT = false; b.nextSibling.querySelector('button').click(); await wait(); RESULT.good = b.nextSibling.textContent;""")
        assert r["bad"] == "The full text could not be read. Try again" and r["good"].endswith("the whole text 1")

    @pytest.mark.parametrize("width", [420, 960, 1440])
    def test_it_fits(self, page, width):
        long = "a-phase-with-quite-a-long-name-" * 4
        r = page(f"FILES = {{ '{long}_impl': file('A', [SENT, RC, SENT, OK], 10), b_plan: file('B', [SENT, OK]) }}; put({{}});", """
            var row = document.querySelector('.since-row'), box = row.getBoundingClientRect(); RESULT.h = box.height;
            function inside() { box = row.getBoundingClientRect(); return [].every.call(row.children, function (c) { var b = c.getBoundingClientRect(); return !b.width || b.left >= box.left && b.right <= box.right + 0.5 && b.top >= box.top && b.bottom <= box.bottom; }); }
            RESULT.inside = inside(); RESULT.text = $('since-line').getBoundingClientRect().width; $('since-details').click(); await wait(); document.querySelector('.since-item').click(); await wait();
            for (var i = 0; i < 12; i++) FILES['n' + i + '_plan'] = file('N', [SENT, OK], 30); await refresh(); RESULT.newer = $('since-newer').textContent; RESULT.insideOpen = inside();
            RESULT.scroll = [document.documentElement.scrollWidth - document.documentElement.clientWidth, $('since-box').scrollWidth - $('since-box').clientWidth];
            $('since-details').click(); await got(); RESULT.h2 = row.getBoundingClientRect().height;""", frame_width=width)
        assert r["inside"] is r["insideOpen"] is True and r["newer"] == "12 newer" and r["h"] == r["h2"] == (62 if width == 420 else 38) and r["text"] > 300
        assert max(r["scroll"]) <= 0

    def test_said_once_and_politely(self, page):
        r = page(STORY, """var n = 0; new MutationObserver(function () { n++; }).observe($('since-said'), { childList: true, characterData: true, subtree: true });
            await refresh(); await refresh(); RESULT.same = n; FILES.c_plan = file('C', [SENT, OK], 30); await refresh(); await refresh(); RESULT.changed = n;
            RESULT.live = $('since-said').getAttribute('aria-live'); RESULT.rowLive = $('since-line').closest('[aria-live]');""")
        assert r["same"] == 0 and r["changed"] == 1 and r["live"] == "polite" and r["rowLive"] is None


    def test_the_same_outcome_recorded_again_is_said_again(self, page):
        r = page(STORY, """await got(); RESULT.cleared = $('since-said').textContent; var said = [];
            new MutationObserver(function () { said.push($('since-said').textContent); }).observe($('since-said'), { childList: true, characterData: true, subtree: true });
            await refresh(); FILES.a_impl = file('NEW', [SENT, OK]); await refresh(); await refresh(); RESULT.said = said;""")
        assert r["cleared"] == "" and r["said"] == ["a: approve"]


class TestNothingIsLost:
    def test_a_phase_named_like_something_every_object_has(self, page):
        r = page(STORY + "FILES.constructor_plan = file('C', [SENT, OK], 30); FILES.__proto___plan = file('P', [SENT, RC], 40);", """RESULT.line = line(); RESULT.more = more();
            $('since-details').click(); await wait(); RESULT.items = items(); await got(); RESULT.mark = mark().cycles; RESULT.after = line();""")
        assert r["line"].endswith("__proto__: request_changes") and r["more"] == "+ 2 more phases" and len(r["items"]) == 3
        assert r["mark"]["constructor_plan"] == ["C", 2] and r["mark"]["a_impl"] == ["A", 2] and r["after"].startswith("Nothing new since ")

    def test_more_than_twenty_phases(self, page):
        r = page("for (var i = 0; i < 26; i++) FILES['p' + i + '_plan'] = file('P' + i, [SENT, OK], i + 1); put({});", """RESULT.more = more();
            $('since-details').click(); await wait(); RESULT.n = items().length; RESULT.left = document.querySelector('.since-left').textContent;
            await got(); RESULT.more2 = more(); RESULT.line = line(); $('since-details').click(); await wait();
            RESULT.names = [].map.call(document.querySelectorAll('.since-phase'), function (h) { return h.textContent; }); await got(); RESULT.end = line();""")
        assert r["more"] == "+ 25 more phases" and r["n"] == 20 and r["left"].startswith("6 more phases not listed yet.")
        assert r["more2"] == "+ 5 more phases" and r["names"] == [f"p{i}" for i in range(5, -1, -1)]
        assert r["end"].startswith("Nothing new since ")

    def test_an_unreadable_record_that_recovers_after_newer_news(self, page):
        r = page(STORY + "FILES.old_plan = file('O', [SENT, OK], 1); BROKEN = ['old_plan'];", """RESULT.line = line(); await got(); RESULT.after = line();
            $('since-details').click(); await wait(); RESULT.names = $('since-list').textContent; $('since-details').click(); BROKEN = []; await refresh(); RESULT.back = line();""")
        assert r["line"].endswith("a: approve · 1 record could not be read")
        assert r["after"].startswith("Nothing new in the other records since ") and r["names"] == "Could not be read: old_plan"
        assert r["back"].endswith("old: approve")

    def test_a_record_that_breaks_between_the_two_requests_is_not_marked(self, page):
        r = page(STORY + "HOOK = function () { BROKEN = ['a_impl']; };", "RESULT.line = line(); await got(); BROKEN = []; await refresh(); RESULT.mark = mark().cycles.a_impl; RESULT.back = line();")
        assert "could not be read" in r["line"] and r["mark"] == ["A", 1] and r["back"].endswith("a: approve")

    def test_a_damaged_line_alone_is_shown_and_then_cleared(self, page):
        r = page("FILES = { a_impl: file('A', [SENT, 'BAD']) }; put({ a_impl: ['A', 1] });", "RESULT.line = line(); await got(); RESULT.after = line();")
        assert r["line"].endswith("a: 1 line could not be read") and r["after"].startswith("Nothing new since ")

    def test_a_cycle_started_over_is_news_from_its_first_decision(self, page):
        r = page("FILES = { a_plan: file('NEW', [SENT, OK]) }; put({ a_plan: ['OLD', 9] });", "RESULT.line = line(); await got(); RESULT.mark = mark().cycles; RESULT.after = line();")
        assert r["line"].endswith("a: approve") and r["mark"] == {"a_plan": ["NEW", 2]} and r["after"].startswith("Nothing new")

    def test_started_over_between_the_two_requests(self, page):
        """Line 3 of the old file would skip the new file's first decision."""
        r = page("FILES = { a_plan: file('OLD', [SENT, RC, SENT, OK]) }; put({ a_plan: ['OLD', 3] });"
                 "HOOK = function () { FILES.a_plan = file('NEW', [SENT, RC, SENT, OK]); };",
                 """RESULT.asked = ASKED.filter(function (p) { return /cycles=/.test(p); }).map(decodeURIComponent); $('since-details').click(); await wait(); RESULT.items = items();
                 await got(); RESULT.mark = mark().cycles;""")
        assert r["asked"][:2] == ["/api/since?cycles=a_plan:3", "/api/since?cycles=a_plan:0"]
        assert r["items"] == ["Changes requested|first line 1", "Plan approved|first line 3"] and r["mark"] == {"a_plan": ["NEW", 4]}

    def test_a_stale_tab_does_not_move_a_further_mark_back(self, page):
        """The other tab went further while this list was frozen; no storage event reaches this one."""
        r = page(STORY, """$('since-details').click(); await wait(); FILES.a_impl.rows.push(SENT, RC); FILES.c_plan = file('C', [SENT, OK], 30);
            put({ a_impl: ['A', 4], b_plan: ['B', 2], c_plan: ['C', 2] }); await got(); RESULT.mark = mark().cycles; RESULT.line = line();""")
        assert r["mark"] == {"a_impl": ["A", 4], "b_plan": ["B", 2], "c_plan": ["C", 2]} and r["line"].startswith("Nothing new since ")
        again = page(STORY + "FILES.a_impl.rows.push(SENT, RC); FILES.c_plan = file('C', [SENT, OK], 30); put(" + json.dumps(r["mark"]) + ");", "RESULT.line = line();")
        assert again["line"].startswith("Nothing new since ")

    def test_another_tabs_press_is_followed(self, page):
        r = page(STORY, "put({ a_impl: ['A', 2], b_plan: ['B', 2] }); window.dispatchEvent(new StorageEvent('storage', { key: KEY })); await wait(); RESULT.line = line();")
        assert r["line"].startswith("Nothing new since ")

    def test_another_projects_mark_is_not_touched(self, page):
        r = page(STORY + "localStorage.setItem('tagteam.cockpit.seen:/other', 'theirs');", "await got(); RESULT.other = localStorage.getItem('tagteam.cockpit.seen:/other'); RESULT.keys = localStorage.length;")
        assert r["other"] == "theirs" and r["keys"] == 2


FIRST = "Reviews from now on are listed here."


class TestFirstVisitsAndFailures:
    def test_a_first_visit_starts_at_the_end_of_every_record(self, page):
        r = page("FILES = { a_plan: file('A', [SENT, OK, SENT]), b_plan: file('B', [SENT, 'BAD']) };", """RESULT.line = line(); RESULT.mark = mark().cycles; RESULT.buttons = %s;
            await refresh(); RESULT.still = line(); FILES.a_plan.rows.push(OK); await refresh(); RESULT.news = line();""" % BUTTONS)
        assert r["line"] == r["still"] == FIRST and r["buttons"] == [False, False]
        assert r["mark"] == {"a_plan": ["A", 3], "b_plan": ["B", 2]} and r["news"].endswith("a: approve")

    def test_no_records_yet_and_then_the_first_decision_ever(self, page):
        r = page("", "RESULT.line = line(); FILES = { a_plan: file('A', [SENT, OK]) }; await refresh(); RESULT.news = line();")
        assert r["line"] == FIRST and r["news"].endswith("a: approve")

    @pytest.mark.parametrize("how", ["'all'", "500"])
    def test_a_first_request_that_fails_stores_nothing(self, page, how):
        r = page(f"FILES = {{ a_plan: file('A', [SENT, OK]) }}; FAIL = {how};", "RESULT.line = line(); RESULT.mark = mark(); FAIL = null; await refresh(); RESULT.after = line(); RESULT.mark2 = mark().cycles;")
        assert r["line"] == "The review records could not be read. The next refresh tries again." and r["mark"] is None
        assert r["after"] == FIRST and r["mark2"] == {"a_plan": ["A", 2]}

    def test_a_first_visit_with_an_unreadable_record(self, page):
        r = page("FILES = { a_plan: file('A', [SENT, OK]), b_plan: file('B', [SENT, OK]) }; BROKEN = ['b_plan'];", "RESULT.line = line(); BROKEN = []; await refresh(); RESULT.after = line();")
        assert r["line"] == FIRST + " · 1 record could not be read" and r["after"].endswith("b: approve")

    @pytest.mark.parametrize("raw", ["{", "null", "[]", '{"at": "x", "cycles": {}}', '{"at": "2026-12-24T19:00:00Z", "cycles": []}',
                                     '{"at": "2026-12-24T19:00:00Z", "cycles": {"a_plan": ["A", "2"]}}', '{"at": "2026-12-24T19:00:00Z", "cycles": {"a_plan": 2}}'])
    def test_a_damaged_mark_says_so(self, page, raw):
        r = page("FILES = { a_plan: file('A', [SENT, OK]) }; localStorage.setItem(KEY, " + json.dumps(raw) + ");", "RESULT.line = line(); RESULT.mark = mark().cycles;")
        assert r["line"] == "Your place in the records was lost. " + FIRST and r["mark"] == {"a_plan": ["A", 2]}

    def test_a_browser_that_keeps_nothing(self, page):
        for broken in ("Storage.prototype.getItem = Storage.prototype.setItem = function () { throw new Error('denied'); };",
                       "Storage.prototype.setItem = function () { throw new Error('full'); };"):
            r = page("FILES = { a_plan: file('A', [SENT, OK]) };" + broken, "await refresh(); RESULT.line = line(); RESULT.buttons = %s;" % BUTTONS)
            assert r["line"] == "This browser does not keep what you have seen, so new reviews cannot be listed here." and r["buttons"] == [False, False]

    def test_a_press_that_cannot_be_saved_keeps_the_news(self, page):
        r = page(STORY, "Storage.prototype.setItem = function () { throw new Error('full'); }; await got(); RESULT.line = line(); RESULT.buttons = %s;" % BUTTONS)
        assert r["line"].endswith("a: approve · this browser could not save that") and r["buttons"] == [True, True]

    @pytest.mark.parametrize("how", ["'all'", "500", "'news'"])
    def test_a_failed_refresh_keeps_what_was_known(self, page, how):
        r = page(STORY, f"FAIL = {how}; await refresh(); RESULT.line = line(); FAIL = null; await refresh(); RESULT.after = line();")
        assert r["line"].endswith("a: approve · could not refresh") and r["after"].endswith("a: approve")
        quiet = page(STORY.replace("['A', 1]", "['A', 2]"), f"FILES.a_impl.rows.push(SENT, RC); FAIL = {how}; await refresh(); RESULT.line = line();")
        assert quiet["line"].startswith("Nothing new since ") and quiet["line"].endswith(" · could not refresh")

    def test_one_request_at_a_time(self, page):
        r = page(STORY, """var go; HOLD = new Promise(function (r) { go = r; }); var n = ASKED.length; await refresh(); await refresh(); await refresh();
            RESULT.held = ASKED.slice(n).filter(function (p) { return p === '/api/since'; }).length; go(); await wait(); RESULT.after = ASKED.slice(n).filter(function (p) { return p === '/api/since'; }).length;""")
        assert r["held"] == 1 and r["after"] == 2


def test_the_model_answers_like_the_server(page, tmp_path):
    r = page(STORY, "RESULT.index = indexOf(); RESULT.news = newsOf('a_impl:1');")
    write(tmp_path, "a_impl", SUBMIT, say("APPROVE", 1))
    real_index, real_news = capi.since_payload(tmp_path), capi.since_payload(tmp_path, "a_impl:1")

    def shape(v):
        return {k: shape(x) for k, x in v.items()} if isinstance(v, dict) else [shape(x) for x in v[:1]] if isinstance(v, list) else None
    assert shape(r["index"]) == shape(real_index) and shape(r["news"]) == shape(real_news)


def test_the_page_and_the_server_agree_on_the_limit_and_nothing_is_html():
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    block = js[js.index("---------- Phase 94"):js.index("---------- end Phase 94")]
    assert f"SINCE_PHASES = {capi.SINCE_MAX_PHASES};" in block
    names = re.findall(r"^  function (\w+)", js, re.M)
    assert len(names) == len(set(names)), "two functions of one name: the later one replaces the earlier everywhere"
    assert "innerHTML" not in block and "insertAdjacentHTML" not in block


def test_the_idle_line_and_its_link_are_two_sentences(page):
    """Phase 96: the space was inside the button, where layout drops it ("progress.2 phases")."""
    r = page("NETWORK['/api/start'].ready_count = 2; NETWORK['/api/start'].intent = null;",
             "RESULT.line = $('needs-empty-body').innerText; RESULT.link = $('needs-empty-body').querySelector('button').textContent;")
    assert r["line"] == "Nothing in progress. 2 phases ready on the Roadmap tab →"
    assert r["link"] == "2 phases ready on the Roadmap tab →"
