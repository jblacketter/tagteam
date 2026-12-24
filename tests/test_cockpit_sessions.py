"""Phase 82: the cockpit's Sessions panel. The payload and its route over logs in a temporary
home, and the Usage tab (the whole shipped page, with only the network stubbed) in real Chromium."""

from __future__ import annotations

import html as _html
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from tagteam import agentlogs
from tagteam import cockpit_api as capi
from tests import test_agentlogs as logs
from tests.test_server_cockpit import Served

WEB = Path(__file__).resolve().parents[1] / "tagteam" / "data" / "web"

needs_walk = pytest.mark.skipif(not agentlogs.anchored(),
                                reason="descriptor-anchored walk not available on this platform")


def configure(root, lead="claude", reviewer="codex"):
    (root / "tagteam.yaml").write_text(
        f"agents:\n  lead:\n    name: {lead}\n  reviewer:\n    name: {reviewer}\n")


@pytest.fixture
def env(tmp_path, monkeypatch):
    root, home = tmp_path / "work" / "proj", tmp_path / "home"
    root.mkdir(parents=True)
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    configure(root)
    return root, home


def claude_log(root, home, name, age_s, entrypoint="cli"):
    path = logs.write(logs.claude_dir(home, root) / f"{name}.jsonl",
                      [logs.a_line("r1", 10, 5, cwd=root, entrypoint=entrypoint)])
    when = time.time() - age_s
    os.utime(path, (when, when))


def by_provider(payload):
    return {a["provider"]: a for a in payload["agents"]}


def tree(*roots):
    return sorted(str(p) for r in roots for p in r.rglob("*"))


# ---------------------------------------------------------------------------
# 1. The payload
# ---------------------------------------------------------------------------

@needs_walk
class TestPayload:
    def test_a_newer_headless_session_comes_first_and_both_are_tagged(self, env):
        root, home = env
        logs.install_claude_fixture(home, root)
        os.utime(logs.claude_dir(home, root) / "5fb46ea4-0000-4000-8000-000000000001.jsonl",
                 (time.time() - 600,) * 2)
        claude_log(root, home, "newer", 10, "sdk-cli")
        logs.install_codex_fixture(home, root, "codex-model-switch.jsonl")
        p = capi.sessions_payload(root)
        got = by_provider(p)
        assert [(s["session_id"][:8], s["headless"]) for s in got["claude"]["sessions"]] == [
            ("newer", True), ("5fb46ea4", False)]
        assert [s["headless"] for s in got["codex"]["sessions"]] == [None]      # its log does not say
        assert p["read_at"] and set(got["claude"]) == {"provider", "role", "sessions", "notes", "looked_in"}
        # apart from the tag, exactly what the reader returned
        want = agentlogs.summary(root, home, limit=5, include_headless=True)
        for name, agent in got.items():
            for s in agent["sessions"]:
                s.pop("headless")
            assert agent["sessions"] == want[name]["sessions"]

    def test_an_unknown_entrypoint_is_not_called_interactive(self, env):
        root, home = env
        claude_log(root, home, "a", 1, None)
        assert by_provider(capi.sessions_payload(root))["claude"]["sessions"][0]["headless"] is None

    def test_five_sessions_each(self, env):
        root, home = env
        for i in range(7):
            claude_log(root, home, f"s{i}", i * 10)
            logs.write(logs.codex_day(home) / f"rollout-{i}.jsonl",
                       [logs.meta(root), logs.count((100, 40, 5), 100)])
        got = by_provider(capi.sessions_payload(root))
        assert [s["session_id"] for s in got["claude"]["sessions"]] == ["s0", "s1", "s2", "s3", "s4"]
        assert len(got["codex"]["sessions"]) == 5

    @pytest.mark.parametrize("lead, reviewer, want", [
        ("claude", "codex", [("claude", "lead"), ("codex", "reviewer")]),
        ("Codex", "Claude", [("codex", "lead"), ("claude", "reviewer")]),
        ("claude", "claude", [("claude", None), ("codex", None)]),
        ("gemini", "codex", [("codex", "reviewer"), ("claude", None)]),
    ])
    def test_roles_and_card_order(self, env, lead, reviewer, want):
        configure(env[0], lead, reviewer)
        assert [(a["provider"], a["role"]) for a in capi.sessions_payload(env[0])["agents"]] == want

    @pytest.mark.parametrize("text", [None, "agents: [", "agents: nonsense\n", "agents:\n  lead: 3\n", ""])
    def test_a_missing_or_broken_config_means_no_role(self, env, text):
        root, _home = env
        (root / "tagteam.yaml").unlink()
        if text is not None:
            (root / "tagteam.yaml").write_text(text)
        assert [(a["provider"], a["role"]) for a in capi.sessions_payload(root)["agents"]] == [
            ("claude", None), ("codex", None)]


# ---------------------------------------------------------------------------
# 2. The route
# ---------------------------------------------------------------------------

@needs_walk
class TestRoute:
    def test_it_serves_the_payload_writes_nothing_and_opens_no_database(self, env, monkeypatch):
        from tagteam import db
        root, home = env
        claude, codex = logs.marker_logs(root)
        logs.write(logs.claude_dir(home, root) / "s.jsonl", claude)
        logs.write(logs.claude_dir(home, root) / "s" / "subagents" / "agent-1.jsonl", claude)
        logs.write(logs.codex_day(home) / "rollout-a.jsonl", codex)
        monkeypatch.setenv("TAGTEAM_READ_ONLY", "1")
        with Served(root, mode="cockpit") as s:
            def boom(*a, **k):
                raise AssertionError("the database was opened")
            monkeypatch.setattr(db, "connect", boom)
            monkeypatch.setattr(db, "connect_for_read", boom)
            before = tree(root, home)
            r = s.client.get("/api/sessions?limit=99&home=/etc")
            assert tree(root, home) == before
            assert r["status"] == 200
            body = r["json"]
            assert logs.MARK not in json.dumps(body)
            want = capi.sessions_payload(root)
            assert body["agents"] == want["agents"]
            assert [len(a["sessions"]) for a in body["agents"]] == [1, 1]        # both logs were read

    def test_404_in_legacy_mode(self, env):
        with Served(env[0], mode="legacy") as s:
            assert s.client.get("/api/sessions")["status"] == 404


# ---------------------------------------------------------------------------
# 3. The panel: the whole shipped page, only the network stubbed
# ---------------------------------------------------------------------------

def session(provider="claude", sid="062c7739-aaaa", **kw):
    codex = provider == "codex"
    s = {"provider": provider, "session_id": sid, "started_at": "2026-12-04T10:00:00Z",
         "last_activity_at": "2026-12-04T10:05:00+00:00", "entrypoint": None if codex else "cli",
         "headless": None if codex else False, "in_project": True,
         "models": {"model-a": {"requests": 4, "input": 1, "output": 1, "cache_read": 1, "cache_write": 1}},
         "totals": {"requests": 4, "input": 20000, "output": 900, "cache_read": 237200, "cache_write": 50},
         "context": ({"tokens": 48812, "window": 258400, "percent": 18.9, "as_of": None} if codex else
                     {"tokens": 107512, "window": None, "percent": None, "as_of": None}),
         "compactions": None if codex else 0,
         "limits": [{"name": "secondary", "used_percent": 8.0, "window_minutes": 10080,
                     "resets_at": "2999-12-26T08:00:00+00:00"}] if codex else None,
         "skills": None if codex else {"available": ["alpha", "beta", "gamma"], "used": {"alpha": 2},
                                       "never_used": ["beta", "gamma"]},
         "subagents": None if codex else {"used": {}, "totals": None, "files": 0, "partial": False},
         "unparsed_lines": 0, "partial": None, "notes": []}
    s.update(kw)
    return s


def payload(claude=None, codex=None):
    def agent(provider, role, sessions, looked):
        return {"provider": provider, "role": role, "notes": [], "looked_in": looked,
                "sessions": [session(provider)] if sessions is None else sessions}
    return {"read_at": "2026-12-04T16:47:00+00:00",
            "agents": [agent("claude", "lead", claude, "~/.claude/projects/-proj"),
                       agent("codex", "reviewer", codex, "~/.codex/sessions (last 14 days)")]}


PARTIAL = {"bytes_read": 64 * 1048576, "bytes_total": 80 * 1048576}

_STUBS = r"""
var REPLIES = {}, ASKED = [], ERRORS = [], SSE = null, HOLD = null;
window.addEventListener('error', function (e) { ERRORS.push(String(e.message)); });
window.addEventListener('unhandledrejection', function (e) { ERRORS.push(String(e.reason)); });
var consoleError = console.error; console.error = function () { ERRORS.push([].map.call(arguments, String).join(' ')); };
window.EventSource = function () { var h = {}; this.addEventListener = function (n, f) { h[n] = f; }; this.close = function () {}; this.fire = function (n) { h[n]({}); }; if (!SSE) SSE = this; };
window.EventSource.CLOSED = 2;
var SESSIONS = { ok: true, body: SESSIONS_PAYLOAD };      // or { reject: message } / { ok: false, … }
window.fetch = function (path) {
  ASKED.push(path);
  if (path === '/api/sessions') {
    var reply = SESSIONS;
    return (HOLD ? HOLD : Promise.resolve()).then(function () {
      if (reply.reject) throw new Error(reply.reject);
      return { ok: reply.ok, status: reply.status || 200, json: function () { return Promise.resolve(JSON.parse(JSON.stringify(reply.body))); } };
    });
  }
  var body = NETWORK[path.split('?')[0]];
  return Promise.resolve({ ok: !!body, status: body ? 200 : 404, json: function () { return Promise.resolve(body || { error: 'not stubbed' }); } });
};
function $(id) { return document.getElementById(id); }
function wait(ms) { return new Promise(function (r) { setTimeout(r, ms || 60); }); }
function card(p) { return document.querySelector('.sess-card[data-provider="' + p + '"]'); }
function row(root, name) { var r = root.querySelector('.sess-row[data-row="' + name + '"]'); return r ? r.querySelector('.sess-v').textContent : null; }
function asks() { return ASKED.filter(function (p) { return p === '/api/sessions'; }).length; }
function fold(key) { return document.querySelector('details[data-key="' + key + '"]'); }
"""


@pytest.fixture(scope="module")
def network(tmp_path_factory):
    """Real answers of a small project for every other endpoint the page asks on a pass."""
    from tagteam import jobs, launch, lead_chat
    root = tmp_path_factory.mktemp("page") / "proj"
    root.mkdir()
    configure(root)
    return {"/api/now": capi.now_payload(root), "/api/usage": capi.usage_payload(root),
            "/api/activity": capi.activity_payload(root), "/api/jobs": jobs.jobs_payload(root),
            "/api/start": launch.start_payload(root, {}), "/api/roadmap": capi.roadmap_payload(root),
            "/api/lead": {"conversations": lead_chat.list_conversations(root), "slot": None, "lead": None},
            "/api/interjections": capi.interjections_payload(root, None, None),
            "/api/rules": capi.rules_payload(root)}


@pytest.fixture
def page(network):
    from tests.test_cockpit_activity import _find_chromium
    chrome = _find_chromium()

    def run(data, scenario, frame_width=None):
        if not chrome:
            pytest.skip("no Chromium/Chrome found (set TAGTEAM_TEST_CHROME): the panel needs a real layout engine")

        def js(value):
            return json.dumps(value).replace("<", "\\u003c")
        doc = (WEB / "cockpit.html").read_text(encoding="utf-8")
        assert '<link rel="stylesheet" href="/cockpit.css">' in doc and '<script src="/cockpit.js"></script>' in doc
        doc = doc.replace('<link rel="stylesheet" href="/cockpit.css">',
                          "<style>" + (WEB / "cockpit.css").read_text(encoding="utf-8") + "</style>")
        doc = doc.replace('<script src="/cockpit.js"></script>',
                          "<pre id='RESULT' class='hidden'></pre><script>var SESSIONS_PAYLOAD = " + js(data) + ", NETWORK = " + js(network) + ";"
                          + _STUBS + "</script><script>" + (WEB / "cockpit.js").read_text(encoding="utf-8")
                          + "</script><script>(async function () { var RESULT = {}; try { await wait();\n" + scenario
                          + "\nRESULT.errors = ERRORS; } catch (e) { RESULT = { scriptError: String(e && e.stack || e), errors: ERRORS }; }"
                          "\n$('RESULT').textContent = JSON.stringify(RESULT);"
                          " if (window.parent !== window) window.parent.postMessage(JSON.stringify(RESULT), '*'); })();</script>")
        if frame_width:       # a browser window has a minimum width, an iframe does not
            doc = ("<!DOCTYPE html><html><body><pre id='RESULT'></pre><script>window.addEventListener('message', function (e) {"
                   " document.getElementById('RESULT').textContent = e.data; });</script>"
                   f"<iframe style='width:{frame_width}px;height:900px;border:0' srcdoc=\"{_html.escape(doc, quote=True)}\"></iframe>"
                   "</body></html>")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "page.html"
            f.write_text(doc, encoding="utf-8")
            r = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                                "--window-size=1200,1000", "--virtual-time-budget=2500",
                                f"--user-data-dir={d}/profile", "--dump-dom", f.as_uri()],
                               capture_output=True, text=True, timeout=90)
        assert r.returncode == 0, r.stderr[-2000:]
        m = re.search(r"<pre id=\"RESULT\"[^>]*>(.*?)</pre>", r.stdout, re.S)
        assert m and m.group(1).strip(), "the page produced no RESULT (a script error?) " + r.stderr[-1500:]
        out = json.loads(_html.unescape(m.group(1)))
        assert not out.get("scriptError"), out
        return out
    return run


OPEN = "$('tab-usage').click(); await wait();\n"


class TestCards:
    def test_both_agents(self, page):
        r = page(payload(), OPEN + """
var c = card('claude'), x = card('codex'), bar = x.querySelector('.sess-bar');
RESULT.titles = [c, x].map(function (e) { return e.querySelector('h4').textContent; });
RESULT.ctx = [row(c, 'context'), row(x, 'context')];
RESULT.bars = [c.querySelectorAll('.sess-bar').length, x.querySelectorAll('.sess-bar').length];
RESULT.filled = 100 * bar.firstChild.getBoundingClientRect().width / bar.clientWidth;
RESULT.now = bar.getAttribute('aria-valuenow');
RESULT.tokens = [row(c, 'tokens'), row(x, 'tokens')]; RESULT.models = row(c, 'models'); RESULT.limits = row(x, 'limits');
RESULT.skills = row(c, 'skills'); RESULT.sub = row(c, 'subagents'); RESULT.codexSkills = row(x, 'skills'); RESULT.compactions = row(c, 'compactions');
RESULT.side = Math.abs(c.getBoundingClientRect().top - x.getBoundingClientRect().top) < 1;
RESULT.size = [parseFloat(getComputedStyle(c.querySelector('.main .sess-v')).fontSize), parseFloat(getComputedStyle(c.querySelector('[data-row=tokens] .sess-v')).fontSize)];
RESULT.text = $('sessions').textContent; RESULT.headings = [].map.call(document.querySelectorAll('.usage-h'), function (h) { return h.textContent; });
RESULT.above = $('sessions').getBoundingClientRect().bottom <= $('rate-line').getBoundingClientRect().top;
""")
        assert r["errors"] == []
        assert r["titles"] == ["claude · lead", "codex · reviewer"]
        assert r["ctx"] == ["107,512 tokenswindow size not in the log", "48,812 of 258,400 (19%)"]
        assert r["bars"] == [0, 1] and abs(r["filled"] - 18.9) < 0.6 and r["now"] == "18.9"
        assert r["tokens"] == ["4 requests · 20k in, 900 out, 237.2k cache read, 50 cache write",
                               "4 requests · 257.2k in (237.2k cached), 900 out"]
        assert r["models"] == "model-a 4"
        assert r["limits"].startswith("weekly 8% used, resets Dec 2")
        assert r["skills"].startswith("3 available · 1 called (alpha 2)2 not called in this session")
        assert r["sub"] == "none called" and r["codexSkills"] is None and r["compactions"] is None
        assert r["side"] and r["above"] and r["size"][0] > r["size"][1]
        assert "$" not in r["text"] and "never used" not in r["text"]
        assert r["headings"] == ["Sessions, from the agents' own logs", "Turns the watcher or this page ran"]

    def test_a_partial_log_says_at_least_and_unknown(self, page):
        c = session(partial=PARTIAL, context=None, compactions=2,
                    skills={"available": None, "used": {"alpha": 1}, "never_used": None},
                    subagents={"used": {"Explore": 3}, "totals": {"requests": 2, "input": 5, "output": 6, "cache_read": 7,
                                                                  "cache_write": 8}, "files": 1, "partial": False})
        x = session("codex", partial=PARTIAL, context=None, limits=None, totals=None, models=None)
        r = page(payload([c], [x]), OPEN + """
['claude', 'codex'].forEach(function (p) { var o = RESULT[p] = {}; ['context', 'compactions', 'tokens', 'models', 'limits', 'skills', 'subagents'].forEach(function (n) { o[n] = row(card(p), n); });
  o.said = card(p).querySelector('.sess-partial').textContent; });
RESULT.bars = document.querySelectorAll('.sess-bar').length;""")
        c, x = r["claude"], r["codex"]
        assert "first 64 of 80 MB" in c["said"] and "at least" in c["said"]
        assert c["context"] == x["context"] == x["models"] == x["limits"] == "unknown" and r["bars"] == 0
        assert c["compactions"] == "at least 2" and c["tokens"].startswith("at least 4 requests")
        assert c["models"] == "at least model-a 4"
        assert c["skills"] == "available unknown · at least 1 called (alpha 1)"
        # the subagent's own log is whole: its tokens are exact although the calls are a lower bound
        assert c["subagents"] == "at least Explore 35 in, 6 out, 7 cache read, 8 cache write, apart from the main thread"
        assert x["tokens"].startswith("unknown")

    def test_a_cut_subagent_log_under_a_whole_main_log(self, page):
        c = session(subagents={"used": {"Explore": 1}, "files": 1, "partial": True,
                               "totals": {"requests": 2, "input": 5, "output": 6, "cache_read": 7, "cache_write": 8}})
        r = page(payload([c]), OPEN + "RESULT.sub = row(card('claude'), 'subagents'); RESULT.tokens = row(card('claude'), 'tokens');")
        assert r["sub"].startswith("Explore 1at least 5 in") and r["tokens"].startswith("4 requests")

    def test_unknown_values_are_never_zero(self, page):
        c = session(context=None, totals=None, models=None, compactions=None, subagents=None,
                    skills={"available": None, "used": {}, "never_used": None}, last_activity_at=None, headless=None)
        r = page(payload([c]), OPEN + """
['context', 'tokens', 'models', 'skills', 'subagents'].forEach(function (n) { RESULT[n] = row(card('claude'), n); });
RESULT.head = card('claude').querySelector('.sess-head').textContent;""")
        assert r["skills"] == "available unknown · none called"
        assert r["context"] == r["models"] == r["subagents"] == "unknown" and r["tokens"].startswith("unknown")
        assert r["head"] == "062c7739 · active unknown"

    def test_a_limit_whose_reset_has_passed_says_so(self, page):
        x = session("codex", limits=[{"name": "primary", "used_percent": 90.0, "window_minutes": 300,
                                      "resets_at": "2020-01-02T08:00:00+00:00"},
                                     {"name": "secondary", "used_percent": None, "window_minutes": 10080, "resets_at": None}])
        r = page(payload(None, [x]), OPEN + "RESULT.limits = row(card('codex'), 'limits');")
        assert r["limits"].startswith("5-hour 90% used before its reset at Jan ")
        assert r["limits"].endswith("; weekly use unknown")

    def test_names_with_html_are_text(self, page):
        bad = "a <img src=x onerror=alert(1)>"
        c = session(models={bad: {"requests": 1}}, notes=[bad],
                    skills={"available": [bad], "used": {bad: 1}, "never_used": [bad]},
                    subagents={"used": {bad: 1}, "totals": None, "files": 0, "partial": False})
        data = payload([c, session(sid=bad)], [])
        data["agents"][1]["looked_in"] = bad
        r = page(data, OPEN + """RESULT.imgs = $('sessions').querySelectorAll('img').length;
RESULT.shown = ['models', 'skills', 'subagents'].map(function (n) { return row(card('claude'), n); }); RESULT.none = card('codex').textContent;""")
        assert r["imgs"] == 0 and all(bad in t for t in r["shown"]) and bad in r["none"]

    def test_no_session_for_one_agent(self, page):
        data = payload(None, [])
        data["agents"][1]["notes"] = [".codex/sessions is a symlink: not followed"]
        r = page(data, OPEN + "RESULT.x = card('codex').textContent; RESULT.c = row(card('claude'), 'context');")
        assert "No session log found for this project." in r["x"] and "~/.codex/sessions (last 14 days)" in r["x"]
        assert "not followed" in r["x"] and r["c"].startswith("107,512")

    def test_earlier_sessions_are_one_line_each_and_open_to_the_same_detail(self, page):
        data = payload([session(headless=True), session(sid="bbbbbbbb-1"), session(sid="cccccccc-1", context=None, totals=None)])
        r = page(data, OPEN + """
RESULT.head = card('claude').querySelector('.sess-head').textContent;
var e = fold('claude/earlier'); RESULT.title = e.firstChild.textContent; RESULT.closed = !e.open;
RESULT.lines = [].map.call(e.querySelectorAll('.sess-old > summary'), function (s) { return s.textContent; });
e.firstChild.click(); fold('claude/bbbbbbbb-1').firstChild.click();
RESULT.detail = row(fold('claude/bbbbbbbb-1'), 'context'); RESULT.visible = fold('claude/bbbbbbbb-1').querySelector('.sess-row').getBoundingClientRect().height > 0;""")
        assert r["head"].startswith("062c7739 · headless · active ")
        assert r["title"] == "2 earlier sessions" and r["closed"] and r["visible"]
        assert r["lines"][0].startswith("bbbbbbbb · active ")
        assert r["lines"][0].endswith("context 107.5k · 4 requests")
        assert r["lines"][1].endswith("context unknown · requests unknown")
        assert r["detail"].startswith("107,512 tokens")


class TestRefresh:
    def test_disclosures_and_focus_survive_a_refresh(self, page):
        r = page(payload([session(), session(sid="bbbbbbbb-1")]), OPEN + """
fold('claude/earlier').firstChild.click(); fold('claude/bbbbbbbb-1').firstChild.click();
var s = fold('claude/062c7739-aaaa/skills'); s.firstChild.click(); s.firstChild.focus();
$('btn-sessions-refresh').click(); await wait();
RESULT.fresh = !document.contains(s); RESULT.focus = document.activeElement.parentNode.dataset.key;
// the session gets an earlier place on the next read: its state goes with it
SESSIONS.body.agents[0].sessions.unshift(JSON.parse(JSON.stringify(SESSIONS.body.agents[0].sessions[0])));
SESSIONS.body.agents[0].sessions[0].session_id = 'dddddddd-1';
$('btn-sessions-refresh').click(); await wait();
RESULT.open = ['claude/earlier', 'claude/bbbbbbbb-1', 'claude/062c7739-aaaa/skills', 'claude/dddddddd-1/skills'].map(function (k) { return fold(k).open; });
fold('claude/earlier').firstChild.click(); $('btn-sessions-refresh').click(); await wait();
RESULT.closed = !fold('claude/earlier').open;""")
        assert r["fresh"] and r["open"] == [True, True, True, False]
        assert r["focus"] == "claude/062c7739-aaaa/skills" and r["closed"]

    def test_only_while_the_tab_shows_and_one_at_a_time(self, page):
        r = page(payload(), """
RESULT.boot = asks(); SSE.fire('change'); await wait(); RESULT.hidden = asks();
$('tab-usage').click(); await wait(); RESULT.opened = asks();
SSE.fire('change'); await wait(); RESULT.pass = asks();
var release; HOLD = new Promise(function (r) { release = r; });
$('btn-sessions-refresh').click(); $('btn-sessions-refresh').click();
var nows = ASKED.filter(function (p) { return p === '/api/now'; }).length;
SSE.fire('change'); await wait(); SSE.fire('change'); await wait();
RESULT.during = asks();
RESULT.others = ASKED.filter(function (p) { return p === '/api/now'; }).length - nows;   // a held read delays nothing else
release(); HOLD = null; await wait(); RESULT.after = asks();
$('btn-sessions-refresh').click(); await wait(); RESULT.again = asks();
$('tab-now').click(); SSE.fire('change'); await wait(); RESULT.left = asks();""")
        assert r["errors"] == []
        assert (r["boot"], r["hidden"], r["opened"], r["pass"]) == (0, 0, 1, 2)
        assert r["during"] == 3 and r["others"] == 2 and r["after"] == 3 and r["again"] == 4 and r["left"] == 4

    @pytest.mark.parametrize("bad", ["{ reject: 'Failed to fetch' }", "{ ok: false, status: 500, body: { error: 'Boom: x' } }",
                                     "{ ok: true, body: {} }"], ids=["network", "500", "shape"])
    def test_a_failed_read_keeps_the_earlier_data_and_recovers(self, page, bad):
        r = page(payload(), OPEN + f"""
var good = SESSIONS; SESSIONS = {bad};
$('btn-sessions-refresh').click(); await wait();
RESULT.said = $('sessions-error').textContent; RESULT.shown = !$('sessions-error').classList.contains('hidden');
RESULT.kept = row(card('claude'), 'context'); RESULT.rest = $('rate-line').textContent;
SESSIONS = good; $('btn-sessions-refresh').click(); await wait();
RESULT.recovered = $('sessions-error').classList.contains('hidden');""")
        assert r["shown"] and r["said"].startswith("Could not read the session logs (")
        assert "Showing what was read at " in r["said"] and r["kept"].startswith("107,512")
        assert r["recovered"] and r["rest"].startswith("Subscription window")

    def test_a_first_read_that_fails(self, page):
        r = page(payload(), "SESSIONS = { reject: 'Failed to fetch' };\n" + OPEN
                 + "RESULT.said = $('sessions-error').textContent; RESULT.cards = $('sessions-cards').textContent;")
        assert r["said"] == "Could not read the session logs (Failed to fetch)." and r["cards"] == ""


def test_a_narrow_window_stacks_the_cards(page):
    long = "a-very-long-plugin-name:" + "x" * 90
    c = session(skills={"available": [long], "used": {long: 1}, "never_used": [long] * 3}, models={long: {"requests": 1}})
    r = page(payload([c, session(sid="b" * 60)]), OPEN + """
document.querySelectorAll('#sessions details').forEach(function (d) { d.open = true; }); await wait();
var a = card('claude').getBoundingClientRect(), b = card('codex').getBoundingClientRect(), box = $('sessions');
RESULT.width = document.documentElement.clientWidth; RESULT.stacked = b.top >= a.bottom && Math.abs(a.left - b.left) < 1;
var doc = document.documentElement; RESULT.with = doc.scrollWidth; box.style.display = 'none'; RESULT.without = doc.scrollWidth;
box.style.display = '';
RESULT.overflow = box.scrollWidth > box.clientWidth || a.right > 360;
RESULT.inside = [].every.call(box.querySelectorAll('.sess-card *'), function (e) { return e.getBoundingClientRect().right <= a.right + 0.5; });""",
             frame_width=360)
    assert r["width"] == 360 and r["stacked"] and r["inside"] and not r["overflow"]
    # the tab bar alone is some pixels wider than 360 in this font; the panel must not add to that
    assert r["with"] == r["without"]


def test_the_slice_writes_text_nodes_only():
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    block = js[js.index("// ---------- Phase 82: Sessions panel"):js.index("// ---------- end Phase 82")]
    assert "innerHTML" not in block and "insertAdjacentHTML" not in block and "cost" not in block
