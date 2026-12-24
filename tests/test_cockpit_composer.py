"""Phase 91: the lead composer. Enter sends, Shift+Enter is the browser's; one request per
intentional send; a draft is never lost. The whole shipped page runs in Chromium with only the
network stubbed. Scripted key events insert no text, so "the browser's own new line" is asserted
as "not prevented"."""

from __future__ import annotations

import html as _html
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.test_cockpit_sessions import WEB, network  # noqa: F401  (real answers for the other endpoints)

_STUBS = r"""
var ERRORS = [], POSTS = [], HOLD = {}, SCRIPT = {}, TURNS = { A: [], B: [] };
var LIST = ['A', 'B'], SLOT = { held: false }, LEADCFG = { ok: true, agent: 'Claude', errors: [] };
window.addEventListener('error', function (e) { ERRORS.push(String(e.message)); });
window.addEventListener('unhandledrejection', function (e) { ERRORS.push(String(e.reason)); });
var CHANGE = [];
window.EventSource = function () { this.addEventListener = function (n, f) { if (n === 'change') CHANGE.push(f); }; this.close = function () {}; };
window.EventSource.CLOSED = 2;
function copy(v) { return JSON.parse(JSON.stringify(v)); }
function answer(body, status) { status = status || 200; body = copy(body);
  return { ok: status < 400, status: status, json: function () { return Promise.resolve(body); } }; }
function conv(id) { return { id: id, title: id, turns: TURNS[id] || [], continuity: null, slot: SLOT }; }
// hold(key) makes the next request of that key wait; the returned function lets it through
function hold(key) { var go; HOLD[key] = new Promise(function (r) { go = r; }); return go; }
function gate(key, reply) { var h = HOLD[key]; delete HOLD[key]; return h ? h.then(function () { return reply; }) : Promise.resolve(reply); }
window.fetch = function (path, opt) {
  path = path.split('?')[0];
  if (opt && opt.method === 'POST') {
    POSTS.push({ path: path, body: JSON.parse(opt.body) });
    var kind = path.split('/').pop(), s = SCRIPT[kind]; delete SCRIPT[kind];
    if (s && s.reject) return gate(kind, null).then(function () { throw new TypeError('Failed to fetch'); });
    if (s && s.cut) return gate(kind, { ok: true, status: 200, json: function () { return Promise.reject(new TypeError('body interrupted')); } });
    if (s) return gate(kind, answer(s.body, s.status));
    if (kind === 'new') { LIST = ['N'].concat(LIST); TURNS.N = []; return gate(kind, answer({ ok: true, conversation: { id: 'N' } })); }
    return gate(kind, answer({ ok: true })).then(function (r) {
      var id = path.split('/')[3];
      if (kind === 'send') TURNS[id] = TURNS[id].concat([{ n: TURNS[id].length + 1, ts: '2026-12-24T20:00:00+00:00', status: 'running', user_text: JSON.parse(opt.body).text }]);
      return r; });
  }
  if (path === '/api/lead') return gate('list', answer({ conversations: LIST.map(function (i) { return { id: i, title: i, turns: 0 }; }), slot: SLOT, lead: LEADCFG }));
  var m = /^\/api\/lead\/(\w+)$/.exec(path);
  if (m) return gate('conv' + m[1], answer(conv(m[1])));
  var body = NETWORK[path];
  return Promise.resolve(answer(body || { error: 'not stubbed' }, body ? 200 : 404));
};
function $(id) { return document.getElementById(id); }
function wait(ms) { return new Promise(function (r) { setTimeout(r, ms || 60); }); }
function box() { return $('lead-text'); }
function key(more, node) { var e = new KeyboardEvent('keydown', Object.assign({ key: 'Enter', bubbles: true, cancelable: true }, more || {}));
  if (more && more.keyCode) Object.defineProperty(e, 'keyCode', { value: more.keyCode });
  (node || box()).dispatchEvent(e); return e.defaultPrevented; }
function type(t) { box().focus(); box().value = t; }
function sends() { return POSTS.filter(function (p) { return /\/send$/.test(p.path); }).map(function (p) { return [p.path.split('/')[3], p.body.text]; }); }
function news() { return POSTS.filter(function (p) { return p.path === '/api/lead/new'; }).length; }
function pick(id) { $('lead-select').value = id; $('lead-select').dispatchEvent(new Event('change')); }
function refresh() { CHANGE.forEach(function (f) { f({}); }); }      // the page's own SSE refresh
function off() { return $('btn-lead-send').disabled; }
function shown() { return [].map.call(document.querySelectorAll('#lead-timeline .bl-prompt'), function (e) { return e.textContent; }); }
"""


@pytest.fixture
def page(network):  # noqa: F811
    from tests.test_cockpit_activity import _find_chromium
    chrome = _find_chromium()

    def run(scenario, setup=""):
        if not chrome:
            pytest.skip("no Chromium/Chrome found (set TAGTEAM_TEST_CHROME)")
        css, script = '<link rel="stylesheet" href="/cockpit.css">', '<script src="/cockpit.js"></script>'
        doc = (WEB / "cockpit.html").read_text(encoding="utf-8")
        assert css in doc and script in doc
        doc = doc.replace(css, "<style>" + (WEB / "cockpit.css").read_text(encoding="utf-8") + "</style>")
        doc = doc.replace(script, "<pre id='RESULT' class='hidden'></pre><script>var NETWORK = "
                          + json.dumps(network).replace("<", "\\u003c") + ";" + _STUBS + setup + "</script><script>"
                          + (WEB / "cockpit.js").read_text(encoding="utf-8")
                          + "</script><script>(async function () { var RESULT = {}; try { await wait();\n" + scenario
                          + "\nRESULT.errors = ERRORS; } catch (e) { RESULT = { scriptError: String(e && e.stack || e), errors: ERRORS }; }"
                          "\n$('RESULT').textContent = JSON.stringify(RESULT); })();</script>")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "page.html"
            f.write_text(doc, encoding="utf-8")
            r = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--window-size=1200,1000",
                                "--virtual-time-budget=4000", f"--user-data-dir={d}/profile", "--dump-dom", f.as_uri()],
                               capture_output=True, text=True, timeout=90)
        assert r.returncode == 0, r.stderr[-2000:]
        m = re.search(r"<pre id=\"RESULT\"[^>]*>(.*?)</pre>", r.stdout, re.S)
        assert m and m.group(1).strip(), "the page produced no RESULT " + r.stderr[-1500:]
        out = json.loads(_html.unescape(m.group(1)))
        assert not out.get("scriptError"), out
        assert out["errors"] == []
        return out
    return run


class TestKeys:
    @pytest.mark.parametrize("press", ["key()", "key({ metaKey: true })", "key({ ctrlKey: true })",
                                       "key({ metaKey: true, shiftKey: true })", "$('btn-lead-send').click()"])
    def test_each_way_of_sending_makes_one_request(self, page, press):
        r = page(f"type('hello\\nthere '); RESULT.prevented = {press}; await wait();"
                 "RESULT.sends = sends(); RESULT.value = box().value; RESULT.shown = shown(); RESULT.focus = document.activeElement.id;")
        assert r["sends"] == [["A", "hello\nthere"]] and r["value"] == ""
        assert r["shown"] == ["you ▸ hello\nthere"] and r["focus"] == "lead-text"
        assert r.get("prevented", True) is True

    @pytest.mark.parametrize("more", ["{ shiftKey: true }", "{ altKey: true }", "{ isComposing: true }", "{ keyCode: 229 }"])
    def test_left_to_the_browser(self, page, more):
        r = page(f"type('hi'); RESULT.prevented = key({more}); await wait(); RESULT.sends = sends(); RESULT.value = box().value;")
        assert r["prevented"] is False and r["sends"] == [] and r["value"] == "hi"

    def test_a_held_enter_sends_nothing_and_adds_no_line(self, page):
        r = page("type('hi'); RESULT.prevented = key({ repeat: true }); await wait(); RESULT.sends = sends();")
        assert r["prevented"] is True and r["sends"] == []

    def test_other_fields_are_untouched(self, page):
        r = page("var n = $('note-text'); n.value = 'a note'; RESULT.prevented = key({}, n); await wait(); RESULT.posts = POSTS;")
        assert r["prevented"] is False and r["posts"] == []

    def test_the_hint_names_both_keys(self, page):
        r = page("RESULT.p = box().placeholder; RESULT.h = $(box().getAttribute('aria-describedby')).textContent;")
        for text in (r["p"], r["h"]):
            assert "Enter" in text and "Shift+Enter" in text


class TestBlocked:
    @pytest.mark.parametrize("setup, draft", [
        ("", ""), ("", "  \\n "),
        ("SLOT = { held: true, kind: 'cycle', role: 'reviewer', round: 1 };", "hi"),
        ("SLOT = { held: true, kind: 'gate' };", "hi"),
        ("SLOT = { held: true, kind: 'conversation' };", "hi"),
        ("LEADCFG = { ok: false, errors: ['no'] };", "hi"),
        ("var LET = hold('list');", "hi"),
    ])
    def test_nothing_is_sent_now_or_later(self, page, setup, draft):
        r = page(f"""type('{draft}'); RESULT.prevented = [key(), key({{ metaKey: true }})]; await wait();
RESULT.off = off(); RESULT.kept = box().value === '{draft}';
SLOT = {{ held: false }}; LEADCFG = {{ ok: true, agent: 'Claude', errors: [] }}; if (window.LET) LET(); refresh(); await wait(200);
RESULT.after = off(); RESULT.posts = POSTS; RESULT.still = box().value === '{draft}';""", setup)
        assert r["prevented"] == [True, True] and r["posts"] == [] and r["kept"] and r["still"]
        assert r["off"] is bool(setup) and r["after"] is False


class TestOneRequest:
    def test_two_presses_while_the_first_conversation_is_created(self, page):
        r = page("""var go = hold('new'); type('first'); key(); key(); $('btn-lead-send').click(); await wait();
RESULT.off = off(); go(); await wait(); RESULT.news = news(); RESULT.sends = sends(); RESULT.shown = shown();""", "LIST = [];")
        assert r["off"] and r["news"] == 1 and r["sends"] == [["N", "first"]] and r["shown"] == ["you ▸ first"]

    def test_a_list_from_before_the_new_conversation_does_not_lose_it(self, page):
        r = page("""var list = hold('list'), send = hold('send'); refresh(); await wait(); type('first'); key(); await wait();
list(); await wait(); send(); await wait(); RESULT.sends = sends(); RESULT.shown = shown();""", "LIST = [];")
        assert r["sends"] == [["N", "first"]] and r["shown"] == ["you ▸ first"]

    def test_a_refresh_does_not_reopen_send_while_the_request_is_in_flight(self, page):
        r = page("""var go = hold('send'); type('hi'); key(); await wait(); refresh(); await wait(200);
RESULT.off = off(); key(); go(); await wait(); RESULT.sends = sends(); RESULT.after = off();""")
        assert r["off"] and r["sends"] == [["A", "hi"]] and r["after"]       # now its turn is running


class TestDrafts:
    @pytest.mark.parametrize("setup, script, says", [
        ("", "SCRIPT.send = { status: 409, body: { ok: false, busy: true, message: 'lead is busy' } };", "lead is busy"),
        ("", "SCRIPT.send = { status: 500, body: {} };", "Send failed (500)"),
        ("", "SCRIPT.send = { reject: true };", "could not be confirmed"),
        ("LIST = [];", "SCRIPT.new = { status: 500, body: { ok: false, message: 'no chat' } };", "no chat"),
        ("LIST = [];", "SCRIPT.new = { reject: true };", "Could not start a chat"),
        # a 200 whose body never arrives, or names no conversation, is not a success (impl review r1)
        ("", "SCRIPT.send = { cut: true };", "could not be confirmed"),
        ("LIST = [];", "SCRIPT.new = { cut: true };", "Could not start a chat"),
        ("LIST = [];", "SCRIPT.new = { body: { ok: true } };", "Could not start a chat"),
        ("LIST = [];", "SCRIPT.new = { body: { ok: true, conversation: {} } };", "Could not start a chat"),
    ])
    def test_a_failure_keeps_the_draft_and_allows_another_try(self, page, setup, script, says):
        r = page(script + """ type(' hi '); key(); await wait(); RESULT.value = box().value; RESULT.off = off();
RESULT.status = $('lead-status').textContent; RESULT.toast = $('toasts').textContent; RESULT.before = POSTS.length;
RESULT.stop = !$('btn-lead-cancel').classList.contains('hidden');
key(); await wait(); RESULT.last = sends().pop(); RESULT.ids = sends().map(function (x) { return x[0]; }); RESULT.cleared = box().value;""", setup)
        assert r["value"] == " hi " and r["off"] is False and r["before"] == 1 and r["stop"] is False
        assert says in r["status"] and says in r["toast"]
        assert r["last"][1] == "hi" and r["cleared"] == "" and set(r["ids"]) <= {"A", "N"}

    def test_text_edited_during_the_send_survives(self, page):
        r = page("""var go = hold('send'); type('hi'); key(); await wait(); box().value = 'hi '; go(); await wait();
RESULT.value = box().value; RESULT.sends = sends();""")
        assert r["value"] == "hi " and r["sends"] == [["A", "hi"]]      # compared raw, not trimmed

    def test_acceptance_clears_even_when_the_reload_fails(self, page):
        r = page("""var go = hold('send'); type('hi'); key(); await wait(); var real = window.fetch;
window.fetch = function (p, o) { return /\\/api\\/lead\\/A$/.test(p) ? Promise.reject(new TypeError('gone')) : real(p, o); };
go(); await wait(); RESULT.value = box().value; window.fetch = real; refresh(); await wait(200); RESULT.shown = shown();
TURNS.A[0].status = 'ok'; refresh(); await wait(200); RESULT.off = off();""")
        assert r["value"] == "" and r["shown"] == ["you ▸ hi"] and r["off"] is False


class TestSwitchingAndFocus:
    @pytest.mark.parametrize("held", ["send", "convA"])
    def test_the_chosen_conversation_stays(self, page, held):
        """`send`: switched while the request is in flight. `convA`: while A's reload is."""
        r = page(f"""var go = hold('send'), late; type('for A'); key(); await wait();
if ('{held}' === 'convA') {{ late = hold('convA'); go(); await wait(); pick('B'); await wait(); late(); }}
else {{ pick('B'); await wait(); go(); }}
await wait(); RESULT.sends = sends(); RESULT.sel = $('lead-select').value; RESULT.shown = shown();""",
                 "TURNS.B = [{ n: 1, ts: '2026-12-24T19:00:00+00:00', status: 'ok', user_text: 'in B', reply: 'r' }];")
        assert r["sends"] == [["A", "for A"]] and r["sel"] == "B" and r["shown"] == ["you ▸ in B"]

    def test_completion_does_not_take_focus(self, page):
        r = page("""var go = hold('send'); type('hi'); $('btn-lead-send').focus(); $('btn-lead-send').click(); RESULT.first = document.activeElement.id;
await wait(); $('note-text').focus(); go(); await wait(); RESULT.then = document.activeElement.id; RESULT.sends = sends();""")
        assert r["first"] == "lead-text" and r["then"] == "note-text" and len(r["sends"]) == 1


class TestTheNewButton:
    """Phase 93: New says what went wrong. The chat on screen stays, and nothing is retried by itself."""
    TOASTS = "[].map.call($('toasts').children, function (n) { return n.textContent; })"

    @pytest.mark.parametrize("script, says, unsure", [
        ("{ status: 503, body: { ok: false, message: 'No lead here' } }", "No lead here", False),
        ("{ status: 500, body: {} }", "Could not start a chat", False),
        ("{ reject: true }", "Could not start a chat: no answer from the server.", True),
        ("{ cut: true }", "Could not start a chat: the server's answer was incomplete.", True),
        ("{ body: { ok: true, conversation: {} } }", "Could not start a chat: the server's answer was incomplete.", True)])
    def test_each_failure_is_told(self, page, script, says, unsure):
        """An unsure answer: the server did make the chat, and the list shows it."""
        r = page(f"""pick('B'); await wait(); SCRIPT.new = {script}; if ({str(unsure).lower()}) LIST = ['N'].concat(LIST); $('btn-lead-new').click(); await wait();
                     RESULT.toasts = {self.TOASTS}; RESULT.current = $('lead-select').value; RESULT.list = [].map.call($('lead-select').options, function (o) {{ return o.value; }});
                     RESULT.news = news(); RESULT.off = $('btn-lead-new').disabled; $('btn-lead-new').click(); await wait(); RESULT.again = [news(), $('lead-select').value];""")
        assert len(r["toasts"]) == 1 and r["toasts"][0].startswith(says) and ("check the chat list" in r["toasts"][0]) is unsure
        assert r["current"] == "B" and r["list"] == (["N", "A", "B"] if unsure else ["A", "B"])
        assert r["news"] == 1 and r["off"] is False and r["again"] == [2, "N"]

    def test_a_double_click_is_one_chat(self, page):
        r = page("""var go = hold('new'), b = $('btn-lead-new'); b.focus(); b.click(); b.click(); b.blur(); await wait();      // (a drawn page drops a disabled button's focus)
                     RESULT.during = [news(), b.disabled]; go(); await wait();
                    RESULT.after = [news(), b.disabled, $('lead-select').value, document.activeElement.id];""")
        assert r["during"] == [1, True] and r["after"] == [1, False, "N", "btn-lead-new"]

    CLICK = "function press(n) { var b = $('btn-lead-new'); if (!b.disabled) b.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: n })); }"

    @pytest.mark.parametrize("first, chats", [("", 1), ("SCRIPT.new = { reject: true };", 1)])
    def test_a_double_click_with_a_fast_answer_is_one_request(self, page, first, chats):
        """The answer is back before the second click, so the disabled button cannot stop it."""
        r = page(f"""{self.CLICK} {first} press(1); await wait(100); RESULT.ready = !$('btn-lead-new').disabled; press(2); await wait(); press(3); await wait(); RESULT.news = news();
                     press(1); await wait(); RESULT.later = news();""")
        assert r["ready"] is True and r["news"] == chats and r["later"] == chats + 1      # a new click is a new request

    def test_the_keyboard_is_not_a_double_click(self, page):
        """Enter and Space give a click with detail 0."""
        r = page(f"{self.CLICK} press(0); await wait(); press(0); await wait(); RESULT.news = news();")
        assert r["news"] == 2
