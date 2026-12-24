"""Phase 88: the cockpit shows where the project is. The payload's display path,
and the header's path line (the shipped markup, CSS and script slice) in real Chromium."""

from __future__ import annotations

import html as _html
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from tagteam import cockpit_api as capi

WEB = Path(__file__).resolve().parents[1] / "tagteam" / "data" / "web"


# ---------------------------------------------------------------------------
# 1. The payload
# ---------------------------------------------------------------------------

class TestDisplayPath:
    @pytest.fixture
    def home(self, tmp_path, monkeypatch):
        home = tmp_path / "jack"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        return home

    def _payload(self, project: Path) -> str:
        project.mkdir(parents=True, exist_ok=True)
        n = capi.now_payload(project)
        assert n["project_dir"] == str(project)            # the full path, always
        return n["project_dir_display"]

    def test_under_home(self, home):
        assert self._payload(home / "projects" / "x") == str(Path("~") / "projects" / "x")

    def test_home_itself(self, home):
        assert self._payload(home) == "~"

    def test_a_sibling_sharing_homes_prefix_is_not_under_home(self, home):
        sib = home.parent / "jackson" / "x"
        assert self._payload(sib) == str(sib)

    def test_outside_home(self, home):
        out = home.parent / "srv" / "x"
        assert self._payload(out) == str(out)

    def test_no_home(self, tmp_path, monkeypatch):
        def boom(cls):
            raise RuntimeError("Could not determine home directory.")
        monkeypatch.setattr(Path, "home", classmethod(boom))
        assert self._payload(tmp_path / "x") == str(tmp_path / "x")

    def test_a_relative_home_is_not_a_home(self, monkeypatch):
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("")))
        assert capi.display_path("x/y") == str(Path("x/y"))


# ---------------------------------------------------------------------------
# 2. The header, in a real layout engine
# ---------------------------------------------------------------------------

_SHIMS = r"""
function $(id) { return document.getElementById(id); }
var TOASTS = [];
function toast(kind, msg) { TOASTS.push([kind, msg]); }
function clip(value) { Object.defineProperty(navigator, 'clipboard', { value: value, configurable: true }); }
function settle() { return new Promise(function (r) { setTimeout(r, 0); }); }
function measure() {
  var q = function (id) { return $(id).getBoundingClientRect(); };
  var b = q('now-path'), h = q('now-path-head'), t = q('now-path-tail'), name = q('now-project'), bar = q('now');
  var head = $('now-path-head'), ch = t.width / Math.max(1, $('now-path-tail').textContent.length);
  // where the last `n` code units are drawn, and whether all of that is inside the button
  var drawn = function (id, n) { var node = $(id).firstChild, r = document.createRange();
    r.setStart(node, Math.max(0, node.length - n)); r.setEnd(node, node.length); return r.getBoundingClientRect(); };
  var end = drawn('now-path-tail', 6);
  // the whole path in the same font on one line: whether a cut is needed depends on the installed fonts
  var ruler = document.createElement('span'); ruler.textContent = $('now-path').textContent;
  ruler.style.cssText = 'position:fixed;white-space:pre;font:' + getComputedStyle($('now-path')).font;
  document.body.appendChild(ruler); var natural = ruler.getBoundingClientRect().width; ruler.remove();
  return { text: $('now-path').textContent, endVisible: end.width > 0 && end.left >= b.left - 0.5 && end.right <= b.right + 0.5,
           tailTextInside: drawn('now-path-tail', 1e6).left >= b.left - 0.5, head: head.textContent, tail: $('now-path-tail').textContent,
           visible: b.width > 0 && b.height > 0, below: b.top >= name.bottom - 1,
           tooWide: natural > b.width + 1, headCut: head.scrollWidth > head.clientWidth, headChars: h.width / ch,
           gap: head.textContent ? t.left - h.right : 0, tailInside: t.right <= b.right + 0.5 && t.left >= b.left - 0.5,
           inHeader: b.left >= bar.left && b.right <= bar.right && b.bottom <= bar.bottom,
           viewport: document.documentElement.clientWidth,
           overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth };
}
"""


def _page(scenario_js: str) -> str:
    page_html = (WEB / "cockpit.html").read_text(encoding="utf-8")
    css = (WEB / "cockpit.css").read_text(encoding="utf-8")
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    header = page_html[page_html.index('<header class="now" id="now">'):page_html.index("</header>") + len("</header>")]
    block = js[js.index("// ---------- Phase 88: Project path"):js.index("// ---------- end Phase 88")]
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><style>" + css + "</style></head><body>" + header
            + "<pre id='RESULT' style='white-space:pre-wrap;overflow-wrap:anywhere'></pre><script>var RESULT = null;\n"
            + "(async function () { try {\n" + _SHIMS + block + "\n" + scenario_js
            + "\n} catch (e) { RESULT = { scriptError: String(e && e.stack || e) }; }"
            + "\ndocument.getElementById('RESULT').textContent = JSON.stringify(RESULT);"
            + " if (window.parent !== window) window.parent.postMessage(JSON.stringify(RESULT), '*'); })();</script></body></html>")


def _run(scenario_js: str, frame_width: int | None = None) -> dict:
    """Run a scenario over the shipped header. `frame_width` puts the page in an iframe of
    exactly that width: a browser window has a minimum width, an iframe does not."""
    from tests.test_cockpit_activity import _find_chromium
    chrome = _find_chromium()
    if not chrome:
        pytest.skip("no Chromium/Chrome found (set TAGTEAM_TEST_CHROME): the path line needs a real layout engine")
    page = _page(scenario_js)
    if frame_width:
        page = ("<!DOCTYPE html><html><body><pre id='RESULT'></pre><script>window.addEventListener('message', function (e) {"
                " document.getElementById('RESULT').textContent = e.data; });</script>"
                f"<iframe style='width:{frame_width}px;height:800px;border:0' srcdoc=\"{_html.escape(page, quote=True)}\"></iframe>"
                "</body></html>")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "path.html"
        f.write_text(page, encoding="utf-8")
        r = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                            "--window-size=1200,900", f"--user-data-dir={d}/profile",
                            "--virtual-time-budget=2000", "--dump-dom", f.as_uri()],
                           capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-2000:]
    m = re.search(r"<pre id=\"RESULT\"[^>]*>(.*?)</pre>", r.stdout, re.S)
    assert m and m.group(1).strip(), "the page produced no RESULT (a script error?) " + r.stderr[-1500:]
    out = json.loads(_html.unescape(m.group(1)))
    assert not out.get("scriptError"), out
    return out


def _show(display: str, full: str | None = None) -> str:
    n = {"project_dir": full or display, "project_dir_display": display}
    return f"renderPath({json.dumps(n)});\n"


LONG = "~/clients/north/" + "deeply/nested/" * 12 + "checkouts/second/tagteam"


class TestPathLineInARealBrowser:
    def test_a_short_path_is_whole(self):
        r = _run(_show("~/projects/tagteam", "/Users/jack/projects/tagteam") + "RESULT = measure();")
        assert r["text"] == "~/projects/tagteam"
        assert r["visible"] and r["below"] and r["inHeader"] and r["tailInside"]
        assert not r["headCut"] and r["gap"] == 0 and not r["overflow"]

    def test_two_spans_with_room_read_as_one_path(self):
        # over the whole-path limit, still fits; the cut falls on a space, which must keep its width
        p = "~/client work/some folder " + "x" * 24
        r = _run(_show(p) + "RESULT = measure(); RESULT.width = $('now-path').getBoundingClientRect().width;"
                 "RESULT.ch = $('now-path-tail').getBoundingClientRect().width / 24;")
        assert r["head"].endswith(" ") and r["text"] == p
        assert not r["headCut"] and abs(r["gap"]) < 0.5
        assert abs(r["width"] - r["ch"] * len(p)) < 2

    def test_a_long_path_is_cut_in_the_middle(self):
        r = _run(_show(LONG) + "RESULT = measure();")
        assert r["headCut"] and r["headChars"] >= 7.5
        assert r["tail"] == LONG[-24:] and r["tailInside"]
        assert r["inHeader"] and r["below"] and not r["overflow"]

    @pytest.mark.parametrize("path, cut", [(LONG, True), ("/" + "s" * 35, False)])
    def test_a_narrow_window_keeps_both_ends(self, path, cut):
        r = _run(_show(path) + "RESULT = measure();", frame_width=360)
        assert r["viewport"] == 360
        assert r["headCut"] is cut and r["tailInside"] and r["inHeader"] and not r["overflow"]
        if cut:
            assert r["headChars"] >= 7.5 and r["tail"] == LONG[-24:]

    # Full-width glyphs take about twice the room of a Latin letter, so characters cannot be counted.
    # Below and above the 36 characters that are never cut in Latin text; emoji are wider still.
    @pytest.mark.parametrize("path", ["~/資料/" + "資料/" * 9 + "本番", "~/資料/" + "資料/" * 19 + "本番",
                                      "~/資料/" + "📁" * 40 + "資料/本番"], ids=["34", "64", "emoji"])
    def test_wide_glyphs_in_a_narrow_window_keep_both_ends(self, path):
        r = _run(_show(path) + "RESULT = measure();", frame_width=360)
        assert r["viewport"] == 360 and r["text"] == path
        assert r["endVisible"] and r["tailInside"] and r["tailTextInside"] and r["tail"].endswith("資料/本番")
        # Not every machine has a full-width CJK font (CI does not): cut exactly when the drawn path is too wide.
        assert r["headCut"] is r["tooWide"]
        if r["headCut"]:
            assert r["headChars"] >= 3 and r["head"].startswith("~/資料")
        assert r["inHeader"] and not r["overflow"]

    def test_wide_glyphs_with_room_are_not_cut(self):
        path = "~/" + "資料/" * 10 + "本番"
        r = _run(_show(path) + "RESULT = measure();")
        assert r["text"] == path and not r["headCut"] and abs(r["gap"]) < 0.5 and r["endVisible"]

    def test_the_cut_does_not_split_a_character_from_its_mark(self):
        path = "~/" + "e\u0301" * 60                      # a decomposed é, as macOS file names can carry
        r = _run(_show(path) + "RESULT = measure();", frame_width=360)
        assert r["text"] == path and r["tail"] == "e\u0301" * 24 and r["endVisible"]

    def test_the_end_stays_visible_when_even_the_tail_does_not_fit(self):
        r = _run(_show(LONG) + "RESULT = measure();", frame_width=200)
        assert r["endVisible"]

    def test_html_in_a_path_is_text(self):
        p = "/srv/<img src=x onerror=alert(1)>&amp;/" + "a" * 20
        r = _run(_show(p) + "RESULT = measure(); RESULT.elements = $('now-path').querySelectorAll('span *').length;")
        assert r["text"] == p and r["elements"] == 0

    def test_an_older_server_without_the_display_field(self):
        r = _run("renderPath({project_dir: '/srv/x'}); RESULT = measure();")
        assert r["text"] == "/srv/x" and r["visible"]


class TestCopyInARealBrowser:
    FULL = "/Users/jack/projects/tagteam"

    def test_success_is_reported_only_after_the_clipboard_resolves(self):
        r = _run(_show("~/projects/tagteam", self.FULL) + """
var wrote = [], done;
clip({ writeText: function (t) { wrote.push(t); return new Promise(function (r) { done = r; }); } });
$('now-path').click(); await settle();
RESULT = { wrote: wrote.slice(), before: TOASTS.slice() };
done(); await settle();
RESULT.after = TOASTS;""")
        assert r["wrote"] == [self.FULL]
        assert r["before"] == []
        assert r["after"] == [["ok", "Copied " + self.FULL]]

    @pytest.mark.parametrize("clipboard", [
        "{ writeText: function () { return Promise.reject(new Error('denied')); } }",
        "undefined",
    ], ids=["rejected", "missing"])
    def test_a_failure_shows_the_full_path(self, clipboard):
        r = _run(_show("~/projects/tagteam", self.FULL)
                 + f"clip({clipboard}); $('now-path').click(); await settle(); RESULT = {{ toasts: TOASTS }};")
        assert len(r["toasts"]) == 1
        kind, msg = r["toasts"][0]
        assert kind == "err" and self.FULL in msg


def test_render_now_draws_the_path_before_the_lanes_are_fitted():
    js = (WEB / "cockpit.js").read_text(encoding="utf-8")
    body = js[js.index("function renderNow(n)"):js.index("$('btn-watcher').addEventListener")]
    assert 0 < body.index("renderPath(n);") < body.index("fitLanes();")
