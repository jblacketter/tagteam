/* Tagteam Cockpit (Phase 34) — plain JS, no framework, no build step.
 *
 * Zones, top to bottom (UX pass 2026-08-17: attention order = page order):
 * the Now strip (project · phase · who is working / who we wait on ·
 * watcher on/off · connection), the Needs-you banner (loud only when a
 * human is required; the Start card is an invitation), the Cycle region
 * (Phase 43: Lead | Reviewer lanes + the Activity log of every turn), the
 * tabs (<lead name> | Rounds | Diff | Usage | Notes). The page speaks the
 * arbiter's words — the CLI's names live in tooltips and the confirm modal.
 * Live via EventSource(/api/events); polling fallback.
 * Every control: pending → server {ok, message} as a toast; final actions
 * confirm with the exact CLI line the server will run (dry_run).
 */
(function () {
  'use strict';

  // ---------- helpers ----------
  var $ = function (id) { return document.getElementById(id); };
  var tokenMeta = document.querySelector('meta[name="tagteam-token"]');
  var TOKEN = tokenMeta ? tokenMeta.getAttribute('content') : null;
  // Phase 35: when the hub mounts this cockpit at /p/<id>/, the server
  // injects <meta name="tagteam-base"> and every API / EventSource /
  // navigation URL is prefixed with it. Standalone: absent → '' (identical).
  var baseMeta = document.querySelector('meta[name="tagteam-base"]');
  var BASE = baseMeta ? (baseMeta.getAttribute('content') || '').replace(/\/$/, '') : '';
  function url(path) { return BASE + path; }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function fmtAge(s) {
    if (s == null || isNaN(s)) return '?';
    s = Math.max(0, Math.floor(s));
    var d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    if (d) return d + 'd' + String(h).padStart(2, '0') + 'h';
    if (h) return h + 'h' + String(m).padStart(2, '0') + 'm';
    if (m) return m + 'm' + String(sec).padStart(2, '0') + 's';
    return sec + 's';
  }
  function fmtTs(ts) {
    if (!ts) return '';
    var d = new Date(ts);
    if (isNaN(d.getTime())) return String(ts).slice(0, 19);
    return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }
  function fmtTime(ts) {
    if (!ts) return '';
    var d = new Date(ts);
    if (isNaN(d.getTime())) return String(ts).slice(11, 19);
    return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }
  function fmtInt(v) { return (typeof v === 'number') ? v.toLocaleString() : '-'; }
  function firstLine(s, n) {
    s = String(s || '').trim();
    var line = s.split('\n')[0];
    if (line.length > (n || 160)) line = line.slice(0, (n || 160) - 1) + '…';
    return line;
  }
  function getJSON(path) {
    return fetch(url(path), { cache: 'no-store' }).then(function (r) {
      return r.json().then(function (b) { return { ok: r.ok, status: r.status, body: b }; });
    });
  }
  function postJSON(path, data) {
    var headers = { 'Content-Type': 'application/json' };
    if (TOKEN) headers['X-Tagteam-Token'] = TOKEN;
    return fetch(url(path), { method: 'POST', headers: headers, body: JSON.stringify(data || {}) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (b) {
          return { ok: r.ok && b.ok !== false, status: r.status, body: b };
        });
      });
  }
  function toast(kind, msg, cli) {
    var t = el('div', 'toast ' + kind);
    t.textContent = msg || (kind === 'ok' ? 'Done.' : 'Failed.');
    if (cli) { var c = el('span', 't-cli', cli); t.appendChild(c); }
    $('toasts').appendChild(t);
    setTimeout(function () { t.style.opacity = '0'; t.style.transition = 'opacity .4s'; }, kind === 'err' ? 9000 : 5000);
    setTimeout(function () { t.remove(); }, kind === 'err' ? 9600 : 5600);
  }

  // Run an action with the feedback contract: pending → toast(message).
  // `confirmText` → confirm modal showing the exact CLI first (dry_run).
  // Phase 98: a cancel is bound to the record it was offered for, fixed when the dialog opens.
  function slotRef(token, op) { return { expect: token || 'none', op: op || 'stop' }; }
  function act(btn, url, data, opts) {
    opts = opts || {};
    var run = function () {
      if (btn) { btn.disabled = true; btn.classList.add('pending'); }
      return postJSON(url, data).then(function (r) {
        var msg = (r.body && (r.body.message || r.body.error)) || (r.ok ? 'Done.' : 'Failed (' + r.status + ')');
        toast(r.ok ? 'ok' : 'err', msg, r.body && r.body.cli);
        if (opts.onDone) opts.onDone(r);
        if (r.ok) refreshAll('action'); else if (opts.onError) opts.onError(msg);
        return r;
      }).catch(function (e) {
        toast('err', 'Request failed: ' + e);
      }).then(function (r) {
        if (btn) { btn.disabled = false; btn.classList.remove('pending'); }
        return r;
      });
    };
    if (!opts.confirm) return run();
    // dry-run to get the exact CLI line the server would run
    return postJSON(url, Object.assign({}, data, { dry_run: true })).then(function (r) {
      if (!r.ok) { toast('err', (r.body && (r.body.message || r.body.error)) || 'Cannot prepare action'); return; }
      confirmModal(opts.confirm.title, opts.confirm.body, r.body.cli, run, opts.confirm.labels);
    });
  }

  var confirmCb = null;
  function confirmModal(title, body, cli, onOk, labels) {
    // Error prevention: a destructive confirm names the action on its
    // button ("Stop the turn" / "Keep going"), never a generic Run/Cancel
    // pair that reads two ways for a cancel action.
    labels = labels || {};
    $('confirm-title').textContent = title;
    $('confirm-body').textContent = body || '';
    $('confirm-cli').textContent = cli || '';
    // Phase 71b: a config edit shows its diff above the CLI line
    $('confirm-diff').textContent = labels.diff || '';
    $('confirm-diff').classList.toggle('hidden', !labels.diff);
    $('confirm-ok').textContent = labels.ok || 'Run';
    $('confirm-ok').className = 'btn ' + (labels.danger ? 'btn-danger-solid' : 'btn-primary');
    $('confirm-cancel').textContent = labels.cancel || 'Cancel';
    confirmCb = onOk;
    $('confirm').classList.remove('hidden');
    $('confirm-ok').focus();
  }
  $('confirm-cancel').addEventListener('click', function () { $('confirm').classList.add('hidden'); confirmCb = null; });
  $('confirm-ok').addEventListener('click', function () { var cb = confirmCb; $('confirm').classList.add('hidden'); confirmCb = null; if (cb) cb(); });
  $('confirm').addEventListener('click', function (e) { if (e.target === $('confirm')) { $('confirm').classList.add('hidden'); confirmCb = null; } });

  // ---------- state ----------
  var NOW = null;              // /api/now payload
  var START = null;            // /api/start payload (Phase 37 launch intent)
  var CYCLE_ID = null;         // "<phase>_<type>"
  var briefCurrent = null;     // /api/brief/current payload
  var lastRoundsKey = null;
  var diffLoaded = false, usageLoaded = false, notesLoaded = false;
  var expandedFeed = {};       // id -> bool
  var expandedFiles = {};      // path -> bool

  // ---------- Now strip ----------
  function renderNow(n) {
    NOW = n;
    var st = n.state || {};
    var phase = st.phase, type = st.type;
    CYCLE_ID = (phase && type) ? phase + '_' + type : null;
    if (FEED_CYCLE !== CYCLE_ID) clearFeed(CYCLE_ID);
    setLaneCycle(CYCLE_ID);   // Phase 58: a new cycle clears chips and the reviewer lane
    var projName = (n.project_dir || '').split('/').filter(Boolean).slice(-1)[0] || 'project';
    $('now-project').textContent = projName; $('now-project').title = n.project_dir || '';
    renderPath(n);
    document.title = projName + ' — Tagteam';

    // phase chip: "lead-gen-rebuild — implementation, round 2 — approved"
    var cyc = $('chip-cycle');
    if (phase) {
      cyc.innerHTML = '<b>' + esc(phase) + '</b> — ' + esc(typeWord(type)) + ', round ' + esc(st.round);
      var cs = n.cycle && n.cycle.state;
      if (cs && cs !== 'in-progress') cyc.innerHTML += ' — <span class="' + (cs === 'approved' ? '' : 'muted') + '">' + esc(cycleWord(cs)) + '</span>';
    } else {
      cyc.textContent = 'no phase in progress';
    }

    // Phase 68: who has the ball is ONE sentence, derived server-side (n.headline);
    // the watcher's facts and history live in the drawer behind it.
    renderTurnBar(n);
    renderDrawerFacts(n);
    if (n.paused) {
      $('btn-pause').textContent = 'Resume';
      $('btn-pause').title = 'resume turns (tagteam resume) — the watcher picks up the waiting turn';
    } else {
      $('btn-pause').textContent = 'Pause';
      $('btn-pause').title = 'pause turns (tagteam pause) — nothing new is started until you resume';
    }

    // Phase 38: gate chip — only when the gate is on; last decision for this cycle.
    var gc = $('chip-gate');
    var gk = n.gatekeeper || {};
    if (gc) {
      if (gk.enabled) {
        gc.classList.remove('hidden');
        gc.className = 'chip' + (gk.last && gk.last.status === 'bounce' ? ' warn' : (gk.last ? ' ok' : ''));
        if (gk.last) {
          gc.innerHTML = 'pre-check ' + (gk.last.status === 'pass' ? '&#10003; passed' : '&#8617; bounced') + ' r' + esc(gk.last.round);
          gc.title = (gk.last.headline || ('gate ' + gk.last.status)) + (gk.last.ts ? ' · ' + fmtTs(gk.last.ts) : '');
        } else {
          gc.textContent = 'pre-checks on';
          gc.title = 'the gatekeeper runs the tests and a scope check before each review (' + (gk.on || []).join(', ') + ')';
        }
      } else gc.classList.add('hidden');
    }

    var notes = $('chip-notes');
    if (n.pending_notes) { notes.classList.remove('hidden'); notes.textContent = n.pending_notes + ' note' + (n.pending_notes > 1 ? 's' : '') + ' waiting'; }
    else notes.classList.add('hidden');
    var nc = $('notes-count'); nc.textContent = n.pending_notes ? String(n.pending_notes) : '';

    renderLanes(n);
    renderNeeds();
    fitLanes();
  }

  $('btn-watcher').addEventListener('click', function (e) {
    e.stopPropagation();
    var wr = (NOW && NOW.watcher) || {};
    if (wr.running) {
      act($('btn-watcher'), '/api/watch/stop', {}, { confirm: { title: 'Stop the watcher?', body: 'Sends SIGTERM to the pidfile\'d watcher only if its identity verifies.' } });
    } else {
      var mode = watcherStartMode();
      act($('btn-watcher'), '/api/watch/start', { mode: mode }, { confirm: { title: 'Start the watcher?', body: watcherStartBody(mode) } });
    }
  });

  $('btn-pause').addEventListener('click', function () {
    var btn = this;
    if (NOW && NOW.paused) act(btn, '/api/resume', {});
    else act(btn, '/api/pause', { reason: 'paused from the cockpit' });
  });
  // (Phase 43: the tail drawer is gone — the running Activity row streams
  // the same log, and Cancel lives on that row.)

  // ---------- Phase 88: Project path (text nodes only) ----------
  // Shows `project_dir_display` (the server knows the home folder, the browser
  // does not); copies `project_dir`, the full path. CSS does the cutting.
  // Widths in Latin characters: up to WHOLE is never cut; a longer path always shows its last TAIL.
  // Measured, not counted: a CJK character or an emoji takes about the room of two.
  var PATH_WHOLE = 36, PATH_TAIL = 24;
  var PATH = { full: '', shown: '' };
  function pathChars(p) {   // whole characters: a cut must not part a letter from its combining mark
    if (!(window.Intl && Intl.Segmenter)) return Array.from(p);
    return Array.from(new Intl.Segmenter().segment(p), function (s) { return s.segment; });
  }
  // Needs the button on screen: the tail span is the ruler.
  function splitPath(p) {
    var tail = $('now-path-tail'), range = document.createRange();
    function width(from) {
      range.setStart(tail.firstChild, from); range.setEnd(tail.firstChild, tail.firstChild.length);
      return range.getBoundingClientRect().width;
    }
    tail.textContent = '0'.repeat(PATH_WHOLE);
    var whole = width(0) + 0.5, most = whole * PATH_TAIL / PATH_WHOLE;
    tail.textContent = p;
    if (!p || width(0) <= whole) return { head: '', tail: p };
    var c = pathChars(p), at = p.length;
    while (c.length) {
      var next = at - c.pop().length;
      if (width(next) > most) break;
      at = next;
    }
    return { head: p.slice(0, at), tail: p.slice(at) };
  }
  function renderPath(n) {
    var full = n.project_dir || '', shown = n.project_dir_display || full;
    if (full === PATH.full && shown === PATH.shown) return;
    PATH.full = full; PATH.shown = shown;
    var btn = $('now-path');
    btn.classList.toggle('hidden', !full);
    $('now-path-head').textContent = '';
    var parts = splitPath(shown);
    $('now-path-head').textContent = parts.head;
    $('now-path-tail').textContent = parts.tail;
    btn.title = full + '\nclick to copy';
    btn.setAttribute('aria-label', 'Copy project path ' + full);
  }
  function copyPath() {
    var full = PATH.full;
    // A missing navigator.clipboard throws in the executor, so it rejects like a refusal does.
    return new Promise(function (resolve) { resolve(navigator.clipboard.writeText(full)); }).then(
      function () { toast('ok', 'Copied ' + full); },
      function () { toast('err', 'Could not copy. The project path is:\n' + full); });
  }
  $('now-path').addEventListener('click', copyPath);
  // ---------- end Phase 88 ----------

  // ---------- Phase 68: Turn bar + watcher drawer (text nodes only — the page holds the POST token) ----------
  // The sentence, its tone and its age come from the server (`n.headline`,
  // cockpit_api.headline). This block only presents them: it appends the ONE
  // ticking age, colours the bar, and fills the drawer. It must not work out
  // who has the ball for itself.
  var HEAD = null;                 // the headline being shown (age ticks locally between polls)
  var DRAWER = { open: false, all: false, events: [], sig: '', rendered: false, unread: false, follow: true, timer: null };
  var DRAWER_KEY = 'tagteam.cockpit.drawer';
  var KIND_FAMILY = { turn: 'dispatch', sent: 'dispatch', resumed: 'dispatch', advance: 'dispatch', start: 'dispatch', stop: 'dispatch',
    gate: 'check', panel: 'check', paused: 'hold', watchdog: 'hold', done: 'done',
    'send-failed': 'problem', refused: 'problem', stuck: 'problem', error: 'problem', aborted: 'problem', escalated: 'problem', info: 'info' };
  var TERMINAL_MODES = { iterm2: 1, terminal: 1, tmux: 1 };

  function renderTurnBar(n) {
    var h = (n && n.headline) || { state: 'idle', tone: 'idle', text: '…', age_s: null };
    HEAD = { state: h.state, tone: h.tone, text: h.text, age_s: h.age_s, role: h.role };
    var bar = $('turn-bar');
    bar.className = 'turn-bar tone-' + (h.tone || 'idle') + (h.role === 'lead' || h.role === 'reviewer' ? ' role-' + h.role : '');
    bar.dataset.state = h.state || '';
    $('turn-text').textContent = h.text || '';
    paintTurnAge();
  }
  function paintTurnAge() {
    $('turn-age').textContent = (HEAD && HEAD.age_s != null) ? '· ' + fmtAge(Math.round(HEAD.age_s)) : '';
  }
  function tickTurnBar() {        // called once a second by renderNowAges
    if (HEAD && HEAD.age_s != null) { HEAD.age_s += 1; paintTurnAge(); if (NOW && NOW.headline) NOW.headline.age_s = HEAD.age_s; }
  }

  function watcherStartMode() { return (START && START.headless && START.headless.ok) ? 'headless' : 'notify'; }
  function headlessReasons() { return (START && START.headless && !START.headless.ok && START.headless.errors) || []; }
  function watcherStartBody(mode) {
    if (mode === 'headless') return 'From then on each waiting turn runs by itself as a fresh agent process, detached from this server.';
    var why = headlessReasons();
    return 'Starts a watcher that only NOTIFIES you on each turn flip — it runs no turns. This page cannot run the agents itself yet' +
      (why.length ? ': ' + why.join('; ') + '.' : '.');
  }
  function watcherNote(n) {       // why the lanes may be empty / why this page cannot run turns
    var wr = (n && n.watcher) || {};
    if (wr.running && TERMINAL_MODES[wr.mode]) return 'Agents are running in their terminals (' + wr.mode + '). The lanes show only turns the cockpit runs itself.';
    if (wr.running && wr.mode === 'notify') return 'This watcher only notifies you; it runs no turns.';
    var why = headlessReasons();
    if (!wr.running && why.length) return 'This page cannot run the agents itself yet: ' + why.join('; ') + '.';
    return '';
  }

  function fact(dl, label, value, cls) {
    dl.appendChild(el('dt', null, label));
    dl.appendChild(el('dd', cls || null, value));
  }
  function renderDrawerFacts(n) {
    var wr = (n && n.watcher) || {}; var beat = wr.beat || {};
    var dl = $('wd-facts');
    while (dl.firstChild) dl.removeChild(dl.firstChild);
    if (wr.running) fact(dl, 'watcher', 'running — ' + (wr.mode || 'mode unknown') + ', pid ' + wr.pid + (wr.started_at ? ', since ' + fmtTime(wr.started_at) : ''));
    else fact(dl, 'watcher', wr.stale_pidfile ? 'not running — the recorded process died' : 'not running', (n && n.owed) ? 'warn' : null);
    fact(dl, 'last look', beat.text || 'never', beat.state === 'stale' ? 'danger' : null);
    fact(dl, 'turns', n && n.paused ? 'paused' + (n.paused.by ? ' by ' + n.paused.by : '') + (n.paused.reason ? ' — ' + n.paused.reason : '') : 'not paused', n && n.paused ? 'warn' : null);
    if (n && n.last_turn) fact(dl, 'last turn', lastTurnText(n.last_turn).replace(/^last: /, ''));
    var wbtn = $('btn-watcher');
    if (wr.running) {
      wbtn.textContent = 'Stop the watcher'; wbtn.title = 'stop this watcher (identity-checked)';
      wbtn.classList.toggle('hidden', wr.source !== 'pidfile');
    } else {
      wbtn.textContent = 'Start the watcher'; wbtn.title = 'tagteam watch --mode ' + watcherStartMode() + ' --pidfile';
      wbtn.classList.remove('hidden');
    }
    var note = watcherNote(n);
    $('wd-note').textContent = note;
    $('wd-note').classList.toggle('hidden', !note);
  }

  function drawerRow(ev) {
    var fam = KIND_FAMILY[ev.kind] || 'info';
    var row = el('div', 'wd-row f-' + fam);
    row.dataset.kind = ev.kind || 'info';
    row.appendChild(el('span', 't', fmtTime(ev.ts)));
    row.appendChild(el('span', 'k', ev.kind || 'info'));
    var msg = String(ev.msg == null ? '' : ev.msg).replace(/^\s+/, '');
    if (ev.repeat > 1) msg += '   (×' + ev.repeat + ', until ' + fmtTime(ev.last_ts) + ')';
    row.appendChild(el('span', 'm', msg));
    return row;
  }
  function atBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 8; }
  function evKey(ev) { return [ev.ts, ev.kind, ev.seq, ev.msg].join('|'); }                 // which event
  function evSig(ev) { return evKey(ev) + '|' + (ev.repeat || 1) + '|' + (ev.last_ts || ''); } // …and its current content
  function listSig(events) { return events.map(evSig).join('\n'); }
  // A row's top measured in the SCROLL CONTAINER's own coordinates (the same origin as scrollTop).
  // Not `row.offsetTop`: that is relative to the offsetParent, which under the shipped CSS is
  // `.wd-history` (position: relative), not the scroll box — so it includes the heading above the
  // box and the box's border and padding (impl r2, reproduced in headless Chromium: the reader was
  // anchored to the wrong event). Bounding rectangles are origin-independent.
  function rowTopIn(box, row) {
    return row.getBoundingClientRect().top - box.getBoundingClientRect().top - (box.clientTop || 0) + box.scrollTop;
  }
  function topAnchor(box) {        // the first row the reader can see, and how far into it they are
    var rows = box.children;
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (!(r.dataset && r.dataset.key)) continue;
      var top = rowTopIn(box, r);
      if (top + r.getBoundingClientRect().height > box.scrollTop + 0.5) return { key: r.dataset.key, delta: box.scrollTop - top };
    }
    return null;
  }
  function renderDrawerRows(events) {
    var box = $('wd-rows');
    events = events || [];
    var first = !DRAWER.rendered;
    var follow = first || atBottom(box);            // follow new rows only while already at the bottom
    // The API returns a rolling window: at capacity the LENGTH never changes, and a folded row can
    // grow in place — so "is there something new" compares content, never counts.
    var changed = !first && listSig(events) !== DRAWER.sig;
    var anchor = follow ? null : topAnchor(box);
    var top = box.scrollTop;
    DRAWER.events = events; DRAWER.sig = listSig(events); DRAWER.rendered = true;
    while (box.firstChild) box.removeChild(box.firstChild);
    var shown = 0, anchorRow = null;
    events.forEach(function (ev) {
      if (!DRAWER.all && (ev.kind || 'info') === 'info') return;
      var row = drawerRow(ev); row.dataset.key = evKey(ev);
      box.appendChild(row); shown += 1;
      if (anchor && row.dataset.key === anchor.key) anchorRow = row;
    });
    if (!shown) {
      box.appendChild(el('div', 'wd-empty', events.length
        ? 'Only routine lines so far — tick "show everything" to see them.'
        : 'No watcher history yet — it is recorded once a watcher runs here (tagteam 3.14.5+).'));
    }
    if (follow) { box.scrollTop = box.scrollHeight; DRAWER.unread = false; }
    else {
      // keep the reader on the SAME EVENT (the oldest rows drop out of the window as new ones
      // arrive, so the same pixel offset would be a different line); if it is gone, stay put
      box.scrollTop = anchorRow ? rowTopIn(box, anchorRow) + anchor.delta : top;
      if (changed) DRAWER.unread = true;            // stays until the reader follows or clicks
    }
    $('wd-new').classList.toggle('hidden', !DRAWER.unread);
    DRAWER.follow = follow;
  }
  function drawerCaughtUp() { DRAWER.unread = false; $('wd-new').classList.add('hidden'); }
  function loadWatcherEvents() {
    if (!DRAWER.open) return Promise.resolve();   // nothing is fetched while the drawer is closed
    return getJSON('/api/watcher/events?n=200&chatter=' + (DRAWER.all ? '1' : '0')).then(function (r) {
      if (r.ok && r.body && DRAWER.open) renderDrawerRows(r.body.events || []);
    });
  }
  function refreshDrawer() {
    // `last look` is a sentence with an age in it; while the drawer is open it
    // is re-read every few seconds rather than left to go stale for 30 s.
    if (!DRAWER.open) return;
    getJSON('/api/now').then(function (r) { if (r.ok && r.body && DRAWER.open) { renderTurnBar(r.body); NOW.watcher = r.body.watcher; NOW.paused = r.body.paused; renderDrawerFacts(r.body); } });
    loadWatcherEvents();
  }
  function setDrawer(open) {
    DRAWER.open = !!open;
    $('watcher-drawer').classList.toggle('hidden', !DRAWER.open);
    $('turn-bar').setAttribute('aria-expanded', DRAWER.open ? 'true' : 'false');
    $('turn-caret').textContent = DRAWER.open ? '▴' : '▾';
    try { localStorage.setItem(DRAWER_KEY, DRAWER.open ? '1' : '0'); } catch (e) {}
    if (DRAWER.timer) { clearInterval(DRAWER.timer); DRAWER.timer = null; }
    if (DRAWER.open) { loadWatcherEvents(); DRAWER.timer = setInterval(refreshDrawer, 5000); }
    if (typeof fitLanes === 'function') fitLanes();
  }
  $('turn-bar').addEventListener('click', function () { setDrawer(!DRAWER.open); });
  $('wd-all').addEventListener('change', function () { DRAWER.all = !!$('wd-all').checked; DRAWER.rendered = false; loadWatcherEvents(); });
  $('wd-new').addEventListener('click', function () { var box = $('wd-rows'); box.scrollTop = box.scrollHeight; drawerCaughtUp(); });
  $('wd-rows').addEventListener('scroll', function () { if (DRAWER.unread && atBottom($('wd-rows'))) drawerCaughtUp(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && DRAWER.open && !document.querySelector('.modal-overlay:not(.hidden)')) setDrawer(false); });
  // ---------- end Phase 68 ----------

  // ---------- Needs you ----------
  function briefSections(md) {
    // Split the brief markdown by "## " headings → [{title, text}]
    var out = [], cur = null;
    String(md || '').split('\n').forEach(function (line) {
      var m = /^##\s+(.*)$/.exec(line);
      if (m) { cur = { title: m[1].trim(), text: '' }; out.push(cur); }
      else if (cur) cur.text += line + '\n';
      else if (line.trim() && !/^#\s/.test(line) && !/^<!--/.test(line)) { cur = { title: '', text: line + '\n' }; out.push(cur); }
    });
    return out;
  }

  function cardShell(kind, title, meta) {
    var c = el('div', 'card ' + kind);
    var h = el('div', 'card-head');
    h.appendChild(el('span', 'card-kind', kind === 'hold' ? 'hold' : kind === 'stale' ? 'attention' : kind));
    h.appendChild(el('span', 'card-title', title));
    if (meta) { var m = el('span', 'card-meta', meta); m.style.marginLeft = 'auto'; h.appendChild(m); }
    c.appendChild(h);
    return c;
  }
  function textareaRow(placeholder, rows) {
    var ta = el('textarea'); ta.placeholder = placeholder; ta.rows = rows || 3; return ta;
  }
  function inlineError(card, msg) {
    var e = card.querySelector('.inline-error') || card.appendChild(el('div', 'inline-error'));
    e.textContent = msg || '';
  }

  function renderNeeds() {
    var wrap = $('needs-cards'); wrap.innerHTML = '';
    var cards = 0;
    var n = NOW || {}; var st = n.state || {}; var cs = n.cycle && n.cycle.state;

    // Escalation / question — from the current event (Phase 33 rule)
    if (cs === 'escalated' || cs === 'needs-human') {
      var ev = briefCurrent && briefCurrent.event;
      var brief = briefCurrent && briefCurrent.brief;
      var kind = cs === 'escalated' ? 'escalation' : 'question';
      var card = cardShell(kind, cs === 'escalated' ? 'Escalation — rule on ' + st.phase + '/' + st.type + ' r' + st.round
                                                    : 'Question from ' + (ev ? ev.role : 'the reviewer') + ' — ' + st.phase + '/' + st.type + ' r' + st.round,
                           ev ? fmtTs(ev.ts) : '');
      card.id = 'needs-question';          // Phase 92: the reviewer lane links here
      if (ev) {
        var long = (ev.content || '').length > 420 || (ev.content || '').split('\n').length > 7;
        var body = el('div', 'card-body' + (long ? ' clamp' : ''), ev.content || '');
        card.appendChild(body);
        if (long) {
          var more = el('button', 'link-btn', 'show all'); more.addEventListener('click', function () { body.classList.toggle('clamp'); more.textContent = body.classList.contains('clamp') ? 'show all' : 'show less'; });
          card.appendChild(more);
        }
      }
      // brief
      if (brief) {
        var b = el('div', 'brief');
        var bm = el('div', 'brief-meta', 'Brief #' + brief.id + ' (' + brief.kind + ' a' + brief.attempt + ', ' + brief.status + ') · ' + (brief.path || '').split('/').slice(-1)[0]);
        b.appendChild(bm);
        briefSections(brief.content).forEach(function (s) {
          if (s.title) b.appendChild(el('h4', null, s.title));
          var sec = el('div', 'sec' + (/recommendation/i.test(s.title) ? ' rec' : ''), s.text.trim());
          b.appendChild(sec);
        });
        card.appendChild(b);
      } else if (cs === 'escalated' || cs === 'needs-human') {
        var attempts = (briefCurrent && briefCurrent.attempts) || [];
        var txt = attempts.length ? ('Brief attempts: ' + attempts.map(function (a) { return 'a' + a.attempt + ' ' + a.status; }).join(', ')) : 'No brief yet for this event.';
        var hb = el('div', 'hint'); hb.textContent = txt + ' ';
        if (n.briefer_enabled) {
          var running = attempts.some(function (a) { return a.status === 'running'; });
          var gb = el('button', 'btn btn-small', running ? 'Brief running…' : 'Generate brief');
          gb.disabled = running; gb.title = 'tagteam brief --generate';
          gb.addEventListener('click', function () { act(gb, '/api/brief/generate', {}); });
          hb.appendChild(gb);
        } else {
          var code = el('code', null, 'briefer.enabled: true'); hb.appendChild(document.createTextNode('Enable the briefer in tagteam.yaml (')); hb.appendChild(code); hb.appendChild(document.createTextNode(') to get a decision brief.'));
        }
        card.appendChild(hb);
      }
      // ruling controls
      var ta = textareaRow(cs === 'escalated' ? 'Comment for the lead (required for Request changes; optional for Approve)…' : 'Your answer…', 3);
      card.appendChild(ta);
      var row = el('div', 'row');
      var safe = el('div', 'actions-safe'); var fin = el('div', 'actions-final');
      if (cs === 'escalated') {
        var rc = el('button', 'btn', 'Request changes'); rc.title = 'tagteam rule request-changes --content …';
        rc.addEventListener('click', function () {
          if (!ta.value.trim()) { inlineError(card, 'Request changes needs a comment.'); ta.focus(); return; }
          inlineError(card, '');
          act(rc, '/api/rule', { ruling: 'request-changes', content: ta.value.trim() }, { confirm: { title: 'Request changes?', body: 'The lead gets the turn back with your comment (recorded as an arbiter ruling).' }, onError: function (m) { inlineError(card, m); } });
        });
        safe.appendChild(rc);
        var ap = el('button', 'btn btn-approve', 'Approve'); ap.title = 'tagteam rule approve';
        ap.addEventListener('click', function () {
          inlineError(card, '');
          act(ap, '/api/rule', { ruling: 'approve', content: ta.value.trim() }, { confirm: { title: 'Approve and close the cycle?', body: 'This is final: the cycle is marked approved.' }, onError: function (m) { inlineError(card, m); } });
        });
        fin.appendChild(ap);
      } else {
        var sel = el('select'); ['reviewer', 'lead'].forEach(function (r) { var o = el('option', null, 'to ' + r); o.value = r; sel.appendChild(o); });
        safe.appendChild(sel);
        var an = el('button', 'btn btn-primary', 'Answer'); an.title = 'tagteam rule answer --to … --content …';
        an.addEventListener('click', function () {
          if (!ta.value.trim()) { inlineError(card, 'An answer needs content.'); ta.focus(); return; }
          inlineError(card, '');
          act(an, '/api/rule', { ruling: 'answer', content: ta.value.trim(), to: sel.value }, { confirm: { title: 'Send the answer?', body: 'Delivered as an interjection; the ' + sel.value + ' gets the turn.' }, onError: function (m) { inlineError(card, m); } });
        });
        fin.appendChild(an);
      }
      row.appendChild(safe); row.appendChild(fin); card.appendChild(row);
      wrap.appendChild(card); cards++;
    }

    // Phase 37 / UX pass: the Start card — ONE button. Running turns from
    // this page (the "headless" engine) is how the cockpit works, not a
    // choice to make here; terminal users start from the terminal
    // (`tagteam session start`). The card says exactly what Start will do.
    // It is an invitation, not an alarm: it does not count toward "needs you".
    var launchPending = n.launch && n.launch.status === 'pending';
    var startCard = false;
    var lead = (n.agents && n.agents.lead) || 'the lead';
    // Phase 69: the Start card is gone — every Start now lives on the Roadmap tab (a ready phase, or
    // "Start implementation" on the phase in progress), behind ONE board-wide guard. What stays here
    // is the not-set-up hint, which only the arbiter can act on.
    if (START && START.intent && !START.intent.command && START.intent.reason && /not set up/.test(START.intent.reason)) {
      var nc = cardShell('stale', 'Not set up yet', '');
      nc.appendChild(el('div', 'hint', START.intent.reason)); wrap.appendChild(nc); cards++;
    }

    // Hold
    if (n.paused) {
      var pc = cardShell('hold', 'Turns are paused', fmtTs(n.paused.ts));
      var pb = el('div', 'card-body', (n.paused.reason || 'paused') + (n.paused.by ? '\nby ' + n.paused.by : '') + (n.paused.outcome ? '\nthe turn ' + outcomeLabel(rawOutcome(n.paused.outcome)) + ' — ' + (n.paused.phase || '') + ' ' + typeWord(n.paused.type) + ' round ' + (n.paused.round || '') : '') + (n.paused.log_path ? '\nlog: ' + n.paused.log_path : ''));
      pc.appendChild(pb);
      var pr = el('div', 'row'); var rs = el('button', 'btn btn-primary', 'Resume'); rs.title = 'tagteam resume';
      rs.addEventListener('click', function () { act(rs, '/api/resume', {}); });
      var fill = el('div', 'actions-final'); fill.appendChild(rs); pr.appendChild(fill); pc.appendChild(pr);
      wrap.appendChild(pc); cards++;
    }

    // A turn whose OWNER is gone / a turn waiting with the watcher off / a watcher that stopped looking.
    // Phase 68b: these cards tell the turn bar's story (n.headline, derived server-side) — never their own.
    // The child-pid flag is false for `pid: null`, i.e. for the whole of every pre-check and the start
    // of every turn; only `liveness: 'lost'` (the owner is definitively gone) may offer Cancel turn.
    var hl = n.headline || {};
    if (n.inflight && n.inflight.liveness === 'lost') {
      var sc = cardShell('stale', hl.text || 'A turn was abandoned — the process running it is gone', fmtTs(n.inflight.started_at));
      // Phase 98: the runner is gone; its agent may not be. Each case names what the button will do.
      var lost = n.inflight.orphan, stopIt = lost === 'alive';
      sc.appendChild(el('div', 'card-body', (n.inflight.unreadable ? 'record' : inflightKind(n)) + ' · ' + n.inflight.stem + '\n' + (
        n.inflight.unreadable ? 'An agent may still be working (' + n.inflight.unreadable + '). Look for one before you clear the record: clearing stops nothing.'
        : stopIt ? 'Nothing is supervising this agent any more. The turn goes on by itself when it ends; you can also stop it.'
        : lost === 'unknown' ? 'It could not be checked whether an agent of this turn is still running, so the turn waits. Look for one before you clear the record: clearing stops nothing.'
        : 'No agent of this turn is left. The next turn normally replaces this record by itself; if it stays, clear it.')));
      var sr = el('div', 'row'); var cb = el('button', 'btn btn-danger', stopIt ? 'Stop the agent' : 'Clear the record'); cb.title = 'tagteam cancel-turn';
      var lostSlot = slotRef(n.inflight.owner_token, stopIt ? 'stop' : 'clear');
      cb.addEventListener('click', function () { act(cb, '/api/cancel-turn', lostSlot, { confirm: stopIt
        ? { title: 'Stop the leftover agent?', body: 'Pauses turns first, then stops the agent (identity-checked). Whatever it already did stays done.', labels: { ok: 'Stop the agent', cancel: 'Leave it', danger: true } }
        : { title: 'Clear the lost turn?', body: 'Removes the record only. No agent is stopped, and a turn that is certainly running is refused.', labels: { ok: 'Clear it', cancel: 'Leave it', danger: true } } }); });
      var sf = el('div', 'actions-final'); sf.appendChild(cb); sr.appendChild(sf); sc.appendChild(sr);
      wrap.appendChild(sc); cards++;
    } else if (hl.state === 'stalled' || hl.state === 'watcher-stale') {
      var zc = cardShell('stale', hl.text, (n.watcher && n.watcher.beat && n.watcher.beat.text) ? 'last look: ' + n.watcher.beat.text : '');
      zc.appendChild(el('div', 'card-body', 'The watcher process is still there but has stopped checking for turns, so nothing will be handed over. Open the watcher to see what it last did, then stop and start it.'));
      var zr = el('div', 'row'); var zf = el('div', 'actions-final');
      var zopen = el('button', 'btn btn-primary', 'Open the watcher'); zopen.title = 'the watcher drawer: what it is, when it last looked, what it did';
      zopen.addEventListener('click', function () { setDrawer(true); try { $('turn-bar').scrollIntoView({ block: 'start' }); } catch (e) { /* ignore */ } });
      zf.appendChild(zopen); zr.appendChild(zf); zc.appendChild(zr);
      wrap.appendChild(zc); cards++;
    } else if (hl.state === 'watcher-off') {
      // immediately, not after two minutes. The sentence says whether the turn was already delivered
      // to a terminal (then only the NEXT hand-off is blocked) — it is not re-derived here.
      var wc = cardShell('stale', hl.text, 'waiting ' + fmtAge(Math.round(hl.age_s || 0)));
      wc.appendChild(el('div', 'card-body', 'Start a watcher here and turns are run and handed over by themselves.'));
      var wr2 = el('div', 'row'); var wfin = el('div', 'actions-final');
      var wstart = el('button', 'btn btn-primary', 'Start the watcher');
      var wmode = (START && START.headless && START.headless.ok) ? 'headless' : 'notify';
      wstart.title = 'tagteam watch --mode ' + wmode + ' --pidfile';
      wstart.addEventListener('click', function () { act(wstart, '/api/watch/start', { mode: wmode }, { confirm: { title: 'Start the watcher?', body: watcherStartBody(wmode) } }); });
      wfin.appendChild(wstart); wr2.appendChild(wfin); wc.appendChild(wr2);
      wrap.appendChild(wc); cards++;
    }

    // First-run states
    if (!n.agents || !n.agents.lead) {
      var fc = cardShell('stale', 'No tagteam.yaml yet', '');
      var fb = el('div', 'hint'); fb.innerHTML = BASE ? 'Run <code>tagteam init</code> in the project (or <code>tagteam serve</code> there and use the Saloon setup).'
        : 'Set up the two agents in the <a href="/?theme=saloon">Saloon</a> (the Mayor walks you through it) or run <code>tagteam init</code>.';
      fc.appendChild(fb); wrap.appendChild(fc); cards++;
    }

    // the badge counts what NEEDS you; the Start card is an invitation
    $('needs-count').textContent = cards ? String(cards) : '';
    $('needs-count').classList.toggle('hot', cards > 0);
    $('needs-you').classList.toggle('hot', cards > 0 && (cs === 'escalated' || cs === 'needs-human'));
    $('needs-you').classList.toggle('quiet', !cards && !startCard);
    $('needs-empty').classList.toggle('hidden', cards > 0 || startCard);
    if (!cards && !startCard) {
      var eb = $('needs-empty-body');
      var who = n.owed && (n.owed.agent || n.owed.role);
      if (launchPending) eb.textContent = 'Starting ' + (n.launch.phase || '') + ' — ' + typeWord(n.launch.type) + ': ' + lead + ' is on it (' + fmtAge(n.launch.age_s) + ').';
      else if (n.inflight) eb.textContent = (n.inflight.agent || n.inflight.role) + ' is working — ' + inflightKind(n) + ' (' + fmtAge(n.inflight.age_s) + ').';
      else if (who) eb.textContent = 'Waiting on ' + who + ' — ' + st.phase + ', ' + typeWord(st.type) + ', round ' + st.round + ' (' + fmtAge(n.owed.age_s) + ').';
      // Phase 69: an intent WITH a command is an invitation (the board has it); only a reason nothing can start is shown
      else if (!st.phase) eb.textContent = (START && START.intent && !START.intent.command && START.intent.reason) ? START.intent.reason + '.' : 'Nothing in progress.';
      else if (st.status === 'done') eb.textContent = st.phase + ' (' + typeWord(st.type) + ') is ' + cycleWord(st.result || 'done') + '.';
      else eb.textContent = 'Nothing is waiting on anyone right now.';
      // Phase 69: point at the board — the count is the server's (START.ready_count)
      if (!launchPending && !n.inflight && !who && START && START.ready_count) {
        var go = el('button', 'link-btn', START.ready_count + ' phase' + (START.ready_count === 1 ? '' : 's') + ' ready on the Roadmap tab →');
        go.type = 'button';
        go.addEventListener('click', function () { showTab('roadmap'); });
        eb.appendChild(document.createTextNode(' '));   // inside the button, layout drops it
        eb.appendChild(go);
      }
    }
  }

  // ---------- Phase 69: Roadmap board ----------
  // Presents GET /api/roadmap. Grouping, readiness, dependencies and whether ANY Start may be offered
  // (`launch.available`, one board-wide guard) are all server-side; this slice derives none of them.
  // doneOpen / statusOpen: what the reader expanded survives every refresh (SSE, the live tick) —
  // the board is rebuilt, the reader's view is not (impl r1 review)
  var ROADMAP = { loaded: false, data: null, doneOpen: false, statusOpen: {} };
  var RM_TITLES = { in_progress: 'In progress', ready: 'Up next — ready', blocked: 'Up next — blocked', done: 'Done' };

  function loadRoadmap() {
    return getJSON('/api/roadmap').then(function (r) {
      if (!r.ok) { toast('err', 'Could not load the roadmap (' + r.status + ')'); return; }
      ROADMAP.loaded = true;
      renderRoadmap(r.body || {});
    });
  }

  function roadmapStart(btn, row) {
    var it = row.start;
    var lead = (NOW && NOW.agents && NOW.agents.lead) || 'the lead';
    // Phase 96: a start that failed is refused until the request says it is a retry
    var again = !!row.last_failed, data = { intent: it, ensure_watcher: true };
    if (again) data.retry = true;
    act(btn, '/api/start/launch', data, {
      confirm: { title: (again ? 'Try again: start ' : 'Start ') + it.phase + ' — ' + typeWord(it.type) + '?',
                 body: 'Turns the watcher on for this project (if it is off) and sends ' + lead + ' the command below as the first message of a chat. Only one start runs at a time.' },
      onDone: function (r) {
        var b = (r && r.body) || {};
        var cid = b.conversation_id || (b.existing && b.existing.conversation_id);
        if (cid) {
          LEAD.current = cid;
          try { localStorage.setItem('tagteam.cockpit.lead', cid); } catch (e) { /* ignore */ }
          loadLead(true);
        }
        loadRoadmap();
      }
    });
  }

  function renderRoadmapRow(group, r, launch) {
    var row = el('div', 'rm-row');
    row.dataset.slug = r.slug;
    row.dataset.group = group;
    var head = el('div', 'rm-head');
    head.appendChild(el('span', 'rm-num', r.number ? r.number : ''));
    head.appendChild(el('span', 'rm-name', r.name));
    row.appendChild(head);
    // a long status expands in place (its full text, not only a tooltip); a short one is one line
    var full = r.status || '';
    if (full.length > 90) {
      var sd = el('details', 'rm-status-full');
      sd.appendChild(el('summary', 'rm-status', full.slice(0, 88) + '…'));
      sd.appendChild(el('div', 'rm-status-text', full));
      sd.open = !!ROADMAP.statusOpen[r.slug];
      sd.addEventListener('toggle', function () { ROADMAP.statusOpen[r.slug] = sd.open; });
      row.appendChild(sd);
    } else {
      row.appendChild(el('div', 'rm-status', full));
    }
    // the phase in progress says where its cycle is (the payload's `current`, never derived)
    var cur = ROADMAP.data && ROADMAP.data.current;
    if (group === 'in_progress' && r.why === 'current' && cur) {
      row.appendChild(el('div', 'rm-cycle', typeWord(cur.type) + ' · round ' + (cur.round == null ? '?' : cur.round) + ' · ' + (cur.state || '?')));
    }
    var meta = [];
    if (r.depends_on && r.depends_on.length) meta.push('depends on: ' + r.depends_on.join(', '));
    if (group === 'blocked') meta.push('waits for: ' + r.unmet.join(', '));
    if (group === 'done' && r.done_by === 'run') meta.push('completed in this run — the roadmap still says: ' + r.status);
    if (group === 'in_progress' && r.why === 'declared') meta.push('the roadmap marks this in progress — change its status to start it again');
    if (group === 'in_progress' && r.why === 'approved') meta.push('implementation approved — awaiting merge');
    if (r.note) meta.push(r.note);
    if (meta.length) row.appendChild(el('div', 'rm-meta', meta.join(' · ')));
    if (r.last_failed) row.appendChild(el('div', 'inline-error', 'Last Start failed: ' + plainError(r.last_failed.error) + (r.last_failed.log_path ? '\nlog: ' + r.last_failed.log_path : '')));
    var it = r.start;
    if ((group === 'ready' || group === 'in_progress') && it) {
      var acts = el('div', 'rm-actions');
      if (it.command) {
        if (!launch.available) {
          acts.appendChild(el('span', 'muted small rm-guard', launch.reason));
        } else if (r.last_failed && !r.last_failed.can_retry) {
          acts.appendChild(el('span', 'muted small', 'The lead already got this command, so the page does not send it again. Look at the lead chat, then send it there if it is still needed.'));
        } else if (START && START.headless && START.headless.ok) {
          var sb = el('button', 'btn btn-small btn-primary rm-start', r.last_failed ? 'Try again' : it.type === 'impl' ? 'Start implementation' : 'Start');
          sb.type = 'button';
          sb.title = 'tagteam watch --mode headless --pidfile (if needed) + tagteam lead "' + it.command + '"';
          sb.addEventListener('click', function () { roadmapStart(sb, r); });
          acts.appendChild(sb);
        } else {
          acts.appendChild(el('span', 'muted small', 'This page cannot run turns for both agents yet — tell the lead yourself.'));
        }
        var cp = el('button', 'btn btn-small', 'Copy command');
        cp.type = 'button';
        cp.addEventListener('click', function () {
          try { navigator.clipboard.writeText(it.command); toast('ok', 'Copied.'); }
          catch (e) { toast('err', 'Clipboard unavailable — select the command and copy it.'); }
        });
        acts.appendChild(cp);
        acts.appendChild(el('code', 'rm-cmd', it.command));
      } else if (group === 'ready' && it.reason) {
        acts.appendChild(el('span', 'muted small', it.reason));
      }
      if (acts.children.length) row.appendChild(acts);
    }
    return row;
  }

  function renderRoadmap(p) {
    ROADMAP.data = p;
    var probs = $('roadmap-problems');
    probs.textContent = (p.problems || []).length ? ('docs/roadmap.md has problems — nothing can be started until they are fixed (tagteam roadmap check): ' + p.problems.join(' · ')) : '';
    probs.classList.toggle('hidden', !(p.problems || []).length);
    var warns = $('roadmap-warnings');
    warns.textContent = (p.warnings || []).join(' · ');
    warns.classList.toggle('hidden', !(p.warnings || []).length);
    var launch = p.launch || { available: false, reason: '' };
    var guard = $('roadmap-guard');
    guard.textContent = launch.available ? '' : ('No Start right now: ' + launch.reason);
    guard.classList.toggle('hidden', !!launch.available);
    var box = $('roadmap-groups');
    box.textContent = '';
    ['in_progress', 'ready', 'blocked', 'done'].forEach(function (g) {
      var rows = (p.groups && p.groups[g]) || [];
      var sec = g === 'done' ? el('details', 'rm-group') : el('section', 'rm-group');
      sec.dataset.group = g;
      if (g === 'done') {
        sec.open = ROADMAP.doneOpen;
        sec.addEventListener('toggle', function () { ROADMAP.doneOpen = sec.open; });
      }
      var title = RM_TITLES[g] + ' (' + rows.length + ')';
      sec.appendChild(g === 'done' ? el('summary', 'rm-title', title) : el('h4', 'rm-title', title));
      if (!rows.length) sec.appendChild(el('div', 'muted small', 'none'));
      rows.forEach(function (r) { sec.appendChild(renderRoadmapRow(g, r, launch)); });
      box.appendChild(sec);
    });
  }
  // ---------- end Phase 69 ----------

  // ---------- Phase 71: Rules tab ----------
  // What governs this project's runs, as /api/rules states it. This slice PRESENTS the payload:
  // which rows exist, what they say, and which saved value each scope holds are all server-side.
  // Enforced and advisory stay apart by heading, marker and wording (never colour alone).
  // `draft`: the unfinished free-text note. The tab re-renders on every refresh (SSE, the live tick,
  // after any write), so the text, focus and selection live here — never only in a replaced <input> —
  // and the draft is cleared only when ITS add succeeded (impl r1 review).
  var RULES = { data: null, stopScope: 'project', noteScope: 'project', loaded: false, draft: '' };

  function loadRules() {
    return getJSON('/api/rules').then(function (r) {
      if (!r.ok) { toast('err', 'Could not load the rules (' + r.status + ')'); return; }
      RULES.loaded = true;
      renderRules(r.body || {});
    });
  }

  function ordersAct(btn, body, title, detail, onOk) {
    return act(btn, '/api/orders', body, {
      confirm: { title: title, body: detail, labels: { ok: 'Save' } },
      onDone: function (r) { if (r && r.ok && onOk) onOk(); loadRules(); }
    });
  }

  function scopeToggle(current, onPick, caption) {
    var line = el('div', 'rules-scope-line');
    line.appendChild(el('span', null, caption));
    var box = el('div', 'rules-scope');
    box.setAttribute('role', 'group');
    [['project', 'Project'], ['run', 'This run']].forEach(function (s) {
      var b = el('button', null, s[1]);
      b.type = 'button';
      b.setAttribute('aria-pressed', current === s[0] ? 'true' : 'false');
      b.dataset.scope = s[0];
      b.addEventListener('click', function () { onPick(s[0]); });
      box.appendChild(b);
    });
    line.appendChild(box);
    return line;
  }

  function renderRuleRow(r) {
    var row = el('div', 'rule-row');
    row.dataset.key = r.key;
    var left = el('div');
    left.appendChild(el('div', 'r-label', r.label));
    left.appendChild(el('div', 'r-value' + (r.on === false ? ' off' : ''), r.value));
    var right = el('div');
    right.appendChild(el('div', 'r-text', r.text));
    var meta = 'Applies: ' + r.applies + ' · source: ' + r.source;
    if (r.change && r.change !== 'orders' && !(r.edits && r.edits.length)) meta += ' · to change: ' + r.change + ' in tagteam.yaml';
    right.appendChild(el('div', 'r-meta', meta));
    if (r.edits && r.edits.length) right.appendChild(renderEdits(r.edits));
    row.appendChild(left); row.appendChild(right);
    return row;
  }

  function renderStopEditor(p) {
    var box = $('rules-stop');
    box.textContent = '';
    var stop = p.stop || {};
    box.appendChild(el('div', 'r-now', stop.effective_text || ''));
    box.appendChild(scopeToggle(RULES.stopScope, function (s) { RULES.stopScope = s; renderStopEditor(RULES.data); }, 'Saved setting for:'));
    var saved = RULES.stopScope === 'run' ? stop.run : stop.project;    // the SAVED value of this scope, never the effective one
    var locked = RULES.stopScope === 'project' && p.project_orders_ok === false;
    var radio = el('div', 'rules-radio');
    radio.setAttribute('role', 'radiogroup');
    var opts = ((p.presets && p.presets.stop) || []).map(function (o) { return { value: o.value, label: o.label, rec: o.recommended }; });
    opts.push({ value: 'unset', label: 'Not set — inherit', rec: false });
    opts.forEach(function (o) {
      var lab = el('label');
      var inp = document.createElement('input');
      inp.type = 'radio'; inp.name = 'rules-stop-' + RULES.stopScope; inp.value = o.value;
      inp.checked = !locked && (saved == null ? 'unset' : saved) === o.value;
      inp.disabled = locked;
      inp.addEventListener('change', function () {
        var where = RULES.stopScope === 'run' ? 'this run' : 'the project';
        ordersAct(inp, { op: 'stop', value: o.value, run: RULES.stopScope === 'run' },
          'Set the stop order for ' + where,
          o.value === 'unset' ? ('Removes the stop order for ' + where + (RULES.stopScope === 'run' ? '. This run’s notes stay.' : '.'))
                              : o.label + ' — for ' + where + '.');
        renderStopEditor(RULES.data);                                     // back to the saved value until the write lands
      });
      lab.appendChild(inp);
      lab.appendChild(el('span', null, o.label));
      if (o.rec) lab.appendChild(el('span', 'rec', 'recommended'));
      radio.appendChild(lab);
    });
    box.appendChild(radio);
    if (locked) box.appendChild(el('div', 'rules-shadow', 'Project orders cannot be read or saved until ' + p.orders_file + ' is fixed or removed (see the warning above).'));
    if (RULES.stopScope === 'project' && stop.shadow_note) box.appendChild(el('div', 'rules-shadow', stop.shadow_note));
    if (stop.has_run_override) {
      var clear = el('button', 'link-btn', 'Clear this run’s overrides');
      clear.type = 'button';
      clear.addEventListener('click', function () {
        ordersAct(clear, { op: 'clear-run' }, 'Clear this run’s overrides',
          'Removes this run’s stop order AND its notes. Project orders are not touched.');
      });
      box.appendChild(clear);
    }
  }

  function renderAdvisory(p) {
    var list = $('rules-advisory');
    list.textContent = '';
    var notes = p.advisory || [];
    if (!notes.length) list.appendChild(el('div', 'muted small', 'No advisory notes.'));
    notes.forEach(function (n) {
      var row = el('div', 'rule-note');
      row.appendChild(el('span', 'n-scope', n.scope === 'run' ? 'this run' : 'project'));
      row.appendChild(el('span', 'n-text', '#' + n.id + ' ' + n.text));
      var rm = el('button', 'btn btn-small', 'Remove');
      rm.type = 'button';
      rm.addEventListener('click', function () {
        ordersAct(rm, { op: 'remove', id: n.id, run: n.scope === 'run' }, 'Remove note #' + n.id,
          '“' + n.text + '” (' + (n.scope === 'run' ? 'this run' : 'project') + ')');
      });
      row.appendChild(rm);
      list.appendChild(row);
    });
    var add = $('rules-add');
    var old = $('rules-free-text');                       // focus + selection survive the rebuild
    var keep = (old && document.activeElement === old)
      ? { start: old.selectionStart, end: old.selectionEnd } : null;
    add.textContent = '';
    add.appendChild(scopeToggle(RULES.noteScope, function (s) { RULES.noteScope = s; renderAdvisory(RULES.data); }, 'Add a note for:'));
    var where = RULES.noteScope === 'run' ? 'this run' : 'the project';
    var noteLocked = RULES.noteScope === 'project' && p.project_orders_ok === false;
    if (noteLocked) add.appendChild(el('div', 'rules-shadow', 'Project notes cannot be saved until ' + p.orders_file + ' is fixed or removed.'));
    var chips = el('div', 'rules-chips');
    ((p.presets && p.presets.advisory) || []).forEach(function (o) {
      var c = el('button', null, '+ ' + o.text + (o.recommended ? ' (recommended)' : ''));
      c.type = 'button';
      c.disabled = noteLocked;
      c.addEventListener('click', function () {
        ordersAct(c, { op: 'add', text: o.text, run: RULES.noteScope === 'run' }, 'Add an advisory note for ' + where, o.text);
      });
      chips.appendChild(c);
    });
    add.appendChild(chips);
    var form = el('form', 'rules-free');
    var input = document.createElement('input');
    input.type = 'text'; input.id = 'rules-free-text'; input.maxLength = p.text_max || 500;
    input.placeholder = 'Your own note for both agents…';
    input.value = RULES.draft;
    input.addEventListener('input', function () { RULES.draft = input.value; });
    var go = el('button', 'btn btn-small', 'Add');
    go.type = 'submit';
    input.disabled = go.disabled = noteLocked;
    form.appendChild(input); form.appendChild(go);
    form.addEventListener('submit', function (e) {
      if (e && e.preventDefault) e.preventDefault();
      var text = (input.value || '').trim();
      if (!text) return;
      ordersAct(go, { op: 'add', text: text, run: RULES.noteScope === 'run' }, 'Add an advisory note for ' + where, text,
        function () { if ((RULES.draft || '').trim() === text) RULES.draft = ''; });
    });
    add.appendChild(form);
    if (keep) {
      input.focus();
      try { input.setSelectionRange(keep.start, keep.end); } catch (e) { /* ignore */ }
    }
  }

  function renderRules(p) {
    RULES.data = p;
    var warn = $('rules-warnings');
    warn.textContent = (p.warnings || []).join(' · ');
    warn.classList.toggle('hidden', !(p.warnings || []).length);
    var stale = $('rules-stale');
    var sc = p.watcher_stale_config;
    stale.textContent = sc ? ('tagteam.yaml changed after the running watcher started (' + fmtTs(sc.started_at)
      + '). It still uses the settings it started with — restart it to apply the change. This page cannot see those settings.') : '';
    stale.classList.toggle('hidden', !sc);
    renderStopEditor(p);
    var rows = $('rules-enforced');
    if (typeof captureEditFocus === 'function') captureEditFocus();   // Phase 71b: a field being edited keeps focus
    rows.textContent = '';
    // the stop order is the editor above (its "Now:" line is the stop row's statement)
    (p.enforced || []).forEach(function (r) { if (r.key !== 'stop') rows.appendChild(renderRuleRow(r)); });
    if (typeof restoreEditFocus === 'function') restoreEditFocus();
    renderAdvisory(p);
    $('rules-last').textContent = p.last_decision ? ('Last approval: ' + p.last_decision) : '';
  }
  // ---------- end Phase 71 ----------

  // ---------- Phase 71b: safe tagteam.yaml edits on the Rules rows ----------
  // Each control shows the SAVED value the payload reports (never the effective one); a change
  // first fetches the server's preview (diff + what the engine will do + base) and the confirmed
  // write sends that base back, so a file changed in between is refused — and never retried.
  function renderEdits(edits) {
    var box = el('div', 'rule-edits');
    edits.forEach(function (e) {
      if (e.kind === 'bool') {
        // the saved state as words, the action on the button (a toggle labelled with its state reads two ways)
        var word = e.saved === true ? 'on' : (e.saved === false ? 'off' : (e.saved_state === 'invalid' ? 'invalid value' : 'not set'));
        var grp = el('span', 'rule-bool');
        grp.appendChild(el('span', 'r-saved', e.label + ' — saved: ' + word));
        // a SET value toggles; an absent or invalid one offers BOTH explicit choices, so a real
        // `false` can be persisted even when the enable would be refused (impl r1 review)
        var choices = e.saved_state === 'set' ? [!(e.saved === true)] : [true, false];
        choices.forEach(function (want) {
          var label = e.saved_state === 'set' ? (want ? 'Turn on' : 'Turn off') : (want ? 'Set on' : 'Set off');
          var b = el('button', 'btn btn-small rule-switch', label);
          b.type = 'button';
          b.dataset.key = e.key;
          b.dataset.value = String(want);
          b.addEventListener('click', function () { configEdit(b, e.key, want); });
          grp.appendChild(b);
        });
        box.appendChild(grp);
      } else {
        var f = el('form', 'rule-minutes');
        var inp = document.createElement('input');
        inp.type = 'number'; inp.min = '0'; inp.step = '1'; inp.dataset.key = e.key;
        // a pending edit outlives the tab's refreshes (SSE, the live tick); it ends at an
        // explicit boundary: a completed write, a refusal, or a no-op (impl r1 review)
        var pend = RULES_EDIT.pending[e.key];
        inp.value = pend != null ? pend : ((e.saved_state === 'set') ? String(e.saved) : '');
        inp.addEventListener('input', function () { RULES_EDIT.pending[e.key] = inp.value; });
        inp.placeholder = e.saved_state === 'invalid' ? 'invalid' : 'not set';
        var go = el('button', 'btn btn-small', 'Save');
        go.type = 'submit';
        f.appendChild(el('span', 'muted small', e.label)); f.appendChild(inp); f.appendChild(go);
        f.addEventListener('submit', function (ev) {
          if (ev && ev.preventDefault) ev.preventDefault();
          var n = Number(inp.value);
          if (inp.value === '' || !isFinite(n) || n < 0 || Math.floor(n) !== n) { toast('err', 'Minutes must be a whole number ≥ 0.'); return; }
          configEdit(go, e.key, n, function () { delete RULES_EDIT.pending[e.key]; });
        });
        box.appendChild(f);
      }
      if (e.not_in_effect) box.appendChild(el('div', 'rules-shadow', e.not_in_effect));
    });
    return box;
  }

  // pending minutes text per key, and which field had focus when the rows were rebuilt
  var RULES_EDIT = { pending: {}, focus: null };
  function captureEditFocus() {
    var a = document.activeElement;
    RULES_EDIT.focus = (a && a.closest && a.closest('.rule-minutes') && a.dataset) ? a.dataset.key : null;
  }
  function restoreEditFocus() {           // after the rebuilt rows are in the page (focus() on a detached node is a no-op)
    if (!RULES_EDIT.focus) return;
    var inp = document.querySelector('.rule-minutes input[data-key="' + RULES_EDIT.focus + '"]');
    if (inp) inp.focus();
  }

  function configEdit(btn, key, value, onSettled) {
    var settle = function () { if (onSettled) onSettled(); };
    return postJSON('/api/config/set', { key: key, value: value, preview: true }).then(function (r) {
      var b = r.body || {};
      if (!r.ok) { settle(); toast('err', b.message || ('Refused (' + r.status + ')')); loadRules(); return; }
      if (b.noop) { settle(); toast('ok', (b.message || '').split('\n')[0]); loadRules(); return; }
      var detail = 'engine after the change: ' + b.engine + ((b.notes && b.notes.length) ? ' · ' + b.notes.join(' · ') : '');
      confirmModal('Change tagteam.yaml — ' + key, detail, b.cli, function () {
        // exactly one write, bound to the previewed bytes; a refusal is reported, not retried
        act(btn, '/api/config/set', { key: key, value: value, expect: b.base }, { onDone: function () { settle(); loadRules(); } });
      }, { ok: 'Write tagteam.yaml', diff: b.diff });
    }).catch(function (e) { toast('err', 'Request failed: ' + e); });
  }
  // ---------- end Phase 71b ----------

  // ---------- Tabs ----------
  // Phase 69: tabs grouped by intent. Older saved names map to where their panel now lives.
  var TAB_ALIASES = { feed: 'history', diff: 'history', notes: 'now', lead: 'now' };
  function showTab(name) {
    name = TAB_ALIASES[name] || name;
    if (!$('tab-' + name)) name = 'now';
    document.querySelectorAll('.tab').forEach(function (t) { t.classList.toggle('active', t.dataset.tab === name); });
    document.querySelectorAll('.panel').forEach(function (p) { p.classList.toggle('active', p.id === 'panel-' + name); });
    if (name === 'usage' && !usageLoaded) loadUsage();
    if (name === 'usage') loadSessions();
    if (name === 'now' && !notesLoaded) loadNotes();
    if (name === 'rules' && !RULES.loaded) loadRules();
    if (name === 'roadmap') loadRoadmap();
    try { localStorage.setItem('tagteam.cockpit.tab', name); } catch (e) { /* ignore */ }
  }
  document.querySelectorAll('.tab').forEach(function (t) { t.addEventListener('click', function () { showTab(t.dataset.tab); }); });
  $('btn-rules-refresh').addEventListener('click', function () { loadRules(); });
  $('btn-roadmap-refresh').addEventListener('click', function () { loadRoadmap(); });
  // the diff still loads only when it is opened (it now sits under History)
  $('history-diff').addEventListener('toggle', function () { if ($('history-diff').open && !diffLoaded) loadDiff(); });
  function activeTab() { var t = document.querySelector('.tab.active'); return t ? t.dataset.tab : 'now'; }

  // ---------- Feed ----------
  var FEED_SEQ = 0, FEED_CYCLE = null;   // Phase 92: only the newest request's answer counts; whose entries are listed (null: nothing yet)
  // Phase 92: a new cycle starts with an empty list, whatever its requests do: under its name, and behind its
  // cards' links, another cycle's entries must never stand
  function clearFeed(cycle) {
    FEED_CYCLE = cycle; lastRoundsKey = null;
    $('feed-list').textContent = ''; $('feed-meta').textContent = '';
    $('feed-title').textContent = feedTitle();
    $('feed-empty').textContent = 'Reading the rounds…'; $('feed-empty').classList.remove('hidden');
  }
  function feedTitle() { var st = NOW.state || {}; return 'Rounds — ' + (CYCLE_ID ? st.phase + ', ' + typeWord(st.type) + ' — ' : '') + 'what each side said, newest first'; }
  function loadFeed() {
    if (!CYCLE_ID) { $('feed-list').innerHTML = ''; $('feed-empty').classList.remove('hidden'); $('feed-empty').textContent = 'No phase in progress.'; return Promise.resolve(); }
    var st = NOW.state;
    var requested = CYCLE_ID;
    var seq = ++FEED_SEQ, lost = null;
    var current = function () { return seq === FEED_SEQ && requested === CYCLE_ID; };
    // Phase 92: the reviewer lane's record. It does not wait for the briefs, and a request that failed is told as that.
    var record = getJSON('/api/rounds/' + encodeURIComponent(requested)).catch(function (e) { lost = e; return { ok: false }; }).then(function (r) {
      var rec = (r.ok && r.body && r.body.record) || null;
      if (current()) applyReview(requested, rec);
      var read = rec && (r.body.rounds.length || !REVIEW.warn);
      if (current() && !read) $('feed-empty').textContent = 'The rounds could not be read.';     // seen only while nothing is listed
      if (lost) throw lost;
      return read ? r : null;
    });
    return Promise.all([record, getJSON('/api/briefs?phase=' + encodeURIComponent(st.phase) + '&type=' + encodeURIComponent(st.type))]).then(function (rs) {
      if (!current()) return;
      if (!rs[0]) return;                 // not read: this cycle's list stays as it was
      $('feed-empty').textContent = 'No rounds yet for this phase.';
      var rounds = rs[0].body.rounds || [];
      var briefs = (rs[1].body && rs[1].body.briefs) || [];
      var items = [];
      rounds.forEach(function (r) {
        (r.entries || []).forEach(function (e, i) {
          var isRuling = /^\[ARBITER RULING by /.test(e.content || '');
          // Phase 38: gate entries — kind 'gate' (pass = neutral, bounce = warm).
          var isGate = e.role === 'gatekeeper' || e.action === 'GATE_PASS' || e.action === 'GATE_BOUNCE';
          var kind = isRuling ? 'ruling' : (isGate ? 'gate' + (e.action === 'GATE_BOUNCE' ? ' bounce' : ' pass') : e.role);
          items.push({ id: 'r' + r.round + '-' + i + '-' + e.ts, kind: kind, role: isRuling ? 'arbiter' : (isGate ? 'gatekeeper' : e.role), action: e.action, ts: e.ts, round: r.round, text: e.content || '', by: e.updated_by });
        });
        (r.rulings || []).forEach(function (e, i) {
          if (!(r.entries || []).some(function (x) { return x.ts === e.ts; })) items.push({ id: 'ru' + r.round + '-' + i, kind: 'ruling', role: 'arbiter', action: e.action, ts: e.ts, round: r.round, text: e.content || '' });
        });
        (r.interjections || []).forEach(function (n) {
          items.push({ id: 'i' + n.id, kind: 'interjection', role: 'note #' + n.id, action: n.retired_ts ? 'retired' : (n.delivered_role ? 'delivered → ' + n.delivered_role + ' r' + n.delivered_round : 'queued'), ts: n.ts, round: r.round, text: n.note, by: n.by });
        });
        if (!r.entries || !r.entries.length) {
          if (r.lead_text) items.push({ id: 'l' + r.round, kind: 'lead', role: 'lead', action: r.lead_action || 'SUBMIT_FOR_REVIEW', ts: '', round: r.round, text: r.lead_text });
          if (r.reviewer_text) items.push({ id: 'v' + r.round, kind: 'reviewer', role: 'reviewer', action: r.action || '', ts: '', round: r.round, text: r.reviewer_text });
        }
      });
      briefs.forEach(function (b) {
        items.push({ id: 'b' + b.id, kind: 'brief', role: 'brief #' + b.id, action: b.kind + ' a' + b.attempt + ' ' + b.status, ts: b.finished_at || b.ts, round: b.round, text: (b.reason || '') + (b.path ? '\n' + b.path : ''), by: b.provider });
      });
      items.sort(function (a, b) { return (b.ts || '').localeCompare(a.ts || '') || (b.round - a.round); });
      var key = items.map(function (i) { return i.id + '|' + i.action; }).join(';');
      $('feed-meta').textContent = rounds.length + ' round' + (rounds.length === 1 ? '' : 's') + ' · ' + items.length + ' entries';
      $('feed-title').textContent = feedTitle();
      if (key === lastRoundsKey) return;
      lastRoundsKey = key;
      var list = $('feed-list'); list.innerHTML = '';
      $('feed-empty').classList.toggle('hidden', items.length > 0);
      items.forEach(function (it) {
        var d = el('div', 'feed-item ' + it.kind); d.dataset.entry = it.id; d.tabIndex = -1;   // Phase 92: the reviewer lane links to an entry
        d.appendChild(el('span', 'dot'));
        var body = el('div');
        var line = el('div', 'feed-line');
        line.appendChild(el('span', 'tag role', it.role));
        if (it.action) line.appendChild(el('span', 'tag action', it.action));
        line.appendChild(el('span', 'tag', 'r' + it.round));
        if (it.by && it.by !== it.role) line.appendChild(el('span', 'muted', it.by));
        line.appendChild(el('span', 'ts', fmtTs(it.ts)));
        body.appendChild(line);
        var summary = el('div', 'feed-summary', firstLine(it.text, 200));
        body.appendChild(summary);
        var full = String(it.text || '').trim();
        if (full.length > firstLine(full, 200).length) {
          var more = el('button', 'link-btn', expandedFeed[it.id] ? 'less' : 'more');
          var fullEl = el('div', 'feed-full', full);
          if (!expandedFeed[it.id]) fullEl.classList.add('hidden');
          more.addEventListener('click', function () { expandedFeed[it.id] = !expandedFeed[it.id]; fullEl.classList.toggle('hidden', !expandedFeed[it.id]); more.textContent = expandedFeed[it.id] ? 'less' : 'more'; });
          body.appendChild(more); body.appendChild(fullEl);
        }
        d.appendChild(body); list.appendChild(d);
      });
    });
  }

  // ---------- Diff ----------
  function colorize(patch) {
    return String(patch || '').split('\n').map(function (l) {
      var cls = l.startsWith('+++') || l.startsWith('---') || l.startsWith('diff ') || l.startsWith('index ') ? 'l-meta'
        : l.startsWith('@@') ? 'l-hunk' : l.startsWith('+') ? 'l-add' : l.startsWith('-') ? 'l-del' : '';
      return cls ? '<span class="' + cls + '">' + esc(l) + '</span>' : esc(l);
    }).join('\n');
  }
  function loadDiff() {
    if (!CYCLE_ID) { $('diff-list').innerHTML = ''; $('diff-empty').classList.remove('hidden'); return Promise.resolve(); }
    $('diff-title').textContent = 'Loading scope diff…';
    return getJSON('/api/scope-diff/' + encodeURIComponent(CYCLE_ID)).then(function (r) {
      var b = r.body || {}; diffLoaded = true;
      var list = $('diff-list'); list.innerHTML = '';
      var banner = $('diff-banner');
      if (b.error) { banner.textContent = b.error; banner.classList.remove('hidden'); $('diff-title').textContent = 'Scope diff'; return; }
      $('diff-title').textContent = 'Scope diff — ' + (b.paths || []).length + ' path' + ((b.paths || []).length === 1 ? '' : 's') + ' since baseline ' + (b.diff_base || '').slice(0, 10);
      if (b.truncated) { banner.textContent = 'Diff capped: ' + (b.omitted_files ? b.omitted_files + ' file(s) omitted; ' : '') + 'patch text limited to ' + Math.round((b.max_bytes || 0) / 1024) + ' KB — see per-file markers, or run git diff locally.'; banner.classList.remove('hidden'); }
      else banner.classList.add('hidden');
      $('diff-empty').classList.toggle('hidden', (b.files || []).length > 0);
      (b.files || []).forEach(function (f) {
        var box = el('div', 'file');
        var head = el('div', 'file-head');
        head.appendChild(el('span', 'status', f.status + (f.binary ? ' · binary' : '')));
        head.appendChild(el('span', 'path', f.path));
        if (typeof f.additions === 'number') head.appendChild(el('span', 'adds', '+' + f.additions));
        if (typeof f.deletions === 'number') head.appendChild(el('span', 'dels', '−' + f.deletions));
        box.appendChild(head);
        var pre = el('pre'); pre.innerHTML = f.binary ? '<span class="l-meta">(binary file — not diffed)</span>' : (f.patch ? colorize(f.patch) : '<span class="l-meta">(no textual diff)</span>');
        if (!expandedFiles[f.path]) pre.classList.add('hidden');
        head.addEventListener('click', function () { expandedFiles[f.path] = !expandedFiles[f.path]; pre.classList.toggle('hidden', !expandedFiles[f.path]); });
        box.appendChild(pre);
        if (f.truncated) box.appendChild(el('div', 'trunc', 'patch truncated at the size cap'));
        list.appendChild(box);
      });
    });
  }
  $('btn-diff-refresh').addEventListener('click', function () { loadDiff(); });
  $('btn-diff-expand').addEventListener('click', function () {
    var anyHidden = Array.prototype.some.call(document.querySelectorAll('#diff-list .file pre'), function (p) { return p.classList.contains('hidden'); });
    document.querySelectorAll('#diff-list .file').forEach(function (box) {
      var path = box.querySelector('.path').textContent; expandedFiles[path] = anyHidden; box.querySelector('pre').classList.toggle('hidden', !anyHidden);
    });
    this.textContent = anyHidden ? 'Collapse all' : 'Expand all';
  });

  // ---------- Usage ----------
  function bucketTable(buckets) {
    var keys = Object.keys(buckets || {});
    if (!keys.length) return '<div class="hint" style="padding:8px 10px">no rows</div>';
    var h = '<table class="u"><tr><th>bucket</th><th>turns</th><th>ok</th><th>failed</th><th>in</th><th>out</th><th>cache r</th><th>cache w</th><th>mean</th></tr>';
    keys.forEach(function (k) {
      var b = buckets[k];
      h += '<tr><td>' + esc(k) + '</td><td>' + b.turns + '</td><td>' + b.ok + '</td><td>' + b.failed + '</td><td>' + fmtInt(b.input_tokens) + '</td><td>' + fmtInt(b.output_tokens) + '</td><td>' + fmtInt(b.cache_read_tokens) + '</td><td>' + fmtInt(b.cache_write_tokens) + '</td><td>' + (b.mean_duration_ms != null ? Math.round(b.mean_duration_ms / 1000) + 's' : '-') + '</td></tr>';
    });
    return h + '</table>';
  }
  function drawChurn(series) {
    var svg = $('churn'); svg.innerHTML = '';
    var W = 640, H = 220, padL = 46, padR = 12, padT = 10, padB = 24;
    var pts = (series || []).filter(function (s) { return typeof s.round === 'number'; });
    var byRole = {};
    pts.forEach(function (s) {
      var tot = (s.input || 0) + (s.output || 0);
      (byRole[s.role] = byRole[s.role] || []).push({ x: s.round, y: tot, s: s });
    });
    var maxR = Math.max(5, Math.max.apply(null, pts.map(function (p) { return p.round; }).concat([1])));
    var maxY = Math.max(1, Math.max.apply(null, pts.map(function (p) { return (p.input || 0) + (p.output || 0); }).concat([1])));
    var X = function (r) { return padL + (r - 1) / Math.max(1, maxR - 1) * (W - padL - padR); };
    var Y = function (v) { return H - padB - v / maxY * (H - padT - padB); };
    var ns = 'http://www.w3.org/2000/svg';
    function line(x1, y1, x2, y2, stroke, dash, w) { var l = document.createElementNS(ns, 'line'); l.setAttribute('x1', x1); l.setAttribute('y1', y1); l.setAttribute('x2', x2); l.setAttribute('y2', y2); l.setAttribute('stroke', stroke); l.setAttribute('stroke-width', w || 1); if (dash) l.setAttribute('stroke-dasharray', dash); svg.appendChild(l); }
    function text(x, y, t, anchor, fill) { var e = document.createElementNS(ns, 'text'); e.setAttribute('x', x); e.setAttribute('y', y); e.setAttribute('font-size', '10'); e.setAttribute('fill', fill || '#9aa4b1'); e.setAttribute('text-anchor', anchor || 'start'); e.setAttribute('font-family', 'ui-monospace, Menlo, monospace'); e.textContent = t; svg.appendChild(e); }
    line(padL, H - padB, W - padR, H - padB, '#2b333d'); line(padL, padT, padL, H - padB, '#2b333d');
    for (var r = 1; r <= maxR; r++) { if (maxR <= 12 || r % 2 === 1) text(X(r), H - 8, 'r' + r, 'middle'); }
    text(padL - 4, padT + 8, fmtInt(maxY), 'end'); text(padL - 4, H - padB, '0', 'end');
    // No threshold marker: auto-escalation is not a round number (it fires
    // after 10 consecutive stale rounds — unchanged re-submissions — whatever
    // the round), so nothing is drawn at a fixed x; the rule is stated in the
    // chart caption instead.
    var colors = { lead: '#5aa9ff', reviewer: '#c58af9', briefer: '#d29922' };
    Object.keys(byRole).forEach(function (role) {
      var arr = byRole[role].sort(function (a, b) { return a.x - b.x || 0; });
      var d = ''; arr.forEach(function (p, i) { d += (i ? 'L' : 'M') + X(p.x).toFixed(1) + ',' + Y(p.y).toFixed(1) + ' '; });
      var path = document.createElementNS(ns, 'path'); path.setAttribute('d', d); path.setAttribute('fill', 'none'); path.setAttribute('stroke', colors[role] || '#9aa4b1'); path.setAttribute('stroke-width', '2'); svg.appendChild(path);
      arr.forEach(function (p) { var c = document.createElementNS(ns, 'circle'); c.setAttribute('cx', X(p.x)); c.setAttribute('cy', Y(p.y)); c.setAttribute('r', p.s.status === 'ok' ? 3 : 4); c.setAttribute('fill', p.s.status === 'ok' ? (colors[role] || '#9aa4b1') : '#f85149'); var t = document.createElementNS(ns, 'title'); t.textContent = role + ' r' + p.x + ': ' + fmtInt(p.y) + ' tokens (' + p.s.status + ')'; c.appendChild(t); svg.appendChild(c); });
    });
    if (!pts.length) text(W / 2, H / 2, 'no turns yet', 'middle');
  }
  function loadUsage() {
    var st = (NOW && NOW.state) || {};
    var q = st.phase ? '?phase=' + encodeURIComponent(st.phase) + '&type=' + encodeURIComponent(st.type) : '';
    return Promise.all([getJSON('/api/usage' + q), getJSON('/api/usage')]).then(function (rs) {
      usageLoaded = true;
      var cur = rs[0].body || {}, all = rs[1].body || {};
      var lims = all.rate_limits || [];
      var rl = $('rate-line');
      if (!lims.length) rl.innerHTML = '<span class="k">Subscription window:</span> n/a — no rate-limit signal recorded yet (Claude headless turns report it; Codex has no equivalent).';
      else rl.innerHTML = lims.map(function (l) {
        var when = l.resets_at ? new Date(l.resets_at) : null;
        var resets = when && !isNaN(when.getTime()) ? when.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) + (l.resets_in_s != null ? ' (in ' + fmtAge(l.resets_in_s) + ')' : '') : '?';
        return '<span class="k">' + esc(l.provider) + ' ' + esc(String(l.kind).replace('_', ' ')) + ' window:</span> <b>' + esc(l.status || '?') + '</b>, resets ' + esc(resets) + ' <span class="muted">· seen ' + esc(fmtTs(l.ts)) + '</span>';
      }).join('<br>');
      drawChurn(cur.series || []);
      $('usage-role').innerHTML = bucketTable(all.by_role);
      $('usage-cycle').innerHTML = bucketTable(all.by_cycle);
      $('usage-agent').innerHTML = bucketTable(all.by_agent);
      $('usage-empty').classList.toggle('hidden', !!(all.totals && all.totals.turns));
    });
  }
  $('btn-usage-refresh').addEventListener('click', function () { loadUsage(); });

  // ---------- Phase 82: Sessions panel (text nodes only) ----------
  // `GET /api/sessions`: what the agents' own logs say. A value the log does not give is
  // `null` in the payload and "unknown" here, never 0; a partial log's counts read "at least".
  var SESS = { busy: false, data: null, open: {} };
  function sessNum(v) {
    if (typeof v !== 'number') return '?';
    if (v < 10000) return v.toLocaleString();
    var k = v < 999950;
    return (k ? v / 1000 : v / 1e6).toFixed(1).replace(/\.0$/, '') + (k ? 'k' : 'M');
  }
  function sessTime(ts) {      // the clock today, the day too otherwise; the browser's zone
    var d = new Date(ts || NaN);
    if (isNaN(d.getTime())) return 'unknown';
    var clock = { hour: 'numeric', minute: '2-digit' };
    if (d.toDateString() === new Date().toDateString()) return d.toLocaleTimeString(undefined, clock);
    return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  }
  function sessPlural(n, word) { return sessNum(n) + ' ' + word + (n === 1 ? '' : 's'); }
  function sessCounts(used) {  // {name: n} → "name n, name n", most used first
    return Object.keys(used).sort(function (a, b) { return used[b] - used[a] || (a < b ? -1 : 1); })
      .map(function (k) { return k + ' ' + sessNum(used[k]); }).join(', ');
  }
  function sessTokens(t, provider) {
    if (provider === 'codex') return sessNum(t.input + t.cache_read) + ' in (' + sessNum(t.cache_read) + ' cached), ' + sessNum(t.output) + ' out';
    return sessNum(t.input) + ' in, ' + sessNum(t.output) + ' out, ' + sessNum(t.cache_read) + ' cache read, ' + sessNum(t.cache_write) + ' cache write';
  }
  function sessLimit(l) {
    var m = l.window_minutes;
    var name = m === 300 ? '5-hour' : m === 10080 ? 'weekly' : !m ? (l.name || 'limit') : m % 60 ? m + '-minute' : (m / 60) + '-hour';
    var text = name + ' ' + (l.used_percent == null ? 'use unknown' : Math.round(l.used_percent) + '% used');
    if (!l.resets_at) return text;
    // the figure is as old as the log: after the reset it no longer describes the window
    return text + (new Date(l.resets_at) < new Date() ? ' before its reset at ' : ', resets ') + sessTime(l.resets_at);
  }
  function sessFold(key, cls, title) {   // a disclosure whose open state outlives a refresh
    var d = el('details', cls); d.dataset.key = key; d.open = !!SESS.open[key];
    d.appendChild(el('summary', null, title));
    return d;
  }
  function sessDetail(s, key) {
    var box = el('div', 'sess-detail'), least = s.partial ? 'at least ' : '';
    function row(name, text, cls) {
      var r = el('div', 'sess-row' + (cls ? ' ' + cls : '')), v = el('div', 'sess-v', text);
      r.dataset.row = name.toLowerCase(); r.appendChild(el('div', 'sess-k', name)); r.appendChild(v); box.appendChild(r);
      return v;
    }
    if (s.partial) {
      box.appendChild(el('div', 'sess-partial', 'Partial log: only the first ' + Math.round(s.partial.bytes_read / 1048576) + ' of '
        + Math.round(s.partial.bytes_total / 1048576) + ' MB was read. Counts are "at least"; the latest values are unknown.'));
    }
    var c = s.context, v;
    if (!c) row('Context', 'unknown', 'main');
    else {
      v = row('Context', c.tokens.toLocaleString() + (c.window ? ' of ' + c.window.toLocaleString() : ' tokens') + (c.percent != null ? ' (' + Math.round(c.percent) + '%)' : ''), 'main');
      if (c.percent != null) {
        var bar = el('div', 'sess-bar'), fill = el('span');
        bar.setAttribute('role', 'meter'); bar.setAttribute('aria-label', 'context used');
        bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100'); bar.setAttribute('aria-valuenow', String(Math.min(100, c.percent)));
        fill.style.width = Math.min(100, c.percent) + '%';
        bar.appendChild(fill); v.appendChild(bar);
      } else v.appendChild(el('div', 'sess-why', 'window size not in the log'));
    }
    if (s.compactions) row('Compactions', least + sessNum(s.compactions));
    row('Tokens', s.totals ? least + sessPlural(s.totals.requests, 'request') + ' · ' + sessTokens(s.totals, s.provider)
                           : 'unknown: no token counts in ' + (s.partial ? 'the part that was read' : 'this log'));
    row('Models', s.models ? least + sessCounts(Object.keys(s.models).reduce(function (o, m) { o[m] = s.models[m].requests; return o; }, {})) : 'unknown');
    if (s.limits && s.limits.length) row('Limits', s.limits.map(sessLimit).join('; '));
    else if (s.provider === 'codex') row('Limits', 'unknown');
    var none = s.partial ? 'none called in the part that was read' : 'none called';
    var k = s.skills;
    if (k) {
      var called = Object.keys(k.used).length;
      v = row('Skills', (k.available ? sessNum(k.available.length) + ' available' : 'available unknown') + ' · '
        + (called ? least + called + ' called (' + sessCounts(k.used) + ')' : none));
      if (k.never_used && k.never_used.length) {
        var f = sessFold(key + '/skills', 'sess-fold', sessNum(k.never_used.length) + ' not called in this session');
        f.appendChild(el('div', 'sess-names', k.never_used.join(', '))); v.appendChild(f);
      }
    } else if (s.provider === 'claude') row('Skills', 'unknown');
    var a = s.subagents;
    if (a) {
      v = row('Subagents', Object.keys(a.used).length ? least + sessCounts(a.used) : none);
      // a subagent's log is its own file: it can be cut while the main log is whole, and the other way round
      if (a.totals) v.appendChild(el('div', 'sess-why', (a.partial ? 'at least ' : '') + sessTokens(a.totals, 'claude') + ', apart from the main thread'));
    } else if (s.provider === 'claude') row('Subagents', 'unknown');
    var notes = (s.notes || []).slice();
    if (s.unparsed_lines) notes.push(sessPlural(s.unparsed_lines, 'line') + ' could not be read');
    if (notes.length) {
      var n = sessFold(key + '/notes', 'sess-fold', sessPlural(notes.length, 'note') + ' from the reader');
      notes.forEach(function (t) { n.appendChild(el('div', 'sess-names', t)); });
      box.appendChild(n);
    }
    return box;
  }
  function sessId(s) { return (s.session_id || 'unknown').slice(0, 8); }
  function sessCard(a) {
    var card = el('section', 'sess-card'); card.dataset.provider = a.provider;
    var h = el('h4', null, a.provider + (a.role ? ' · ' + a.role : ''));
    if (a.role) h.title = 'the role tagteam.yaml gives this agent; a log does not say which role a session ran as';
    card.appendChild(h);
    var list = a.sessions || [], agentNotes = a.notes || [];
    function keyOf(s) { return a.provider + '/' + (s.session_id || s.started_at || 'unknown'); }
    if (!list.length) {
      card.appendChild(el('div', 'sess-none', 'No session log found for this project.'));
      card.appendChild(el('div', 'sess-why', 'Looked in ' + a.looked_in));
    } else {
      var s = list[0], head = el('div', 'sess-head', sessId(s) + (s.headless ? ' · headless' : '') + ' · active ' + sessTime(s.last_activity_at));
      head.title = s.session_id || '';
      card.appendChild(head); card.appendChild(sessDetail(s, keyOf(s)));
    }
    agentNotes.forEach(function (t) { card.appendChild(el('div', 'sess-why', t)); });
    if (list.length > 1) {
      var more = sessFold(a.provider + '/earlier', 'sess-fold sess-earlier', sessPlural(list.length - 1, 'earlier session'));
      list.slice(1).forEach(function (e) {
        var least = e.partial ? 'at least ' : '';
        var f = sessFold(keyOf(e), 'sess-fold sess-old', sessId(e) + (e.headless ? ' · headless' : '') + ' · active ' + sessTime(e.last_activity_at)
          + ' · context ' + (e.context ? sessNum(e.context.tokens) : 'unknown') + ' · ' + (e.totals ? least + sessPlural(e.totals.requests, 'request') : 'requests unknown'));
        f.appendChild(sessDetail(e, keyOf(e))); more.appendChild(f);
      });
      card.appendChild(more);
    }
    return card;
  }
  function renderSessions(data) {
    var box = $('sessions-cards'), focused = null;
    box.querySelectorAll('details[data-key]').forEach(function (d) {
      SESS.open[d.dataset.key] = d.open;
      if (d.firstChild === document.activeElement) focused = d.dataset.key;
    });
    var cards = data.agents.map(sessCard);     // built first: if one throws, the page keeps what it shows
    box.textContent = '';
    cards.forEach(function (c) { box.appendChild(c); });
    if (focused) box.querySelectorAll('details[data-key]').forEach(function (d) { if (d.dataset.key === focused) d.firstChild.focus({ preventScroll: true }); });
    $('sessions-read').textContent = 'read ' + sessTime(data.read_at);
  }
  function loadSessions() {
    if (SESS.busy) return Promise.resolve();   // one read at a time; a pass that arrives meanwhile is dropped
    SESS.busy = true;
    var err = $('sessions-error');
    return getJSON('/api/sessions').then(function (r) {
      if (!r.ok) throw new Error((r.body && r.body.error) || 'status ' + r.status);
      renderSessions(r.body);
      SESS.data = r.body;
      err.classList.add('hidden');
    }).catch(function (e) {
      err.textContent = 'Could not read the session logs (' + ((e && e.message) || e) + ').'
        + (SESS.data ? ' Showing what was read at ' + sessTime(SESS.data.read_at) + '.' : '');
      err.classList.remove('hidden');
      if (!SESS.data) $('sessions-cards').textContent = '';
    }).then(function () { SESS.busy = false; });
  }
  function refreshSessions() { if (activeTab() === 'usage') loadSessions(); }
  $('btn-sessions-refresh').addEventListener('click', function () { loadSessions(); });
  // ---------- end Phase 82 ----------

  // ---------- Phase 94: since you last looked (text nodes only) ----------
  // `GET /api/since`: first where every cycle's record stands, then what lies past this browser's
  // mark. The mark is a line number per rounds file, never a time, and only "Got it" moves it, only
  // for what the page showed and only forward. `view` is what is shown, `fresh` the latest answer:
  // they differ while Details is open, because a list does not change under its reader.
  var SINCE = { busy: false, again: false, gen: 0, open: false, view: null, fresh: null, base: null, first: '', failed: '', built: null, texts: {} };
  var SINCE_PHASES = 20;       // as in cockpit_api.SINCE_MAX_PHASES
  function sinceKey() { return 'tagteam.cockpit.seen:' + (NOW && NOW.project_dir); }
  function readMark() {        // {ok: mark} | {none: 'new' | 'lost' | 'off'}
    var raw, m;
    try { raw = window.localStorage.getItem(sinceKey()); } catch (e) { return { none: 'off' }; }
    if (raw == null) return { none: 'new' };
    try { m = JSON.parse(raw); } catch (e) { return { none: 'lost' }; }
    var sound = m && typeof m.at === 'string' && !isNaN(new Date(m.at).getTime()) && m.cycles && typeof m.cycles === 'object' && !Array.isArray(m.cycles)
      && Object.keys(m.cycles).every(function (id) {
        var c = m.cycles[id];
        return Array.isArray(c) && c.length === 2 && (c[0] === null || typeof c[0] === 'string') && Number.isInteger(c[1]) && c[1] >= 0;
      });
    return sound ? { ok: m } : { none: 'lost' };
  }
  function writeMark(cycles) {
    var m = { at: new Date().toISOString(), cycles: cycles };
    try { window.localStorage.setItem(sinceKey(), JSON.stringify(m)); } catch (e) { return null; }
    return m;
  }
  function seenLine(mark, c) { var s = Object.prototype.hasOwnProperty.call(mark.cycles, c.id) ? mark.cycles[c.id] : null; return s && s[0] === c.born ? s[1] : 0; }
  function phaseOf(id) { return id.replace(/_(plan|impl)$/, ''); }

  function loadSince() {
    if (!NOW || !NOW.project_dir) return;
    if (SINCE.busy) { SINCE.again = true; return; }
    SINCE.busy = true; SINCE.again = false;
    var gen = SINCE.gen;       // a press on Got it, here or in another tab, makes this answer old
    getJSON('/api/since').then(function (r) {
      if (!r.ok) throw new Error('since ' + r.status);
      if (gen !== SINCE.gen) return;
      var held = readMark(), mark = held.ok;
      if (!mark) {
        var cycles = {};
        r.body.cycles.forEach(function (c) { cycles[c.id] = [c.born, c.lines]; });
        mark = held.none === 'off' ? null : writeMark(cycles);
        SINCE.first = mark ? held.none : 'off';
        SINCE.base = mark;
        return { at: null, phases: [], total: 0, problems: r.body.problems };
      }
      SINCE.base = mark;
      var order = [], ask = Object.create(null);     // a phase may be called "constructor"
      r.body.cycles.forEach(function (c) {         // newest first
        var line = seenLine(mark, c), phase = phaseOf(c.id);
        if (c.last <= line && c.damaged <= line) return;
        if (!ask[phase]) { ask[phase] = []; order.push(phase); }
        ask[phase].push({ id: c.id, born: c.born, line: line });
      });
      var view = { at: mark.at, phases: [], total: order.length, problems: r.body.problems };
      if (!order.length) return view;
      var wanted = [];
      order.slice(0, SINCE_PHASES).forEach(function (p) { wanted = wanted.concat(ask[p]); });
      return askNews(wanted, 3).then(function (phases) { view.phases = phases; return view; });
    }).then(function (view) {
      if (!view || gen !== SINCE.gen) { SINCE.again = true; return; }
      SINCE.failed = ''; SINCE.fresh = view;
      if (view.phases.length) SINCE.first = '';
      if (!SINCE.open) SINCE.view = view;
    }).catch(function () {
      if (gen !== SINCE.gen) SINCE.again = true; else SINCE.failed = 'refresh';
    }).then(function () {
      SINCE.busy = false;
      renderSince();
      if (SINCE.again) loadSince();
    });
  }
  // A file can be started over between the index and this answer. Then a line number of the old file
  // means nothing in the new one: drop the answer and ask for that cycle from its start.
  function askNews(wanted, tries) {
    return getJSON('/api/since?cycles=' + encodeURIComponent(wanted.map(function (w) { return w.id + ':' + w.line; }).join('/'))).then(function (r) {
      if (!r.ok) throw new Error('since ' + r.status);
      var asked = {}, replaced = false;
      wanted.forEach(function (w) { asked[w.id] = w; });
      r.body.phases.forEach(function (p) {
        p.cycles.forEach(function (c) { var w = asked[c.id]; if (w.line && w.born !== c.born) { w.line = 0; replaced = true; } });
      });
      if (!replaced) return r.body.phases;
      if (tries <= 1) throw new Error('since: the records keep changing');
      return askNews(wanted, tries - 1);
    });
  }

  function sinceItems(view) {  // the reviewer's entries of a view, by an id that is the same in every answer
    var out = {};
    ((view && view.phases) || []).forEach(function (p) { p.cycles.forEach(function (c) { c.events.forEach(function (e) { if (e.kind !== 'ruling') out[c.id + '|' + e.id] = true; }); }); });
    return out;
  }
  function phaseLine(p) { return p.phase + ': ' + [p.text].concat(p.problems).filter(Boolean).join(' · '); }
  function sinceText(v) {
    var tail = [];
    if (v && v.problems.length) tail.push(v.problems.length + (v.problems.length === 1 ? ' record' : ' records') + ' could not be read');
    if (SINCE.failed) tail.push(SINCE.failed === 'save' ? 'this browser could not save that' : 'could not refresh');
    var main;
    if (!v) return SINCE.failed ? 'The review records could not be read. The next refresh tries again.' : 'Loading…';
    if (v.phases.length) main = 'Since ' + sessTime(v.at) + ' · ' + phaseLine(v.phases[0]);
    else if (SINCE.first === 'off') main = 'This browser does not keep what you have seen, so new reviews cannot be listed here.';
    else if (SINCE.first) main = (SINCE.first === 'lost' ? 'Your place in the records was lost. ' : '') + 'Reviews from now on are listed here.';
    else main = (v.problems.length ? 'Nothing new in the other records since ' : 'Nothing new since ') + sessTime(v.at);
    return [main].concat(tail).join(' · ');
  }
  function putText(node, text) { if (node.textContent !== text) node.textContent = text; }
  function renderSince() {
    var v = SINCE.view, news = !!(v && v.phases.length), more = news ? v.total - 1 : 0, line = sinceText(v);
    putText($('since-line'), line); $('since-line').title = line;
    $('since-line').classList.toggle('muted', !news);
    putText($('since-more'), more ? '+ ' + more + ' more phase' + (more === 1 ? '' : 's') : '');
    $('since-got').classList.toggle('away', !news);
    $('since-details').classList.toggle('away', !news && !(v && v.problems.length) && !SINCE.open);
    putText($('since-details'), SINCE.open ? 'Close' : 'Details');
    $('since-details').setAttribute('aria-expanded', String(SINCE.open));
    $('since-box').classList.toggle('hidden', !SINCE.open);
    var shown = sinceItems(v), newer = SINCE.open ? Object.keys(sinceItems(SINCE.fresh)).filter(function (k) { return !shown[k]; }).length : 0;
    putText($('since-newer'), newer ? newer + ' newer' : ''); $('since-newer').classList.toggle('hidden', !newer);
    if (SINCE.open && SINCE.built !== v) buildSince(v);
    if (!SINCE.open && SINCE.built) { SINCE.built = null; $('since-list').textContent = ''; }
    // said once per change, without the clock; emptied when cleared (taking text away is not spoken),
    // so that the same outcome recorded again is said again
    putText($('since-said'), news ? v.phases.map(phaseLine).join('. ') : '');
  }
  function buildSince(v) {
    var list = $('since-list'); list.textContent = ''; SINCE.built = v;
    if (!v) return;
    v.phases.forEach(function (p) {
      list.appendChild(el('h3', 'since-phase', p.phase));
      p.problems.forEach(function (t) { list.appendChild(el('div', 'muted', t)); });
      p.cycles.forEach(function (c) { c.events.forEach(function (e) { list.appendChild(sinceItem(c, e)); }); });
    });
    var left = v.total - v.phases.length;
    if (left > 0) list.appendChild(el('div', 'since-left muted', left + ' more phase' + (left === 1 ? '' : 's') + ' not listed yet. Got it brings up the next ones.'));
    if (v.problems.length) list.appendChild(el('div', 'since-bad muted', 'Could not be read: ' + v.problems.join(', ')));
  }
  function sinceItem(c, e) {
    var box = el('div'), btn = el('button', 'since-item'), full = el('div', 'since-full hidden'), word = eventWord(e, c.id).word;
    if (e.action && word === 'Review recorded') word = e.action;       // an action this page does not know keeps its name
    btn.type = 'button'; btn.setAttribute('aria-expanded', 'false');
    btn.appendChild(el('b', null, word));
    var asked = e.answered_by === 'ruling' ? 'you ruled on it' : e.answered_by ? 'you answered' : e.state === 'open' ? 'waiting for you' : e.state === 'unknown' ? 'answer not found' : '';
    btn.appendChild(document.createTextNode(' · ' + (c.type === 'plan' ? 'Plan' : 'Implementation') + ' · Round ' + e.round + ' · ' + eventMeta(e) + (asked ? ' · ' + asked : '')));
    btn.appendChild(el('span', 'since-first', e.first));
    btn.addEventListener('click', function () {
      var open = full.classList.toggle('hidden') === false;
      btn.setAttribute('aria-expanded', String(open));
      if (open) fillSince(full, c.id, e.id);
    });
    box.appendChild(btn); box.appendChild(full);
    return box;
  }
  function fillSince(full, cycle, id) {
    var key = cycle + '|' + id;
    if (SINCE.texts[key] != null) { putText(full, SINCE.texts[key]); return; }
    if (full.dataset.busy) return;
    full.dataset.busy = '1'; full.textContent = 'Loading…';
    getJSON('/api/rounds/' + encodeURIComponent(cycle)).then(function (r) {
      var found = null;
      ((r.ok && r.body.record && r.body.record.reviews) || []).forEach(function (v) { v.events.forEach(function (e) { if (e.id === id) found = e.text; }); });
      if (found == null) throw new Error('not in the record');
      SINCE.texts[key] = found; full.textContent = found;
    }).catch(function () {
      full.textContent = 'The full text could not be read. ';
      var again = el('button', 'link-btn', 'Try again'); again.type = 'button';
      again.addEventListener('click', function () { fillSince(full, cycle, id); });
      full.appendChild(again);
    }).then(function () { delete full.dataset.busy; });
  }
  function setSince(open) {
    SINCE.open = open;
    if (!open && SINCE.fresh) SINCE.view = SINCE.fresh;
    renderSince(); fitLanes();
  }
  $('since-details').addEventListener('click', function () { setSince(!SINCE.open); });
  $('since-newer').addEventListener('click', function () { SINCE.view = SINCE.fresh; renderSince(); $('since-details').focus(); });
  $('since-got').addEventListener('click', function () {
    var v = SINCE.view; if (!v || !v.phases.length) return;
    var held = readMark().ok || SINCE.base, cycles = {};     // read again: another tab may be further
    Object.keys(held.cycles).forEach(function (id) { cycles[id] = held.cycles[id]; });
    v.phases.forEach(function (p) { p.cycles.forEach(function (c) { cycles[c.id] = [c.born, Math.max(c.through, seenLine(held, c))]; }); });
    var mark = writeMark(cycles);
    if (!mark) { SINCE.failed = 'save'; renderSince(); return; }
    SINCE.gen++; SINCE.base = mark; SINCE.view = SINCE.fresh = null; SINCE.failed = '';
    setSince(false); $('since').focus();
    loadSince();
  });
  window.addEventListener('storage', function (e) { if (e.key === null || e.key === sinceKey()) { SINCE.gen++; loadSince(); } });
  // ---------- end Phase 94 ----------

  // ---------- Notes ----------
  function loadNotes() {
    var st = (NOW && NOW.state) || {};
    var q = st.phase ? '?phase=' + encodeURIComponent(st.phase) + '&type=' + encodeURIComponent(st.type) : '';
    return getJSON('/api/interjections' + q).then(function (r) {
      notesLoaded = true;
      var rows = (r.body && r.body.interjections) || [];
      var list = $('notes-list'); list.innerHTML = '';
      $('notes-empty').classList.toggle('hidden', rows.length > 0);
      rows.slice().reverse().forEach(function (n) {
        var d = el('div', 'note ' + n.status);
        var left = el('div');
        var meta = el('div', 'meta');
        meta.appendChild(el('span', 'st', n.status === 'delivered' ? 'delivered → ' + n.delivered_role + ' r' + n.delivered_round : n.status));
        meta.appendChild(document.createTextNode(' #' + n.id + ' · ' + (n.by || '') + ' → ' + (n.target_role || 'next turn') + ' · ' + (n.phase ? n.phase + '/' + n.type + ' r' + n.round : 'next cycle') + ' · ' + fmtTs(n.ts)));
        left.appendChild(meta); left.appendChild(el('div', 'text', n.note));
        d.appendChild(left);
        var right = el('div');
        if (n.status === 'pending') {
          var rb = el('button', 'btn btn-small', 'Retire'); rb.title = 'tagteam interject --retire ' + n.id;
          rb.addEventListener('click', function () { act(rb, '/api/interject/retire', { id: n.id }); });
          right.appendChild(rb);
        }
        d.appendChild(right); list.appendChild(d);
      });
    });
  }
  $('note-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var ta = $('note-text'); var note = ta.value.trim();
    if (!note) { ta.focus(); return; }
    act($('btn-interject'), '/api/interject', { note: note, to: $('note-to').value }, { onDone: function (r) { if (r && r.ok) ta.value = ''; } });
  });

  // ---------- Refresh orchestration ----------
  var refreshing = false, refreshQueued = false;
  function refreshAll(reason) {
    if (refreshing) { refreshQueued = true; return; }
    refreshing = true;
    getJSON('/api/now').then(function (r) {
      if (!r.ok) throw new Error('now ' + r.status);
      var n = r.body;
      var st = n.state || {}; var cs = n.cycle && n.cycle.state;
      var p = Promise.resolve();
      if ((cs === 'escalated' || cs === 'needs-human') && st.phase) {
        p = getJSON('/api/brief/current?phase=' + encodeURIComponent(st.phase) + '&type=' + encodeURIComponent(st.type)).then(function (b) { briefCurrent = b.body; });
      } else briefCurrent = null;
      return p.then(function () { return getJSON('/api/start').then(function (sr) { START = sr.ok ? sr.body : null; }).catch(function () { START = null; }); }).then(function () {
        renderNow(n);
        var t = activeTab();
        // Phase 45: the lead lane is always visible — its chat refreshes on every pass
        var ps = [loadFeed(), loadActivity(), loadLead(false)];
        ps.push(loadJobs());                            // Phase 72: the Jobs strip (file-only, cheap)
        if (t === 'now' || notesLoaded) ps.push(loadNotes());
        if (t === 'usage' && usageLoaded) ps.push(loadUsage());
        loadSince();                                    // Phase 94: not in `ps` either
        refreshSessions();                              // Phase 82: not in `ps`, so a slow log delays nothing else
        if (t === 'rules' && RULES.loaded) ps.push(loadRules());
        if (t === 'history' && $('history-diff').open && diffLoaded && reason !== 'tick') ps.push(loadDiff());
        if (t === 'roadmap' && ROADMAP.loaded) ps.push(loadRoadmap());
        return Promise.all(ps);
      });
    }).catch(function (e) {
      console.error('[cockpit] refresh failed', e);
      if (connMode === 'live') setConn('disconnected');
    }).then(function () {
      refreshing = false;
      if (refreshQueued) { refreshQueued = false; refreshAll('queued'); }
    });
  }

  // ---------- Phase 72: Jobs strip ----------
  // Background jobs (`tagteam job`): no model, not a turn — this slice never reads or
  // says anything about who has the ball. The server derives each job's `shown` state
  // (running | starting | lost | unknown | a terminal status) from its runner lock; the
  // page only presents it. The strip is absent while there are no jobs.
  var JOBS = { list: [], open: null, fetchedAt: 0 };
  var JOB_MARK = { succeeded: '✓ green', failed: '✗ failed', 'timed-out': 'timed out', cancelled: 'cancelled',
                   error: 'error', running: 'running', starting: 'starting', lost: 'runner lost', unknown: 'running?' };
  var JOB_TONE = { succeeded: 'ok', failed: 'warn', 'timed-out': 'warn', error: 'warn', lost: 'warn',
                   running: 'running', starting: 'running', unknown: 'running' };
  var JOB_LIVE = { running: true, starting: true, unknown: true };
  function jobAge(j) { return (j.age_s || 0) + Math.floor((Date.now() - JOBS.fetchedAt) / 1000); }
  function jobChipText(j) {
    var mark = JOB_MARK[j.shown] || String(j.shown || '?');
    return j.kind + ' · ' + j.label + ' · ' + (JOB_LIVE[j.shown] ? mark + ' ' + fmtAge(jobAge(j)) : mark);
  }
  function loadJobs() {
    return getJSON('/api/jobs').then(function (r) {
      if (!r.ok) return;
      JOBS.list = (r.body && r.body.jobs) || [];
      JOBS.fetchedAt = Date.now();
      renderJobs();
    });
  }
  function renderJobs() {
    var chips = $('jobs-chips');
    $('jobs-strip').classList.toggle('hidden', !JOBS.list.length);
    var seen = {};
    JOBS.list.forEach(function (j, i) {                 // keyed patch: one chip per job id, newest first
      seen[j.id] = true;
      var c = chips.querySelector('[data-job="' + j.id + '"]');
      if (!c) {
        c = el('button', 'check-chip job-chip'); c.type = 'button'; c.dataset.job = j.id;
        c.addEventListener('click', function () { JOBS.open = JOBS.open === this.dataset.job ? null : this.dataset.job; renderJobs(); });
      }
      if (chips.children[i] !== c) chips.insertBefore(c, chips.children[i] || null);
      c.className = 'check-chip job-chip' + (JOB_TONE[j.shown] ? ' ' + JOB_TONE[j.shown] : '') + (JOBS.open === j.id ? ' open' : '');
      c.textContent = jobChipText(j);
      c.title = j.summary || j.id;
      c.setAttribute('aria-expanded', JOBS.open === j.id ? 'true' : 'false');
    });
    Array.prototype.slice.call(chips.children).forEach(function (c) { if (!seen[c.dataset.job]) chips.removeChild(c); });
    if (JOBS.open && !seen[JOBS.open]) JOBS.open = null;
    renderJobDetail();
  }
  function tickJobs() {
    JOBS.list.forEach(function (j) {
      if (!JOB_LIVE[j.shown]) return;
      var c = $('jobs-chips').querySelector('[data-job="' + j.id + '"]');
      if (c) c.textContent = jobChipText(j);
    });
  }
  function renderJobDetail() {
    var d = $('jobs-detail'), j = null;
    JOBS.list.forEach(function (x) { if (x.id === JOBS.open) j = x; });
    d.classList.toggle('hidden', !j);
    d.textContent = '';
    if (!j) return;
    var head = el('div', 'jd-head');
    head.appendChild(el('span', 'jd-title', j.kind + ' · ' + j.label + ' — ' + (JOB_MARK[j.shown] || j.shown)));
    head.appendChild(el('span', 'jd-id', j.id));
    d.appendChild(head);
    var note = j.summary || '';
    if (j.shown === 'lost') note = 'The runner is gone — nothing will finish this job. Cancel records it as cancelled (runner lost).';
    else if (j.shown === 'unknown') note = 'The runner lock cannot be checked, so the job is not treated as dead.' + (note ? ' Last: ' + note : '');
    if (note) d.appendChild(el('p', 'jd-summary', note));
    ((j.result && j.result.failing) || []).forEach(function (f) {
      var row = el('div', 'jd-fail', '✗ ' + f.name + ' ');
      if (f.url && /^https:\/\//.test(f.url)) { var a = el('a', null, 'open ↗'); a.href = f.url; a.target = '_blank'; a.rel = 'noopener'; row.appendChild(a); }
      d.appendChild(row);
    });
    var lines = (j.result && j.result.log_tail && j.result.log_tail.length) ? j.result.log_tail : (j.log || []);
    if (lines.length) d.appendChild(el('pre', 'jd-log', lines.join('\n')));
    if (j.delivery) d.appendChild(el('p', 'jd-meta', 'delivery: notify ' + j.delivery.notify + ', interjection ' + j.delivery.interjection));
    else if (!JOB_LIVE[j.shown] && j.shown !== 'lost') d.appendChild(el('p', 'jd-meta', 'delivery: not recorded'));
    if (j.cancellable) {
      var lost = j.shown === 'lost';
      var b = el('button', 'btn small', lost ? 'Clear (cancel)' : 'Cancel job'); b.type = 'button'; b.id = 'job-cancel';
      b.addEventListener('click', function () {
        act(b, '/api/jobs/cancel', { id: j.id }, { confirm: {
          title: 'Cancel ' + j.kind + ' · ' + j.label + '?',
          body: lost ? 'Its runner is gone; this records the job as cancelled. Nothing is killed and nothing is notified.'
                     : 'The runner stops at its next poll (within one interval). Nothing is killed.',
          labels: { ok: 'Cancel the job', cancel: 'Keep it', danger: true } } });
      });
      d.appendChild(b);
    }
  }
  // ---------- end Phase 72

  // ---------- Phase 43: Cycle region + Activity log (text nodes only — the page holds the POST token) ----------
  // One outcome vocabulary for the strip, the lanes, the rows and the cards —
  // in the arbiter's words (the keys are the API's; the values are on screen).
  var OUTCOME_LABEL = { running: 'working', finished: 'done', cancelled: 'cancelled', failed: 'failed', timed_out: 'timed out', process_gone: 'process disappeared', orphaned: 'no result recorded' };
  var OUTCOME_BAD = { cancelled: true, failed: true, timed_out: true, process_gone: true, orphaned: true };
  function outcomeLabel(s) { return OUTCOME_LABEL[s] || String(s || '?'); }
  function rawOutcome(raw) {   // engine outcome strings (pause marker, errors) → vocabulary key
    return ({ ok: 'finished', timeout: 'timed_out', nonzero_exit: 'failed', no_round: 'failed', spawn_failed: 'failed', cancelled: 'cancelled', running: 'running' })[raw] || 'failed';
  }
  function isRunning(it) { return it && (it.status === 'running' || it.status === 'process_gone'); }
  // the words for the things that run: turn · chat · pre-check · review lens · brief
  function typeWord(t) { return t === 'impl' ? 'implementation' : t === 'plan' ? 'plan' : String(t || ''); }
  function cycleWord(s) { return ({ 'in-progress': 'in progress', 'needs-human': 'question for you', escalated: 'escalated to you', approved: 'approved', aborted: 'aborted' })[s] || String(s || ''); }
  function roleWord(role) { return role === 'lead' ? 'lead' : role === 'reviewer' ? 'reviewer' : role === 'gatekeeper' ? 'pre-check' : String(role || ''); }
  function agentName(it) {   // the agent's name for a row/turn, falling back to the configured name for its role
    if (it.agent && it.agent !== 'gate' && it.agent !== 'panel' && it.agent !== 'briefer') return it.agent;
    var a = (NOW && NOW.agents) || {};
    return it.role === 'lead' ? (a.lead || '') : it.role === 'reviewer' ? (a.reviewer || '') : '';
  }
  function kindLabel(it) {
    if (!it) return '';
    var r = (it.round != null) ? ' · round ' + it.round : '';
    switch (it.kind) {
      case 'cycle': return (it.type ? typeWord(it.type) + ' ' : '') + (it.role === 'reviewer' ? 'review' : 'turn') + r;
      case 'conversation': return 'chat' + (it.ref && it.ref.turn != null ? ' #' + it.ref.turn : '');
      case 'gate': return 'pre-check' + r;
      case 'panel': return 'review panel' + r;
      case 'panel_lens': return 'review lens' + (it.detail ? ' (' + it.detail + ')' : '') + r;
      case 'briefer': return 'decision brief' + r;
      case 'launch': return 'start';
      default: return (it.kind || 'turn') + r;
    }
  }
  function inflightKind(n) {
    var k = (n && n.turn_kind) || 'cycle'; var inf = (n && n.inflight) || {};
    if (k === 'cycle') return (inf.role === 'reviewer' ? 'review' : 'turn') + (inf.round != null ? ', round ' + inf.round : '');
    if (k === 'conversation') return 'chat';
    if (k === 'panel') return 'review lens';
    if (k === 'briefer') return 'decision brief';
    if (k === 'gate') return 'pre-check';
    return k;
  }
  function agoText(ts) {
    if (!ts) return '';
    var d = new Date(ts); if (isNaN(d.getTime())) return '';
    return fmtAge(Math.round((Date.now() - d.getTime()) / 1000)) + ' ago';
  }
  function lastTurnText(lt) {
    var machine = lt.kind === 'gate' || lt.kind === 'panel' || lt.kind === 'briefer' || lt.kind === 'launch';
    var who = machine ? '' : (agentName(lt) || roleWord(lt.role) || '');
    return 'last: ' + (who ? who + '\'s ' : '') + kindLabel(lt) + ' — ' + outcomeLabel(lt.status) + (lt.ended_at ? ', ' + agoText(lt.ended_at) : '');
  }
  // engine error strings that reach the page → what happened, in plain words
  function plainError(e) {
    var s = String(e || 'unknown');
    s = s.replace(/\bby web:([\w.@-]+)/, 'by you (web:$1)');
    if (/slot busy/i.test(s)) return 'the lead was already working on something else at that moment — try again now';
    if (/orphaned/i.test(s)) return 'the process that started it went away before it finished';
    if (/spawn|not found|No such file/i.test(s)) return 'the agent\'s command could not be started (' + s + ')';
    return s;
  }

  // Shared EventSource registry: one connection per resource, any number
  // of named consumers (the Lead panel and an Activity row both read a
  // conversation stream; the running Activity row reads a turn-log stream).
  var STREAMS = {};   // key -> {es, path, handlers: {type: {name: fn}}, buffer: [{type, data}]}
  var STREAM_BUFFER_MAX = 5000;
  function stream(key, path) {
    var s = STREAMS[key];
    if (s) return s;
    if (!window.EventSource) return null;
    var es; try { es = new EventSource(url(path)); } catch (e) { return null; }
    s = STREAMS[key] = { es: es, path: path, handlers: {}, buffer: [] };
    ['line', 'end'].forEach(function (t) {
      es.addEventListener(t, function (ev) {
        var d; try { d = JSON.parse(ev.data); } catch (e) { return; }
        // buffered so a consumer that joins after the replay still gets it
        s.buffer.push({ type: t, data: d }); if (s.buffer.length > STREAM_BUFFER_MAX) s.buffer.shift();
        var hs = s.handlers[t] || {};
        Object.keys(hs).forEach(function (name) { try { hs[name](d); } catch (e2) { console.error('[cockpit] stream handler', name, e2); } });
      });
    });
    es.addEventListener('error', function () { /* EventSource reconnects with Last-Event-ID */ });
    return s;
  }
  function onStream(key, path, name, handlers) {
    var s = stream(key, path); if (!s) return null;
    var fresh = Object.keys(handlers).filter(function (t) { return !(s.handlers[t] && s.handlers[t][name]); });
    Object.keys(handlers).forEach(function (t) { (s.handlers[t] = s.handlers[t] || {})[name] = handlers[t]; });
    // late joiner: replay what this stream already delivered
    s.buffer.forEach(function (b) { if (fresh.indexOf(b.type) >= 0) { try { handlers[b.type](b.data); } catch (e) { /* ignore */ } } });
    return s;
  }
  function offStream(key, name) {
    var s = STREAMS[key]; if (!s) return;
    var left = 0;
    Object.keys(s.handlers).forEach(function (t) { delete s.handlers[t][name]; left += Object.keys(s.handlers[t]).length; });
    if (!left) { try { s.es.close(); } catch (e) { /* ignore */ } delete STREAMS[key]; }
  }
  function closeStream(key) { var s = STREAMS[key]; if (!s) return; try { s.es.close(); } catch (e) { /* ignore */ } delete STREAMS[key]; }

  // ---- Phase 45: the lanes — headers, state, token (the arbiter's words) ----
  function renderLanes(n) {
    var st = n.state || {};
    var launch = n.launch || null; var pending = !!(launch && launch.status === 'pending');
    var lead = (n.agents && n.agents.lead) || 'lead', rev = (n.agents && n.agents.reviewer) || 'reviewer';
    $('lane-lead-name').textContent = lead + ' — lead';
    $('lane-reviewer-name').textContent = rev + ' — reviewer';
    var owedRole = n.owed && n.owed.role;
    var cs = n.cycle && n.cycle.state;
    // Phase 68b: the lane whose role the headline is about says the headline (one story, told once,
    // server-side); the other lane stays quiet. Owner liveness — never the child-pid flag — decides `gone`.
    var hl = n.headline || {};
    function laneText(role) {
      // Phase 92: the turn bar tells the story and the cards tell the review; here only what is wrong
      if (role === 'reviewer') return hl.role === role && (hl.state === 'stalled' || hl.state === 'turn-lost') ? hl.text + (hl.age_s != null ? ' · ' + fmtAge(Math.round(hl.age_s)) : '') : '';
      if (hl.role === role && hl.text) return hl.text + (hl.age_s != null ? ' · ' + fmtAge(Math.round(hl.age_s)) : '');
      if (pending && role === 'lead') return 'starting · ' + fmtAge(launch.age_s);
      if (cs === 'escalated' || cs === 'needs-human') return 'waiting on you';
      if (st.status === 'done' && st.phase) return (st.phase + ' — ' + typeWord(st.type) + ' ' + cycleWord(st.result || 'done'));
      return 'waiting';
    }
    ['lead', 'reviewer'].forEach(function (role) {
      var lane = $('lane-' + role);
      var mine = hl.role === role;
      lane.classList.toggle('on-turn', owedRole === role || (pending && role === 'lead'));
      lane.classList.toggle('running', mine && hl.state === 'working');
      lane.classList.toggle('gone', mine && hl.state === 'turn-lost');
      lane.classList.toggle('trouble', mine && (hl.tone === 'danger' || hl.tone === 'attention') && hl.state !== 'turn-lost');
      $('lane-' + role + '-state').textContent = laneText(role);
    });
    var tok = $('lane-token');
    var side = owedRole || (pending ? 'lead' : ((cs === 'escalated' || cs === 'needs-human') ? 'you' : 'none'));
    tok.className = 'token ' + side;
    tok.title = side === 'you' ? 'waiting on you (arbiter)' : side === 'none' ? 'nobody\'s turn right now' : 'waiting on the ' + side;
  }
  // Fitts / hierarchy: the chat's composer and both streams share the first
  // viewport — the lanes block takes the space below the Needs-you banner
  // (min 360px) and the timelines scroll inside their lane; the tabs sit
  // below the fold. Recomputed on resize and after every render (the banner
  // changes height).
  function fitLanes() {
    var lanes = $('lanes'); if (!lanes) return;
    if (window.innerWidth <= 1000) { lanes.style.height = ''; return; }   // stacked: natural height
    var top = lanes.getBoundingClientRect().top + (window.scrollY || 0);
    var h = (window.innerHeight || 800) - top - 14;
    lanes.style.height = Math.max(360, Math.round(h)) + 'px';
  }
  function renderLaneAges() {
    if (!NOW) return;
    renderLanes(NOW);
    [ACT, RLANE, LLANE, CHECKS].forEach(function (store) {
      Object.keys(store.rows).forEach(function (id) {
        var rec = store.rows[id];
        if (isRunning(rec.item) && rec.item.age_s != null) { rec.item.age_s += 1; setActStatus(rec); }
      });
    });
    if (LEAD.posting || LEAD.sending) renderLeadGate();
  }

  // ---- keyed row stores: rows keyed by item id, patched in place, never wiped ----
  // ACT   — the flat "all activity" list on the Rounds tab (Phase 43): running first, then newest first
  // RLANE — the reviewer lane: the reviewer's turns / pre-checks / lenses, ascending in time (newest at the foot)
  // LLANE — the lead lane's cycle-turn cards, ascending, merged in time with the chat messages
  function makeStore(name, containerId, ascending) { return { name: name, containerId: containerId, ascending: ascending, rows: {}, count: 0 }; }
  var ACT = makeStore('act', 'activity', false);
  var RLANE = makeStore('rlane', 'reviewer-timeline', true);
  var LLANE = makeStore('llane', 'lead-timeline', true);
  var CHECKS = makeStore('checks', 'checks-log', true);   // Phase 68b: pre-checks and panels, out of the reviewer's lane
  var VERDICT_WORD = { APPROVE: 'approved', REQUEST_CHANGES: 'changes requested', ESCALATE: 'escalated', NEED_HUMAN: 'question for you', GATE_PASS: 'passed', GATE_BOUNCE: 'bounced' };
  var LANE_CYCLE = null;          // the cycle the reviewer lane is scoped to
  var SHOW_LAST_SESSION = false;  // reveal rows from other cycles ("Show last session")
  function cycleKey(it) { return (it && it.phase && it.type) ? it.phase + '_' + it.type : null; }
  function cycleLabel(it) { return (it && it.phase) ? it.phase + ' · ' + (it.type || '') : 'another cycle'; }
  function setLaneCycle(cycle) {
    if (cycle === LANE_CYCLE) return;
    LANE_CYCLE = cycle; SHOW_LAST_SESSION = false;
    resetReview(cycle);
  }
  function applyLaneScope(rec) {
    var other = cycleKey(rec.item) !== LANE_CYCLE;
    rec.row.classList.toggle('other-cycle', other);
    rec.row.classList.toggle('hidden', other && !SHOW_LAST_SESSION);
    if (rec.cycleEl) { rec.cycleEl.textContent = other ? cycleLabel(rec.item) : ''; rec.cycleEl.classList.toggle('hidden', !other); }
    return other;
  }
  function renderReviewerLaneScope() {
    var other = 0, current = 0;
    Object.keys(RLANE.rows).forEach(function (id) { if (applyLaneScope(RLANE.rows[id])) other++; else current++; });
    // Phase 68b: the lead lane is scoped exactly like the reviewer's (it showed turns of long-finished
    // cycles under the current cycle's header) — one "last session" switch for both
    var leadOther = 0;
    Object.keys(LLANE.rows).forEach(function (id) { if (applyLaneScope(LLANE.rows[id])) leadOther++; });
    [['btn-reviewer-last', other], ['btn-lead-last', leadOther]].forEach(function (pair) {
      var b = $(pair[0]); if (!b) return;
      b.classList.toggle('hidden', !pair[1]);
      b.textContent = SHOW_LAST_SESSION ? 'Hide last session' : 'Show last session';
      b.setAttribute && b.setAttribute('aria-pressed', SHOW_LAST_SESSION ? 'true' : 'false');
    });
    var empty = $('reviewer-empty');
    var parts = LANE_CYCLE ? LANE_CYCLE.match(/^(.*)_(plan|impl)$/) : null;
    // Phase 92: "No reviews yet" is a claim about the record, so it needs a whole one
    var read = !LANE_CYCLE || (REVIEW.rec && !REVIEW.warn);
    empty.textContent = !read ? 'Reading the review record…' : parts ? 'No reviews yet for ' + parts[1] + ' · ' + parts[2] + '.' : 'No reviews yet.';
    empty.classList.toggle('hidden', current > 0 || !!REVIEW.warn || !!(REVIEW.rec && REVIEW.rec.reviews.length) || (SHOW_LAST_SESSION && other > 0));
    return { current: current, other: other };
  }
  // ---- Phase 68b: the checks strip — this cycle's pre-checks / panels as chips; a chip opens its log ----
  var CHECK_OPEN = null;          // the item id whose log is open under the strip
  function checkChipText(it) {
    var v = verdictFor(it);
    var word = isRunning(it) ? 'running' : (v ? v.word : outcomeLabel(it.status));
    var dur = isRunning(it) ? fmtAge(it.age_s) : (it.duration_ms != null ? fmtAge(Math.round(it.duration_ms / 1000)) : '');
    return kindLabel(it).replace(' · round ', ' r') + ' — ' + word + (dur ? ' · ' + dur : '');
  }
  function renderChecks() {
    var strip = $('lane-checks'), chips = $('checks-chips');
    if (!strip || !chips) return;
    var ids = Object.keys(CHECKS.rows).filter(function (id) { return cycleKey(CHECKS.rows[id].item) === LANE_CYCLE; });
    ids.sort(function (a, b) { return ascSortKey(CHECKS.rows[a].item.started_at, a) < ascSortKey(CHECKS.rows[b].item.started_at, b) ? -1 : 1; });
    while (chips.firstChild) chips.removeChild(chips.firstChild);
    if (CHECK_OPEN && ids.indexOf(CHECK_OPEN) < 0) {            // the cycle moved on: its open run is folded, not just hidden
      if (CHECKS.rows[CHECK_OPEN]) foldBlock(CHECKS.rows[CHECK_OPEN], false);
      CHECK_OPEN = null;
    }
    // belt and braces: no unselected check may hold a stream (a late upsert, a cycle change)
    Object.keys(CHECKS.rows).forEach(function (id) { var r = CHECKS.rows[id]; if (id !== CHECK_OPEN && !r.folded) foldBlock(r, false); });
    ids.forEach(function (id) {
      var rec = CHECKS.rows[id], it = rec.item, v = verdictFor(it);
      var chip = el('button', 'check-chip' + (isRunning(it) ? ' running' : (v ? ' ' + v.cls : '')) + (CHECK_OPEN === id ? ' open' : ''), checkChipText(it));
      chip.type = 'button'; chip.dataset.id = id; chip.title = isRunning(it) && it.kind === 'gate' ? 'its log is written when it ends' : 'show this run\'s log';
      chip.setAttribute && chip.setAttribute('aria-expanded', CHECK_OPEN === id ? 'true' : 'false');
      chip.addEventListener('click', function () { toggleCheck(id); });
      chips.appendChild(chip);
    });
    Object.keys(CHECKS.rows).forEach(function (id) { CHECKS.rows[id].row.classList.toggle('hidden', id !== CHECK_OPEN); });
    strip.classList.toggle('hidden', !ids.length);
    $('checks-log').classList.toggle('hidden', !CHECK_OPEN);
  }
  function toggleCheck(id) {
    var was = CHECK_OPEN; CHECK_OPEN = (was === id) ? null : id;
    if (was && CHECKS.rows[was]) foldBlock(CHECKS.rows[was], false);         // closing, or switching to another run
    if (CHECK_OPEN && CHECKS.rows[CHECK_OPEN]) { CHECKS.rows[CHECK_OPEN].userClosed = false; openBlock(CHECKS.rows[CHECK_OPEN], false); }
    renderChecks();
  }
  function toggleLastSession() { SHOW_LAST_SESSION = !SHOW_LAST_SESSION; return renderReviewerLaneScope(); }
  // Phase 68b: a lane holds ITS AGENT's turns only. Pre-checks and panels are the machinery's, not
  // the reviewer's — under codex's name a BOUNCED read as codex's verdict — so they go to the checks strip.
  function inReviewerLane(it) { return it.role === 'reviewer' && it.kind === 'cycle'; }
  function inChecks(it) { return it.kind === 'gate' || it.kind === 'panel' || it.kind === 'panel_lens'; }
  function inLeadLane(it) { return it.role === 'lead' && it.kind === 'cycle'; }
  function actSortKey(it) { return (isRunning(it) ? '1' : '0') + '|' + String(it.started_at || '') + '|' + String(it.id || ''); }
  function ascSortKey(ts, id) { return String(ts || '') + '|' + String(id || ''); }
  function storeSortKey(store, it) { return store.ascending ? ascSortKey(it.started_at, it.id) : actSortKey(it); }
  function loadActivity() {
    return getJSON('/api/activity').then(function (r) {
      if (!r.ok) return;
      var b = r.body || {}; var items = b.items || [];
      ACT.read = true; ACT.truncated = !!b.truncated;
      var seen = {};
      ACT.count = items.length;
      items.forEach(function (it) {
        seen[it.id] = true;
        upsertRow(ACT, it);
        if (inReviewerLane(it)) upsertRow(RLANE, it);
        if (inLeadLane(it)) upsertRow(LLANE, it);
        if (inChecks(it)) upsertRow(CHECKS, it);
      });
      // A running row whose record vanished (marker gone, nothing recorded)
      // is not "running" any more and not "finished" either — say so.
      // (All of its rows: the lists share one item, so they are found before any of them is changed.)
      var gone = [];
      [ACT, RLANE, LLANE, CHECKS].forEach(function (store) {
        Object.keys(store.rows).forEach(function (id) { var rec = store.rows[id]; if (!seen[id] && isRunning(rec.item) && !rec.lost) gone.push(rec); });
      });
      gone.forEach(function (rec) {
        rec.lost = true;
        if (isRunning(rec.item)) { rec.item.status = 'orphaned'; rec.item.detail = (rec.item.detail ? rec.item.detail + ' · ' : '') + 'the process went away without recording a result'; }
        patchActRow(rec);              // its stream ends by itself once the log is drained
      });
      var list = $('activity');
      $('activity-empty').classList.toggle('hidden', !!list.firstChild);
      $('activity-more').classList.toggle('hidden', !b.truncated);
      $('activity-meta').textContent = items.length ? (items.length + ' turn' + (items.length === 1 ? '' : 's') + (b.truncated ? ' (newest ' + b.limit + ')' : '')) : '';
      renderReviews(); refreshVerdicts();      // Phase 92: which attempts a round has, and whose the decision is
      applyLeadPolicy();
      restick($('reviewer-timeline')); restick($('lead-timeline'));
      renderChecks();
      renderLeadEmpty();
    }).catch(function (e) { console.error('[cockpit] activity failed', e); });
  }
  // the test harness / Phase 43 name: the flat list
  function upsertActivity(it, list) { return upsertRow(ACT, it); }
  function upsertRow(store, it) {
    var rec = store.rows[it.id];
    var list = $(store.containerId);
    if (!rec) {
      rec = store.rows[it.id] = { store: store, item: it, lines: [], cursor: null, streamKey: null, opened: false, folded: true, gen: 0 };
      buildActRow(rec);
      insertRow(store, rec);
    } else {
      rec.item = it;
      patchActRow(rec);
      // Whenever the ordering-relevant part of the item changed (running →
      // terminal, terminal → running, a corrected timestamp) the row moves to
      // its place — moved, not rebuilt: its lines and its stream stay with it.
      // A finished row keeps its stream OPEN (the record can land before the
      // log's last lines are drained); the stream closes on its own `end`.
      if (rec.row.dataset.key !== storeSortKey(store, it)) insertRow(store, rec);
    }
    // a running turn streams by itself in a lane / the flat list; a CHECK streams only while its chip is
    // selected — otherwise a refresh reopened a closed running check and it kept filling hidden DOM
    // (Phase 92: nor in the reviewer's lane, where a log opens only when asked)
    if (isRunning(it) && (store === RLANE ? !rec.folded : store !== CHECKS || it.id === CHECK_OPEN)) openBlock(rec, true);
    return rec;
  }
  function insertKeyed(list, row, key, ascending) {
    // keep the reader at the foot of a timeline that was at the foot
    var stick = ascending && list.id !== 'reviewer-timeline' && (list.scrollTop + list.clientHeight >= list.scrollHeight - 40);
    row.dataset.key = key;
    var kids = list.children, before = null;
    for (var i = 0; i < kids.length; i++) {
      var k = kids[i];
      if (k === row) continue;
      var kk = k.dataset.key || '';
      if (ascending ? (kk > key) : (kk < key)) { before = k; break; }
    }
    if (before) list.insertBefore(row, before); else list.appendChild(row);
    if (stick) list.scrollTop = list.scrollHeight;
  }
  function insertRow(store, rec) {
    var put = function () { insertKeyed(store === RLANE ? turnHost(rec.item) : $(store.containerId), rec.row, storeSortKey(store, rec.item), store.ascending); };
    if (store === RLANE) holdingPlace($(store.containerId), put); else put();
  }
  // Phase 43 name kept for the flat list
  function insertActRow(list, rec) { insertKeyed(list, rec.row, actSortKey(rec.item), false); }
  function actCancel(rec) {
    var it = rec.item;
    if (it.kind === 'conversation' && it.ref && it.ref.conversation) {
      act(rec.cancelBtn, '/api/lead/' + encodeURIComponent(it.ref.conversation) + '/cancel', slotRef(it.slot), { confirm: { title: 'Stop ' + (agentName(it) || 'the lead') + '\'s turn?', body: 'Stops the running agent process (identity-checked); the turn is recorded as cancelled — whatever it already did stays done.', labels: { ok: 'Stop the turn', cancel: 'Keep going', danger: true } } });
    } else {
      act(rec.cancelBtn, '/api/cancel-turn', slotRef(it.slot), { confirm: { title: 'Stop ' + (agentName(it) || it.role || 'this') + '\'s turn?', body: 'Stops ' + (agentName(it) || it.role || 'the agent') + ' (' + kindLabel(it) + '); the turn is recorded as cancelled and turns are paused until you resume.', labels: { ok: 'Stop the turn', cancel: 'Keep going', danger: true } } });
    }
  }
  function buildActRow(rec) {
    var it = rec.item;
    var row = el('div', 'act-row'); row.dataset.id = it.id;
    var head = el('div', 'act-head');
    rec.dot = el('span', 'dot'); head.appendChild(rec.dot);
    rec.tsEl = el('span', 'ts'); head.appendChild(rec.tsEl);
    rec.roleEl = el('span', 'tag role'); head.appendChild(rec.roleEl);
    rec.agentEl = el('span', 'agent'); head.appendChild(rec.agentEl);
    rec.kindEl = el('span', 'kind'); head.appendChild(rec.kindEl);
    rec.statusEl = el('span', 'status'); head.appendChild(rec.statusEl);
    rec.verdictEl = el('span', 'verdict hidden'); head.appendChild(rec.verdictEl);
    rec.cycleEl = el('span', 'cycle-tag hidden'); head.appendChild(rec.cycleEl);
    head.appendChild(el('span', 'spacer'));
    rec.textBtn = el('button', 'link-btn hidden', 'what it said'); rec.textBtn.type = 'button';
    rec.textBtn.addEventListener('click', function () { toggleActText(rec); });
    head.appendChild(rec.textBtn);
    rec.openBtn = el('button', 'link-btn', 'log'); rec.openBtn.type = 'button';
    rec.openBtn.addEventListener('click', function () { toggleActLines(rec); });
    head.appendChild(rec.openBtn);
    // destructive, small, and apart from the safe links (Fitts + error prevention)
    rec.cancelBtn = el('button', 'btn btn-danger btn-small act-stop hidden', 'stop turn'); rec.cancelBtn.type = 'button'; rec.cancelBtn.title = 'stop this turn (tagteam cancel-turn)';
    rec.cancelBtn.addEventListener('click', function () { actCancel(rec); });
    head.appendChild(rec.cancelBtn);
    row.appendChild(head);
    rec.headEl = head;
    rec.detailEl = el('div', 'act-detail muted hidden'); row.appendChild(rec.detailEl);
    rec.textEl = el('div', 'act-text hidden'); row.appendChild(rec.textEl);
    rec.box = el('div', 'act-lines hidden'); row.appendChild(rec.box);
    rec.row = row;
    patchActRow(rec);
  }
  function setActStatus(rec) {
    var it = rec.item;
    var txt = outcomeLabel(it.status);
    if (isRunning(it)) txt += ' · ' + fmtAge(it.age_s);
    else if (it.duration_ms != null) txt += ' · ' + fmtAge(Math.round(it.duration_ms / 1000));
    rec.statusEl.textContent = txt;
  }
  // the verdict of a finished reviewer turn / pre-check
  function verdictFor(it) {
    if (isRunning(it) || it.round == null) return null;
    if (it.kind === 'gate') return it.raw_status === 'pass' ? { word: VERDICT_WORD.GATE_PASS, cls: 'ok' } : it.raw_status === 'bounce' ? { word: VERDICT_WORD.GATE_BOUNCE, cls: 'warn' } : null;
    if (it.kind === 'cycle' && it.role === 'reviewer') {
      var d = decisionOf(it), a = d && d.action;      // Phase 92: the decision made DURING this turn, not the round's
      if (!a || !VERDICT_WORD[a]) return null;
      return { word: VERDICT_WORD[a], cls: a === 'APPROVE' ? 'ok' : (a === 'REQUEST_CHANGES' ? 'changes' : 'warn'), text: d.text };
    }
    return null;
  }
  function patchActRow(rec) {
    var it = rec.item;
    rec.row.className = 'act-row k-' + (it.kind || 'turn') + ' s-' + (it.status || 'unknown') + ' r-' + (it.role || 'none');
    // inside a lane the header already says who: time only, no role/agent columns
    rec.tsEl.textContent = rec.store.ascending ? fmtTime(it.started_at || it.ended_at) : fmtTs(it.started_at || it.ended_at);
    rec.tsEl.title = fmtTs(it.started_at || it.ended_at);
    rec.roleEl.textContent = roleWord(it.role);
    rec.agentEl.textContent = agentName(it);
    rec.kindEl.textContent = kindLabel(it);
    setActStatus(rec);
    var v = verdictFor(it);
    rec.verdictEl.textContent = v ? v.word : '';
    rec.verdictEl.className = 'verdict' + (v ? ' ' + v.cls : ' hidden');
    rec.textBtn.classList.toggle('hidden', !(v && v.text) || rec.store === RLANE);   // Phase 92: in the lane the card has the text
    rec.detailEl.textContent = (it.kind === 'panel_lens' ? '' : (it.detail || ''));
    rec.detailEl.classList.toggle('hidden', !rec.detailEl.textContent);
    rec.cancelBtn.classList.toggle('hidden', !(it.status === 'running'));
    var isConv = it.kind === 'conversation' || (it.kind === 'launch' && it.ref && it.ref.conversation);
    rec.openBtn.textContent = rec.box.classList.contains('hidden') ? (isConv ? 'open chat' : 'log') : 'hide';
    rec.openBtn.classList.toggle('hidden', !(it.ref || it.kind === 'gate' || rec.lines.length));      // a pre-check without a log says so
    if (!isRunning(it) && rec.lines.length && !rec.box.classList.contains('hidden')) rec.openBtn.textContent = 'hide';
    if (rec.store === RLANE || rec.store === LLANE) applyLaneScope(rec);   // className was just reset
    if (it.kind === 'gate') showGateLog(rec);                // Phase 93: an open block follows the run's end
  }
  function refreshVerdicts() { Object.keys(RLANE.rows).forEach(function (id) { patchActRow(RLANE.rows[id]); }); renderChecks(); Object.keys(ACT.rows).forEach(function (id) { patchActRow(ACT.rows[id]); }); }
  function toggleActText(rec) {
    var v = verdictFor(rec.item);
    if (!v || !v.text) return;
    if (rec.textEl.classList.contains('hidden')) { rec.textEl.textContent = v.text; rec.textEl.classList.remove('hidden'); rec.textBtn.textContent = 'hide'; }
    else { rec.textEl.classList.add('hidden'); rec.textBtn.textContent = 'what it said'; }
  }
  // ---- Phase 68b: a turn is a terminal BLOCK — header + stream — and the LANE is the one scroller ----
  // Policy (one for every block — running or finished, cycle, check or chat):
  //   cap     the newest BLOCK_CAP lines; a truncated block says so and names the local log
  //   fold    no stream DOM, the listener detached; anything that arrives late is dropped (rec.gen)
  //   reopen  ONE consistent read: a finished block re-reads the tail; a running one replays its stream
  //           from the start into an empty block — never a splice of kept and arriving lines
  //   follow  the lane follows only while already at the bottom; scrolled back, the reader stays on the
  //           same LINE (measured in the scroller's coordinates — rowTopIn — not offsetTop)
  var BLOCK_CAP = 2000;
  // Phase 93: a pre-check's log is written when its tests end, so there is nothing to stream; until then, and
  // when there is no log, the block says so
  var GATE_WAIT = 'The test output appears here when the pre-check ends.';
  var GATE_LOST = 'The log could not be read. Close and open it to try again.';
  var LANE_UNREAD = {};            // containerId -> true while there is output the reader has not scrolled to
  var LANE_FOLLOW = {};            // containerId -> false once the READER scrolled away from the foot (default: follow)
  // A block opening, a header patch or a fold changes the lane's height without any scroll event; judging
  // "at the bottom" by geometry then reads as "the reader scrolled back" (seen live: a cue nobody asked for).
  // Phase 92: the reviewer's lane is for reading. It follows only once the reader has scrolled to the end of
  // an open running log, and until they scroll away, fold it, or the turn ends.
  function isReviewLane(list) { return list.id === 'reviewer-timeline'; }
  function openRunningLog() {
    var found = null;
    Object.keys(RLANE.rows).forEach(function (id) { var r = RLANE.rows[id]; if (!r.folded && r.item.status === 'running' && !r.lost) found = r; });
    return found;
  }
  function laneFollows(list) {
    if (!isReviewLane(list)) return LANE_FOLLOW[list.id] !== false;
    if (LANE_FOLLOW[list.id] && !openRunningLog()) LANE_FOLLOW[list.id] = false;
    return LANE_FOLLOW[list.id] === true;
  }
  function logEnd(list, rec) { return rowTopIn(list, rec.box) + rec.box.getBoundingClientRect().height - list.clientHeight; }   // the scrollTop that shows a log's last line at the foot
  function toFoot(list) {
    var rec = isReviewLane(list) ? openRunningLog() : null;
    list.scrollTop = rec ? Math.ceil(logEnd(list, rec)) : list.scrollHeight;
    rememberLane(list);
  }
  // A scroll event also follows from what the page does (placing a card, a lane that grew and clamped); only
  // a position the page did not leave behind is the reader's.
  var LANE_SEEN = {};
  function rememberLane(list) { if (isReviewLane(list)) LANE_SEEN = { top: list.scrollTop, client: list.clientHeight, full: list.scrollHeight }; }
  function readerScrolled(list) {
    var s = LANE_SEEN, moved = Math.abs(list.scrollTop - (s.top || 0)) > 1;
    var clamped = (list.clientHeight !== s.client || list.scrollHeight !== s.full) && atBottom(list) && list.scrollTop < s.top;
    rememberLane(list);
    return moved && !clamped;
  }
  function onLaneScroll(list) {
    if (isReviewLane(list)) {
      if (!readerScrolled(list)) return;
      REVIEW.touched = true;
      var rec = openRunningLog();
      LANE_FOLLOW[list.id] = !!rec && Math.abs(list.scrollTop - logEnd(list, rec)) < 8;
      return;
    }
    LANE_FOLLOW[list.id] = atBottom(list); if (LANE_FOLLOW[list.id]) setLaneUnread(list, false);
  }
  function restick(list) { if (list && laneFollows(list)) { toFoot(list); setLaneUnread(list, false); } }
  function inLane(rec) { return rec.store === RLANE || rec.store === LLANE; }
  function laneOf(rec) { return inLane(rec) ? $(rec.store.containerId) : null; }
  function laneCue(list) { return list && !isReviewLane(list) ? $('lead-new') : null; }      // Phase 92: the reviewer lane's button announces a decision, not output
  function firstVisibleLine(list) {
    var nodes = list.querySelectorAll ? list.querySelectorAll(isReviewLane(list) ? '.bl, .rv-piece, .act-head' : '.bl') : [];
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].checkVisibility && !nodes[i].checkVisibility()) continue;      // folded away (a closed <details> still gives its content boxes)
      var top = rowTopIn(list, nodes[i]);
      if (top + nodes[i].getBoundingClientRect().height > list.scrollTop + 0.5) return { node: nodes[i], delta: Math.round(list.scrollTop - top) };
    }
    return null;
  }
  // run `change` (which adds/removes lines) without moving a reader who has scrolled back
  function holdingPlace(list, change, fallbackNode) {
    if (!list) { change(); return; }
    if (isReviewLane(list)) onLaneScroll(list);      // a scroll whose event is still to come counts before the page moves anything
    var follow = laneFollows(list);
    var anchor = follow ? null : firstVisibleLine(list);
    change();
    if (follow) { toFoot(list); setLaneUnread(list, false); return; }
    if (anchor && anchor.node.parentNode) list.scrollTop = Math.round(rowTopIn(list, anchor.node) + anchor.delta);
    else { var rest = fallbackNode && fallbackNode(); if (rest) list.scrollTop = rowTopIn(list, rest); }   // the anchored line was trimmed: rest on the oldest kept line
    rememberLane(list);
    setLaneUnread(list, true);
  }
  function setLaneUnread(list, on) {
    LANE_UNREAD[list.id] = !!on;
    var cue = laneCue(list); if (cue) cue.classList.toggle('hidden', !on);
  }
  function lineNode(text) { return el('div', 'bl' + (/\[tool|tool_use|Bash|Read|Edit|Write|\[tagteam\]/.test(text) ? ' tool' : ''), text); }
  function blockNote(rec, maybeLonger) {
    var path = rec.logPath || (rec.item && rec.item.log_path) || '';
    var text = 'showing the last ' + BLOCK_CAP.toLocaleString('en-US') + ' lines' + (maybeLonger ? ' (the log may be longer)' : '') + (path ? ' — the whole log: ' + path : '');
    if (!rec.noteEl) { rec.noteEl = el('div', 'bl-note', text); rec.box.insertBefore(rec.noteEl, rec.box.firstChild); }
    else rec.noteEl.textContent = text;
  }
  function firstLineOf(rec) { var k = rec.box.children; for (var i = 0; i < k.length; i++) if (k[i] !== rec.noteEl) return k[i]; return null; }
  function resetBlockLines(rec) {
    rec.lines = []; rec.noteEl = null;
    while (rec.box.firstChild) rec.box.removeChild(rec.box.firstChild);
  }
  // One read per open block and recorded status: a block left open while the run ends fills by itself, a
  // refresh never asks again, and closing it (foldBlock forgets gateFor) makes the next opening a new try.
  function showGateLog(rec) {
    var it = rec.item, status = it.status, gen = rec.gen || 0;
    if (rec.folded || rec.gateFor === status) return;
    rec.gateFor = status;
    var say = function (text) { resetBlockLines(rec); rec.box.appendChild(lineNode(text)); };       // a sentence of the page's, not a line of the log
    if (isRunning(it)) { say(GATE_WAIT); return; }
    var none = 'This pre-check left no log.' + (it.detail ? ' Recorded: ' + it.detail + '.' : '') + ' A verdict, if it reached one, is the gatekeeper\'s entry in the Rounds tab.';
    if (!it.stem) { say(none); return; }
    if (!rec.lines.length) say('Reading the log…');
    var fill = function (r) {
      if (rec.folded || (rec.gen || 0) !== gen || rec.gateFor !== status) return;       // closed, reopened or re-read meanwhile
      var b = (r && r.ok && r.body) || {};
      if (!Array.isArray(b.lines) || b.error) { say(GATE_LOST); return; }
      if (!b.path) { say(none); return; }
      rec.logPath = b.path;
      resetBlockLines(rec);
      b.lines.forEach(function (l) { appendActLine(rec, l); });
      if (!b.lines.length) say('(empty log)');
      if (b.lines.length >= BLOCK_CAP) blockNote(rec, true);
      var scroller = rec.store === CHECKS ? $('checks-log') : rec.box;
      scroller.scrollTop = scroller.scrollHeight;                 // the verdict, or after a bounce the failure, is at the end
    };
    getJSON('/api/tail?kind=gate&stem=' + encodeURIComponent(it.stem) + '&lines=' + BLOCK_CAP).then(fill, function () { fill(null); });
  }
  function appendActLine(rec, text) {
    if (rec.folded) return;                                   // a folded block holds no stream DOM, whatever arrives
    var list = laneOf(rec);
    var put = function () {
      rec.lines.push(text);
      rec.box.appendChild(lineNode(text));
      while (rec.lines.length > BLOCK_CAP) {
        rec.lines.shift();
        var first = firstLineOf(rec); if (first) rec.box.removeChild(first);
        blockNote(rec, false);
      }
    };
    if (list) { holdingPlace(list, put, function () { return firstLineOf(rec); }); return; }
    // the flat "all activity" list keeps its own small scrolling box
    var stick = rec.box.scrollTop + rec.box.clientHeight >= rec.box.scrollHeight - 24;
    put();
    if (stick && !rec.hover) rec.box.scrollTop = rec.box.scrollHeight;
  }
  function openBlock(rec, auto) {
    if (auto && rec.userClosed) return;
    if (!rec.folded && rec.opened) { if (isRunning(rec.item)) attachActStream(rec); return; }
    rec.folded = false; rec.opened = true;
    rec.box.classList.remove('hidden');
    rec.row.classList.add('open');
    rec.openBtn.textContent = 'hide';
    if (rec.row.setAttribute) rec.row.setAttribute('aria-expanded', 'true');
    if (!rec.hoverBound) {
      rec.hoverBound = true;
      rec.box.addEventListener('mouseenter', function () { rec.hover = true; });
      rec.box.addEventListener('mouseleave', function () { rec.hover = false; });
    }
    if (rec.item.kind === 'gate') showGateLog(rec);           // a log of its own, never a turn's stream (that URL is a 404)
    else if (isRunning(rec.item)) attachActStream(rec);
    else if (!rec.lines.length) fillActLinesFromRecord(rec);
    restick(laneOf(rec));
  }
  function foldBlock(rec, auto) {
    if (isRunning(rec.item) && auto) return;                  // a running block is never folded by a refresh
    rec.gen = (rec.gen || 0) + 1;                             // anything still in flight for the old read is now stale
    rec.folded = true; rec.opened = false;
    if (rec.streamKey) { offStream(rec.streamKey, rec.store.name + ':' + rec.item.id); rec.streamKey = null; }
    rec.cursor = null; rec.gateFor = null;
    var list = laneOf(rec);
    var drop = function () { resetBlockLines(rec); rec.box.classList.add('hidden'); rec.row.classList.remove('open'); };
    if (list) holdingPlace(list, drop, function () { return rec.row; }); else drop();
    if (rec.row.setAttribute) rec.row.setAttribute('aria-expanded', 'false');
    patchActRow(rec);
  }
  // Phase 43/45 names kept for callers and the harness
  function openActLines(rec, auto) { openBlock(rec, auto); }
  function toggleActLines(rec) {
    var it = rec.item;
    var isConv = it.kind === 'conversation' || (it.kind === 'launch' && it.ref && it.ref.conversation);
    if (isConv && !rec.lines.length && !isRunning(it)) {
      // a finished chat turn: it lives in the lead lane
      if (it.ref && it.ref.conversation) { LEAD.current = it.ref.conversation; try { localStorage.setItem('tagteam.cockpit.lead', LEAD.current); } catch (e) { /* ignore */ } }
      loadLead(true).then(function () { focusLeadTurn(it.ref && it.ref.turn); });
      return;
    }
    if (rec.folded || rec.box.classList.contains('hidden')) { rec.userClosed = false; rec.userOpened = true; openBlock(rec, false); }
    else { rec.userClosed = true; rec.userOpened = false; foldBlock(rec, false); }
  }
  function fillActLinesFromRecord(rec) {
    var it = rec.item;
    if (it.kind === 'gate') { showGateLog(rec); return; }
    if (!it.stem) { appendActLine(rec, '(no log recorded for this turn)'); return; }
    var gen = rec.gen || 0;
    getJSON('/api/tail?stem=' + encodeURIComponent(it.stem) + '&lines=' + BLOCK_CAP).then(function (r) {
      if (rec.folded || (rec.gen || 0) !== gen || rec.lines.length) return;   // folded (or re-read) while this was in flight
      var b = r.body || {};
      if (b.path) rec.logPath = b.path;
      if (b.lines && b.lines.length) {
        b.lines.forEach(function (l) { appendActLine(rec, l); });
        if (b.lines.length >= BLOCK_CAP) blockNote(rec, true);   // the tail has no truncation flag: "exactly the cap" is the only signal
      } else appendActLine(rec, b.message || '(empty log)');
      if (!inLane(rec)) rec.box.scrollTop = rec.box.scrollHeight;
    });
  }
  function attachActStream(rec) {
    var it = rec.item;
    if (rec.streamKey || rec.folded) return;
    // A pre-check has no turn stream: never ask for one — from ANY path (the already-open fast path of
    // openBlock and the flat list both came through here on the next refresh and drew a 404).
    if (it.kind === 'gate') { showGateLog(rec); return; }
    var name = rec.store.name + ':' + it.id;
    var gen = rec.gen || 0;
    var live = function () { return !rec.folded && (rec.gen || 0) === gen; };
    var key, path, filter;
    if (it.kind === 'conversation' && it.ref && it.ref.conversation) {
      var cid = it.ref.conversation, n = it.ref.turn;
      key = 'lead:' + cid; path = leadStreamPath(cid);
      filter = function (d) { return d.turn === n; };          // a conversation's stream carries every turn
    } else {
      if (!it.stem) return;
      key = 'log:' + it.stem; filter = function () { return true; };
      // A stream another consumer already holds replays its shared buffer to a newcomer — from its
      // start — so this block must start empty; a fresh connection resumes after what is on screen.
      if (STREAMS[key]) { resetBlockLines(rec); rec.cursor = null; }
      path = '/api/activity/log/' + encodeURIComponent(it.stem) + '/events' + (rec.cursor != null ? '?after=' + encodeURIComponent(rec.cursor) : '');
    }
    if (it.kind === 'conversation' && STREAMS[key]) resetBlockLines(rec);
    rec.streamKey = key;
    var replaying = true;                                       // onStream replays synchronously, before it returns
    onStream(key, path, name, {
      line: function (d) { if (!live() || !filter(d)) return; if (it.kind !== 'conversation') rec.cursor = d.id; appendActLine(rec, d.text); },
      // a REPLAYED end must not re-trigger the turn-end refresh other consumers already had
      end: function (d) { if (!live() || !filter(d || {})) return; detachActStream(rec); if (!replaying) refreshAll('activity-end'); }
    });
    replaying = false;
  }
  function detachActStream(rec) {
    if (!rec.streamKey) return;
    offStream(rec.streamKey, rec.store.name + ':' + rec.item.id);
    rec.streamKey = null;
    patchActRow(rec);
  }
  // the lanes' scrollers: reaching the foot (or the cue) means the reader has caught up
  ['lead-timeline', 'reviewer-timeline'].forEach(function (id) {
    var list = $(id), cue = laneCue(list);
    list.addEventListener('scroll', function () { onLaneScroll(list); });
    if (cue) cue.addEventListener('click', function () { LANE_FOLLOW[id] = true; restick(list); });
  });
  function focusWorkingLane() {
    var rec = null;
    [RLANE, LLANE].forEach(function (store) { Object.keys(store.rows).forEach(function (id) { if (!rec && isRunning(store.rows[id].item)) rec = store.rows[id]; }); });
    if (rec && rec.store === RLANE && rec.folded) toggleActLines(rec);      // Phase 92: that lane opens no log by itself; "watch it" asks for it
    var target = rec ? rec.row : ($('lead-timeline').querySelector('.chat-block.working') || $('lanes'));
    try { target.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (e) { target.scrollIntoView(); }
    if (rec) { rec.row.classList.add('flash'); setTimeout(function () { rec.row.classList.remove('flash'); }, 1600); }
  }
  function focusLeadTurn(n) {
    if (n == null) return;
    var m = $('lead-timeline').querySelector('.chat-block[data-turn="' + String(n) + '"]');
    if (m) { try { m.scrollIntoView({ block: 'center' }); } catch (e) { /* ignore */ } m.classList.add('flash'); setTimeout(function () { m.classList.remove('flash'); }, 1600); }
  }

  // ---------- Phase 92: The reviewer lane shows the review (text nodes only) ----------
  // One card per round, from the `record` the server derives (cockpit_api.review_record); the turn logs sit
  // folded inside it. The page decides only what is on screen and where the reader is. Spec:
  // docs/phases/reviewer-view.md.
  function newReview(cycle) {
    return { cycle: cycle, rec: null, goodAt: null, warn: '', shown: null, pending: null, placed: false, touched: false, cards: {}, box: null, earlier: null };
  }
  var REVIEW = newReview(null);
  function resetReview(cycle) {      // nothing is carried into another cycle; the turns' rows go back to the lane
    var old = REVIEW; REVIEW = newReview(cycle);
    LANE_FOLLOW['reviewer-timeline'] = false;
    homeTurnRows();
    if (old.box && old.box.parentNode) old.box.parentNode.removeChild(old.box);
    $('reviewer-said').textContent = '';
    renderReviews();
    refreshVerdicts();
  }
  function reviewKey(e) { return [e.kind, e.action, e.ts, e.text].join('|'); }
  function clockText(d) { return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }); }
  function findRound(rec, n) { return ((rec && rec.reviews) || []).filter(function (r) { return r.round === n; })[0] || null; }

  // ---- the record: a whole answer replaces it, a partial one is merged into it ----
  function applyReview(requested, got) {      // got: the answer's `record`, or null when the request failed
    if (!requested || requested !== CYCLE_ID || requested !== REVIEW.cycle) return false;
    var had = REVIEW.rec, gone = !!(got && !got.reviews.length && had && had.reviews.length);   // rounds do not un-happen
    var whole = !!(got && got.complete && got.notes_ok !== false && !gone);
    if (whole) { REVIEW.rec = got; REVIEW.goodAt = new Date(); REVIEW.warn = ''; }
    else {
      if (got) REVIEW.rec = had ? mergeRecord(had, got) : got;
      REVIEW.warn = staleText(got, had);
    }
    renderReviews();
    refreshVerdicts();
    return true;
  }
  function mergeList(old, now, key) {         // everything in `now`, with what only `old` has kept in its place
    var out = now.slice(), at = 0;
    old.forEach(function (o) {
      var i = -1;
      out.forEach(function (x, j) { if (i < 0 && key(x) === key(o)) i = j; });
      if (i < 0) out.splice(at++, 0, o); else at = i + 1;
    });
    return out;
  }
  function mergeRecord(old, now) {
    var rounds = mergeList(old.reviews, now.reviews, function (r) { return r.round; }).map(function (r) {
      var a = findRound(old, r.round), b = findRound(now, r.round);
      if (!a || !b) return r;
      return { round: r.round,
               submissions: mergeList(a.submissions, b.submissions, function (s) { return s.action + '|' + s.ts; }),
               events: mergeList(a.events, b.events, reviewKey).map(function (e) {
                 var known = a.events.filter(function (x) { return reviewKey(x) === reviewKey(e); })[0];
                 return known && known.state === 'answered' && e.state !== 'answered' ? known : e;     // an answer is not unlearned
               }),
               gate: !b.gate || (a.gate && String(a.gate.ts) > String(b.gate.ts)) ? a.gate : b.gate };
    });
    return { complete: now.complete, problems: now.problems, notes_ok: now.notes_ok, roster: now.roster, cycle: now.cycle && now.cycle.state ? now.cycle : old.cycle, reviews: rounds };
  }
  function staleText(got, had) {
    var since = REVIEW.goodAt ? clockText(REVIEW.goodAt) : '', parts = [];
    if (!got || !got.reviews.length) {
      if (!had || !had.reviews.length) return 'The review record could not be read.';
      return 'Could not refresh. ' + (since ? 'This is the record as read at ' + since + '.' : 'What is shown may be incomplete.');
    }
    if (!got.complete) parts.push('This record is incomplete: ' + got.problems.join(', ') + '.' + (since ? ' Last read in full at ' + since + '.' : ''));
    if (got.notes_ok === false) {
      var kept = REVIEW.rec.reviews.some(function (r) { return r.events.some(function (e) { return e.kind === 'answer'; }); });
      parts.push('Notes could not be read. ' + (kept ? 'The answer shown was read ' + (since ? 'at ' + since : 'earlier') + '.' : 'An answer may be missing here.'));
    }
    return parts.join(' ');
  }

  // ---- words ----
  function eventWord(e, cycle) {
    var plan = /_plan$/.test(cycle || REVIEW.cycle || '');
    if (e.kind === 'answer') return { word: 'Answered', cls: '' };
    if (e.kind === 'ruling') return e.action === 'APPROVE' ? { word: 'Ruling: approved', cls: 'ok' } : { word: 'Ruling: changes requested', cls: 'changes' };
    if (e.action === 'APPROVE') return { word: plan ? 'Plan approved' : 'Approved', cls: 'ok' };
    if (e.action === 'REQUEST_CHANGES') return { word: 'Changes requested', cls: 'changes' };
    if (e.action === 'ESCALATE') return { word: 'Escalated', cls: 'warn' };
    if (e.action === 'NEED_HUMAN') return { word: e.state === 'open' ? 'Question for you' : 'Question', cls: 'warn' };
    return { word: 'Review recorded', cls: '' };
  }
  function eventNote(e) {
    if (e.state === 'open') return e.kind === 'question' ? 'Waiting for you.' : 'Escalated: waiting for you.';
    if (e.kind === 'answer' || e.kind === 'ruling' || !e.state) return '';
    var was = e.kind === 'question' ? '' : 'Escalated to you. ';
    if (e.state === 'answered') return was ? was + 'You replied.' : '';
    return was + (REVIEW.rec.notes_ok === false ? 'Whether it was answered could not be read.' : 'Answer not found in the record.');
  }
  function eventMeta(e) { return (e.by || (e.kind === 'answer' || e.kind === 'ruling' ? 'arbiter' : 'reviewer')) + (e.ts ? ' · ' + fmtTs(e.ts) : ' · time not recorded'); }
  var GATE_WORD = { passed: 'Gate passed', failed: 'Gate failed', allowed: 'Gate let failed checks through (bounce cap)', incomplete: 'Gate did not complete', unknown: 'Gate result not recognized' };
  function gateText(r) {
    var g = r.gate;
    if (!g) return r.events.length ? 'No gate result recorded' : '';
    var parts = [GATE_WORD[g.outcome] || GATE_WORD.unknown];
    if (g.outcome === 'unknown') parts.push(g.line); else if (g.tests) parts.push(g.tests);
    if (g.commit) parts.push(g.commit);
    if (g.before_amendment) parts.push('ran before the amendment');
    return parts.join(' · ');
  }
  function turnsOf(n) {                       // the reviewer's captured turns of a round of this cycle
    return Object.keys(RLANE.rows).map(function (id) { return RLANE.rows[id]; }).filter(function (rec) { return REVIEW.cycle && cycleKey(rec.item) === REVIEW.cycle && rec.item.round === n; });
  }
  function lensesOf(n) {
    return Object.keys(CHECKS.rows).map(function (id) { return CHECKS.rows[id].item; }).filter(function (it) { return it.kind !== 'gate' && cycleKey(it) === REVIEW.cycle && it.round === n; });
  }
  function reviewOwed(r) {                    // null, or what may be said while this round waits for its review
    var c = REVIEW.rec.cycle || {};
    if (c.round !== r.round || c.state !== 'in-progress' || c.ready_for !== 'reviewer') return null;
    var on = turnsOf(r.round).some(function (rec) { return rec.item.status === 'running'; }) || lensesOf(r.round).some(function (it) { return it.status === 'running'; });
    return on ? 'Review in progress' : 'Waiting for review';
  }
  function headWord(r) {
    if (r.events.length) return eventWord(r.events[r.events.length - 1]);
    var owed = reviewOwed(r);
    if (owed) return { word: owed, cls: owed === 'Review in progress' ? 'run' : '' };
    if (r.gate && r.gate.outcome === 'failed') return { word: 'Returned by the gate', cls: '' };
    return { word: 'No decision in the record', cls: '' };
  }

  // ---- whose decision is an attempt's? Only one whose start and end enclose its time, and only if no other does ----
  function turnEncloses(it, t) {
    var from = Date.parse(it.started_at), to = Date.parse(it.ended_at);
    if (isRunning(it)) to = Infinity;
    else if (it.duration_ms == null) return false;            // its start is not known (_iso_minus_ms gave the end)
    else if (isNaN(to)) to = from + it.duration_ms;
    return from <= t && t <= to;
  }
  function decisionOf(it) {
    if (!REVIEW.rec || REVIEW.cycle !== CYCLE_ID || cycleKey(it) !== REVIEW.cycle) return null;
    var r = findRound(REVIEW.rec, it.round), found = null;
    ((r && r.events) || []).forEach(function (e) {
      if (e.kind !== 'decision' && e.kind !== 'question') return;
      var t = Date.parse(e.ts);
      if (isNaN(t) || !turnEncloses(it, t)) return;
      if (turnsOf(it.round).filter(function (rec) { return rec.item.id !== it.id && turnEncloses(rec.item, t); }).length) return;
      found = e;
    });
    return found;
  }

  // ---- cards: keyed by round, patched in place (a node that did not change is not touched: selection, focus) ----
  function setText(node, text) { if (node.textContent !== text) node.textContent = text; node.classList.toggle('hidden', !text); }
  function setAttr(node, k, v) { if (node.setAttribute) node.setAttribute(k, v); }
  function placeAt(parent, node, i) { if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null); }
  function linkButton(onClick) { var b = el('button', 'link-btn'); b.type = 'button'; b.addEventListener('click', onClick); return b; }
  function buildCard(n) {
    var c = { row: el('article', 'rv-card'), events: {}, linkEls: [] };
    c.row.dataset.round = String(n);
    c.head = el('div', 'rv-head rv-piece'); setAttr(c.head, 'tabindex', '-1');
    c.word = el('h3', 'rv-word'); c.meta = el('div', 'rv-meta');
    c.head.appendChild(c.word); c.head.appendChild(c.meta);
    c.gate = el('div', 'rv-gate rv-piece'); c.links = el('div', 'rv-links');
    c.body = el('div', 'rv-body'); c.owed = el('div', 'rv-note rv-piece');
    c.logs = el('div', 'rv-logs'); c.logLabel = el('div', 'rv-log-label rv-piece'); c.turns = el('div', 'rv-turns');
    c.logs.appendChild(c.logLabel); c.logs.appendChild(c.turns);
    [c.head, c.gate, c.links, c.body, c.owed, c.logs].forEach(function (n2) { c.row.appendChild(n2); });
    return c;
  }
  function buildEvent() {
    var v = { row: el('div', 'rv-event') };
    v.label = el('div', 'rv-label rv-piece'); setAttr(v.label, 'tabindex', '-1');
    v.text = el('div', 'rv-text rv-piece'); v.note = el('div', 'rv-note rv-piece');
    v.link = linkButton(openNeedsYou); v.link.textContent = 'Answer in Needs you';
    [v.label, v.text, v.note, v.link].forEach(function (n) { v.row.appendChild(n); });
    return v;
  }
  function patchCard(c, r) {
    var last = r.events[r.events.length - 1], hw = headWord(r);
    setText(c.word, hw.word);
    c.word.className = 'rv-word' + (hw.cls ? ' ' + hw.cls : '');
    var type = typeWord((REVIEW.cycle || '').split('_').pop());
    setText(c.meta, type.charAt(0).toUpperCase() + type.slice(1) + ' · Round ' + r.round + (last ? ' · ' + eventMeta(last) : ''));
    setText(c.gate, gateText(r));
    c.gate.className = 'rv-gate rv-piece' + (c.gate.textContent ? '' : ' hidden') + (r.gate && r.gate.outcome !== 'passed' ? ' warn' : '');
    var links = [], amended = 0;
    r.submissions.forEach(function (s) { links.push([s.action === 'AMEND' ? 'Amendment ' + (++amended) : 'Submission', s.id]); });
    if (r.gate) links.push(['Gate entry', r.gate.id]);
    links = links.filter(function (l) { return l[1]; });
    links.forEach(function (l, i) {
      var b = c.linkEls[i];
      if (!b) { b = c.linkEls[i] = linkButton(function () { openRoundsEntry(b.dataset.entry); }); b.title = 'open this entry on the History tab'; c.links.appendChild(b); }
      setText(b, l[0]); b.dataset.entry = l[1];
    });
    while (c.linkEls.length > links.length) c.links.removeChild(c.linkEls.pop());
    var seen = {};
    r.events.forEach(function (e, i) {
      var k = reviewKey(e), v = c.events[k] || (c.events[k] = buildEvent());
      seen[k] = true;
      setText(v.label, r.events.length > 1 ? eventWord(e).word + ' · ' + eventMeta(e) : '');
      setText(v.text, e.text); setText(v.note, eventNote(e));
      v.link.classList.toggle('hidden', e.state !== 'open');
      placeAt(c.body, v.row, i);
    });
    Object.keys(c.events).forEach(function (k) { if (!seen[k]) { c.body.removeChild(c.events[k].row); delete c.events[k]; } });
    setText(c.owed, r.events.length ? (reviewOwed(r) || '') : '');      // re-armed by an answer: the review is owed again
    var turns = turnsOf(r.round).length, lenses = lensesOf(r.round).length;
    setText(c.logLabel, turns ? (turns > 1 ? 'Turn logs' : 'Turn log') : lenses ? 'Its logs are in the checks above' : r.events.length && ACT.read
      ? 'No captured log' + (ACT.truncated ? ' in the newest ' + ACT.count + ' turns' : '') : '');
  }
  function turnHost(it) {                     // where a reviewer turn's row lives: its round's card, or the lane
    var c = REVIEW.cycle && cycleKey(it) === REVIEW.cycle && REVIEW.cards[it.round];
    return c ? c.turns : $('reviewer-timeline');
  }
  function homeTurnRows() {
    Object.keys(RLANE.rows).forEach(function (id) { var rec = RLANE.rows[id]; if (rec.row.parentNode !== turnHost(rec.item)) insertRow(RLANE, rec); });
  }
  function newestDecision() {
    var found = null;
    ((REVIEW.rec && REVIEW.rec.reviews) || []).forEach(function (r) { r.events.forEach(function (e) { if (e.kind !== 'answer') found = { round: r.round, key: reviewKey(e), event: e }; }); });
    return found;
  }
  function renderReviews() {
    var list = $('reviewer-timeline'), rec = REVIEW.rec;
    setText($('reviewer-warning'), REVIEW.warn);
    if (rec) {
      if (REVIEW.placed) onLaneScroll(list);
      var newest = newestDecision(), arrived = newest && (!REVIEW.shown || REVIEW.shown.key !== newest.key);
      var go = arrived && (!REVIEW.placed || !laneTouched());
      if (arrived && REVIEW.placed && !(REVIEW.pending && REVIEW.pending.key === newest.key)) {
        $('reviewer-said').textContent = 'New decision, round ' + newest.round + ': ' + eventWord(newest.event).word;
      }
      if (go) showDecision(newest, false);
      else {
        REVIEW.pending = arrived ? newest : null;
        holdingPlace(list, patchCards);
      }
      if (!REVIEW.placed) { REVIEW.placed = true; REVIEW.touched = false; }
    }
    var cue = $('reviewer-new');
    if (REVIEW.pending) cue.textContent = 'New decision · Round ' + REVIEW.pending.round;
    cue.classList.toggle('hidden', !REVIEW.pending);
    renderReviewerLaneScope();
  }
  function patchCards() {
    var list = $('reviewer-timeline'), reviews = REVIEW.rec.reviews, inOrder = { earlier: [], lane: [] };
    if (!REVIEW.box) {
      REVIEW.box = el('div', 'rv-cards');
      REVIEW.earlier = el('details', 'rv-earlier hidden');
      REVIEW.summary = el('summary', 'rv-piece'); REVIEW.earlierBody = el('div', 'rv-earlier-body');
      REVIEW.earlier.appendChild(REVIEW.summary); REVIEW.earlier.appendChild(REVIEW.earlierBody);
      REVIEW.box.appendChild(REVIEW.earlier);
    }
    if (reviews.length && REVIEW.box.parentNode !== list) list.insertBefore(REVIEW.box, list.firstChild);
    var from = REVIEW.shown ? REVIEW.shown.round : reviews.length ? reviews[reviews.length - 1].round : 0, seen = {};
    reviews.forEach(function (r) {
      var c = REVIEW.cards[r.round] || (REVIEW.cards[r.round] = buildCard(r.round));
      seen[r.round] = true;
      patchCard(c, r);
      inOrder[r.round < from ? 'earlier' : 'lane'].push(c.row);
    });
    inOrder.earlier.forEach(function (row, i) { placeAt(REVIEW.earlierBody, row, i); });
    inOrder.lane.forEach(function (row, i) { placeAt(REVIEW.box, row, i + 1); });
    setText(REVIEW.summary, 'Earlier rounds (' + inOrder.earlier.length + ')');
    REVIEW.earlier.classList.toggle('hidden', !inOrder.earlier.length);
    var gone = Object.keys(REVIEW.cards).filter(function (n) { return !seen[n]; }).map(function (n) { var c = REVIEW.cards[n]; delete REVIEW.cards[n]; return c; });
    homeTurnRows();
    gone.forEach(function (c) { c.row.parentNode.removeChild(c.row); });
  }

  // ---- the reader's place ----
  function laneTouched() {                    // has the reader done anything here since the shown decision was placed?
    var s = window.getSelection && window.getSelection();
    return REVIEW.touched || !!(s && !s.isCollapsed && $('reviewer-timeline').contains(s.anchorNode));
  }
  // make `d` the decision on show: earlier rounds folded, its first line at the top
  function showDecision(d, pressed) {
    var list = $('reviewer-timeline'), was = document.activeElement;
    var focus = pressed || !!(was && was.classList && was.classList.contains('rv-head') && list.contains(was));
    REVIEW.shown = d; REVIEW.pending = null;
    LANE_FOLLOW[list.id] = false;
    patchCards();
    REVIEW.earlier.open = false;
    var c = REVIEW.cards[d.round], v = c.events[d.key];
    var target = v && c.body.children[0] !== v.row ? v.label : c.head;      // a later event of its round starts at its own label
    list.scrollTop = Math.round(rowTopIn(list, target === c.head ? c.row : v.row));
    rememberLane(list);
    if (focus && target.focus) target.focus({ preventScroll: true });
    REVIEW.touched = false;
  }
  function openNeedsYou() {
    var card = $('needs-question'); if (!card) return;
    var box = card.querySelector('textarea');
    card.scrollIntoView({ block: 'center' });
    if (box) box.focus({ preventScroll: true });
  }
  function openRoundsEntry(id) {
    showTab('history');
    var item = null;
    [].forEach.call($('feed-list').children, function (n) { if (n.dataset.entry === id) item = n; });
    if (!item) { $('panel-feed').scrollIntoView({ block: 'start' }); return; }
    var more = item.querySelector('.link-btn');
    if (more && !expandedFeed[id]) more.click();
    item.scrollIntoView({ block: 'start' });
    item.focus({ preventScroll: true });
  }
  ['wheel', 'touchmove', 'pointerdown', 'keydown', 'focusin'].forEach(function (t) {
    $('reviewer-timeline').addEventListener(t, function () { REVIEW.touched = true; }, { passive: true });
  });
  $('reviewer-new').addEventListener('click', function () { if (REVIEW.pending) { showDecision(REVIEW.pending, true); renderReviews(); } });
  // ---------- end Phase 92

  // ---------- Phase 37: Lead panel (text nodes only — the page holds the POST token) ----------
  // Phase 45: the panel is the lead LANE — the chat's messages are keyed rows
  // in #lead-timeline, merged in time with the lead's cycle-turn cards
  // (LLANE); nothing here wipes the container.
  var LEAD = { list: [], current: null, conv: null, streamKey: null, cursor: {}, lines: {}, trimmed: {}, posting: false, sending: false, sentAt: null, timer: null, msgRows: {} };
  function leadStreamPath(cid) { return '/api/lead/' + encodeURIComponent(cid) + '/events' + (LEAD.cursor[cid] ? '?after=' + encodeURIComponent(LEAD.cursor[cid]) : ''); }
  function leadLines(cid, n) { var c = LEAD.lines[cid] = LEAD.lines[cid] || {}; return (c[n] = c[n] || []); }
  try { LEAD.current = localStorage.getItem('tagteam.cockpit.lead') || null; } catch (e) { /* ignore */ }

  function leadStatus(text, cls) { var st = $('lead-status'); st.textContent = text || ''; st.className = 'lead-status muted small' + (cls ? ' ' + cls : ''); }

  function loadLead(force) {
    return getJSON('/api/lead').then(function (r) {
      if (!r.ok) throw new Error('lead ' + r.status);
      LEAD.list = r.body.conversations || [];
      LEAD.slot = r.body.slot || {}; LEAD.cfg = r.body.lead || {};
      var sel = $('lead-select'); sel.innerHTML = '';
      LEAD.list.forEach(function (c) {
        var o = document.createElement('option'); o.value = c.id;
        o.textContent = (c.title || c.id) + ' · ' + (c.turns || 0) + ' message' + (c.turns === 1 ? '' : 's');
        sel.appendChild(o);
      });
      // (a list answered before a conversation being sent to was created does not know it yet)
      if (!LEAD.current || !LEAD.posting && !LEAD.list.some(function (c) { return c.id === LEAD.current; })) LEAD.current = LEAD.list.length ? LEAD.list[0].id : null;
      if (LEAD.current) sel.value = LEAD.current;
      sel.classList.toggle('hidden', !LEAD.list.length);
      renderLeadGate();
      if (LEAD.current) return loadConversation(LEAD.current, force);
      LEAD.conv = null;
      renderLeadTimeline();
      var busyElsewhere = LEAD.slot && LEAD.slot.held && LEAD.slot.kind !== 'conversation';   // keep the gate line
      if (LEAD.cfg.ok && !busyElsewhere && !LEAD.posting) leadStatus('New chat with ' + (LEAD.cfg.agent || 'the lead') + ' — your first message starts it.');
      else if (!LEAD.cfg.ok) leadStatus('');
    }).catch(function (e) { leadStatus('The chat is unavailable: ' + e, 'error'); });
  }

  // Phase 91: the ONE answer to "may a message be sent now", for the button and the keys. `posting` is
  // written only by sendLead(); `sending` follows every refresh, so it cannot guard a request in flight.
  function leadBlocked() {
    return !(LEAD.cfg && LEAD.cfg.ok) || LEAD.posting || LEAD.sending || !!(LEAD.slot && LEAD.slot.held);
  }
  function renderLeadGate() {
    var ta = $('lead-text');
    var cfg = LEAD.cfg || {}, slot = LEAD.slot || {};
    $('btn-lead-send').disabled = leadBlocked();
    $('btn-lead-cancel').classList.add('hidden');
    if (!cfg.ok) {
      ta.disabled = true;
      leadStatus('This page cannot run the lead yet: ' + (cfg.errors || []).join('; ') + ' — set agents.lead.headless in tagteam.yaml.', 'error');
      return;
    }
    if (slot.held && slot.kind !== 'conversation') {
      // a cycle turn is a different thing from this chat — name it, and point
      // at where its activity streams (this lane, or the reviewer's).
      ta.disabled = false;
      var st = $('lead-status'); st.textContent = ''; st.className = 'lead-status muted small busy';
      var agents = (NOW && NOW.agents) || {};
      var who = slot.role === 'reviewer' ? (agents.reviewer || 'the reviewer') : (cfg.agent || agents.lead || 'the lead');
      var sentence = (slot.kind === 'gate') ? 'The pre-check is running' : (slot.kind === 'panel') ? 'A review lens is running' : (slot.kind === 'briefer') ? 'The decision brief is being written' : who + ' is working on its ' + (slot.role === 'reviewer' ? 'review' : 'turn');
      var where = (slot.kind === 'gate') ? 'shown as a chip in the checks strip above the lanes' : (slot.kind === 'panel') ? 'in the checks strip above the lanes' : slot.role === 'reviewer' ? 'in the reviewer lane' : 'above';
      st.appendChild(document.createTextNode(sentence + (slot.round ? ' (round ' + slot.round + ')' : '') + ' — ' + (slot.kind === 'gate' ? '' : 'streaming ') + where + ' · '));
      var see = el('button', 'link-btn', 'watch it'); see.type = 'button'; see.addEventListener('click', focusWorkingLane);
      st.appendChild(see); st.appendChild(document.createTextNode(', wait, or '));
      var lnk = el('button', 'link-btn', 'leave a note for the next turn'); lnk.type = 'button'; lnk.addEventListener('click', function () { showTab('now'); });
      st.appendChild(lnk); st.appendChild(document.createTextNode('. You can chat while turns are paused.'));
      return;
    }
    if (LEAD.posting || LEAD.sending || (slot.held && slot.kind === 'conversation')) {
      // Visibility of status: an unmistakable "working" state while your
      // message runs — spinner, who, elapsed — not a faint line.
      ta.disabled = false;
      $('btn-lead-cancel').classList.remove('hidden');
      var st2 = $('lead-status'); st2.textContent = ''; st2.className = 'lead-status busy working';
      st2.appendChild(el('span', 'spin'));
      st2.appendChild(document.createTextNode((cfg.agent || 'The lead') + ' is working on your message' + (LEAD.sentAt ? ' · ' + fmtAge(Math.round((Date.now() - LEAD.sentAt) / 1000)) : '') + ' — its steps stream above.'));
      return;
    }
    ta.disabled = false;
    if (LEAD.conv) leadStatus((LEAD.conv.continuity ? 'memory: ' + LEAD.conv.continuity : '') + (LEAD.conv.turns && LEAD.conv.turns.length ? ' · ' + LEAD.conv.turns.length + ' message' + (LEAD.conv.turns.length === 1 ? '' : 's') : ''));
  }

  // Phase 68b: a chat turn is a turn — the same terminal block as a cycle turn, opening with the
  // arbiter's message as a prompt line. The stream node is KEYED and appended to: a poll patches the
  // header and the closing lines and never rebuilds the stream (the old bubbles did — their signature
  // included the streamed line count — so a reader could not hold their place in a running chat).
  function msgSig(cid, t) { return [t.status, (t.reply || '').length, t.finished_at || '', t.error || '', t.continuity || '', t.user_text || ''].join('|'); }
  function chatLinesInto(rec) {                      // ONE consistent render of what is kept for this turn
    while (rec.box.firstChild) rec.box.removeChild(rec.box.firstChild);
    rec.noteEl = null;
    var kept = leadLines(rec.cid, rec.turn.n);
    kept.forEach(function (text) { rec.box.appendChild(lineNode(text)); });
    if (LEAD.trimmed[rec.cid + ':' + rec.turn.n]) chatNote(rec);
  }
  function chatNote(rec) {
    var text = 'showing the last ' + BLOCK_CAP.toLocaleString('en-US') + ' lines' + (rec.turn.log_path ? ' — the whole log: ' + rec.turn.log_path : '');
    if (!rec.noteEl) { rec.noteEl = el('div', 'bl-note', text); rec.box.insertBefore(rec.noteEl, rec.box.firstChild); } else rec.noteEl.textContent = text;
  }
  function chatFirstLine(rec) { var k = rec.box.children; for (var i = 0; i < k.length; i++) if (k[i] !== rec.noteEl) return k[i]; return null; }
  function openChatBlock(rec) {
    if (!rec.folded) return;
    rec.folded = false; rec.box.classList.remove('hidden'); rec.row.classList.add('open'); rec.openBtn.textContent = 'hide';
    chatLinesInto(rec);
  }
  function foldChatBlock(rec, auto) {
    if (rec.turn.status === 'running' && auto) return;
    if (rec.folded) return;
    holdingPlace($('lead-timeline'), function () {
      rec.folded = true; rec.noteEl = null;
      while (rec.box.firstChild) rec.box.removeChild(rec.box.firstChild);      // a folded block holds no stream DOM
      rec.box.classList.add('hidden'); rec.row.classList.remove('open');
    }, function () { return rec.row; });
    rec.openBtn.textContent = 'log';
  }
  function appendChatLine(cid, n, text) {
    var kept = leadLines(cid, n); kept.push(text);
    var dropped = 0; while (kept.length > BLOCK_CAP) { kept.shift(); dropped++; }
    var trimmed = dropped > 0; if (trimmed) LEAD.trimmed[cid + ':' + n] = true;
    var rec = LEAD.msgRows['msg:' + cid + ':' + n];
    if (!rec || rec.folded) return;                  // kept in memory (capped); no DOM while folded
    holdingPlace($('lead-timeline'), function () {
      rec.box.appendChild(lineNode(text));
      for (var i = 0; i < dropped; i++) { var first = chatFirstLine(rec); if (first) rec.box.removeChild(first); }
      if (trimmed) chatNote(rec);
    }, function () { return chatFirstLine(rec); });
  }
  function buildMsgRow(rec) {
    var row = rec.row; row.className = 'tl-msg act-row chat-block';
    var head = el('div', 'act-head');
    rec.dot = el('span', 'dot'); head.appendChild(rec.dot);
    rec.tsEl = el('span', 'ts'); head.appendChild(rec.tsEl);
    rec.kindEl = el('span', 'kind'); head.appendChild(rec.kindEl);
    rec.statusEl = el('span', 'status'); head.appendChild(rec.statusEl);
    rec.contEl = el('span', 'cycle-tag'); head.appendChild(rec.contEl);
    rec.excerptEl = el('span', 'bl-excerpt'); head.appendChild(rec.excerptEl);     // what was asked, on the folded header line
    head.appendChild(el('span', 'spacer'));
    rec.openBtn = el('button', 'link-btn', 'log'); rec.openBtn.type = 'button';
    rec.openBtn.addEventListener('click', function () {
      if (rec.folded) { rec.userOpened = true; rec.userClosed = false; openChatBlock(rec); }
      else { rec.userClosed = true; rec.userOpened = false; foldChatBlock(rec, false); }
    });
    head.appendChild(rec.openBtn);
    row.appendChild(head);
    rec.promptEl = el('div', 'bl-prompt'); row.appendChild(rec.promptEl);
    rec.box = el('div', 'act-lines hidden'); row.appendChild(rec.box);
    rec.closeEl = el('div', 'bl-close hidden'); row.appendChild(rec.closeEl);
    rec.folded = true;
  }
  function fillMsgRow(rec) {                          // patch — never a rebuild of the stream
    var t = rec.turn, cid = rec.cid;
    if (!rec.box) buildMsgRow(rec);
    var agent = (LEAD.cfg && LEAD.cfg.agent) || 'lead';
    rec.row.dataset.turn = String(t.n); rec.row.dataset.cid = cid;
    rec.row.className = 'tl-msg act-row chat-block s-' + (t.status || 'unknown') + (rec.folded ? '' : ' open') + (t.status === 'running' ? ' working' : '');
    rec.tsEl.textContent = fmtTime(t.ts); rec.tsEl.title = fmtTs(t.ts);
    rec.kindEl.textContent = 'chat #' + t.n;
    rec.statusEl.textContent = t.status === 'running' ? 'replying…' : outcomeLabel(t.status) + (t.finished_at ? ' · ' + fmtTime(t.finished_at) : '');
    var cont = t.continuity === 'resumed session' ? 'same session' : (t.continuity || '');
    rec.contEl.textContent = cont; rec.contEl.classList.toggle('hidden', !cont);
    rec.promptEl.textContent = 'you ▸ ' + (t.user_text || '');
    rec.excerptEl.textContent = 'you ▸ ' + String(t.user_text || '').replace(/\s+/g, ' ').slice(0, 140);
    // the closing lines: the recorded reply, or what went wrong
    rec.closeEl.className = 'bl-close' + (t.status === 'running' ? ' hidden' : (t.status === 'ok' ? '' : ' fail'));
    if (t.status === 'ok') rec.closeEl.textContent = agent + ' ▸ ' + (t.reply || '(no text reply)');
    else if (t.status !== 'running') {
      var when = t.finished_at ? ' at ' + fmtTs(t.finished_at) : '';
      var why = t.error ? plainError(t.error).replace(/^cancelled /, '') : '';
      var lead = why.indexOf('by you') === 0 ? 'Cancelled ' + why + when : (outcomeLabel(t.status).charAt(0).toUpperCase() + outcomeLabel(t.status).slice(1) + (why ? ' — ' + why : '') + when);
      rec.closeEl.textContent = lead + '. No reply came' + (leadLines(cid, t.n).length ? ' — the output above shows what ' + agent + ' did before that.' : '.');
      rec.closeEl.title = t.log_path ? 'log: ' + t.log_path : '';
    }
    // self-healing: an open block's stream must be exactly what is kept for the turn (lines can reach the
    // kept array before the row exists — a replay on (re)subscribe); one consistent re-render, same node
    if (!rec.folded) { var shown = rec.box.children.length - (rec.noteEl ? 1 : 0); if (shown !== leadLines(cid, t.n).length) chatLinesInto(rec); }
    rec.sig = msgSig(cid, t);
  }
  // ONE policy for the lead's merged timeline (impl review r1): its cycle turns and its chat turns are one
  // chronological sequence — the newest block (or a running one) is open, every earlier one is a one-line
  // header — unless the arbiter opened or closed a block himself. Two separate "newest" policies left a
  // finished chat open under a newer cycle turn.
  function leadBlocks() {
    var out = [];
    Object.keys(LLANE.rows).forEach(function (id) {
      var r = LLANE.rows[id];
      if (cycleKey(r.item) === LANE_CYCLE) out.push({ key: ascSortKey(r.item.started_at, r.item.id), running: isRunning(r.item), rec: r, chat: false });
    });
    Object.keys(LEAD.msgRows).forEach(function (k) {
      var r = LEAD.msgRows[k];
      out.push({ key: ascSortKey(r.turn.ts, k), running: r.turn.status === 'running', rec: r, chat: true });
    });
    out.sort(function (a, b) { return a.key < b.key ? -1 : a.key > b.key ? 1 : 0; });
    return out;
  }
  function applyLeadPolicy() {
    var blocks = leadBlocks();
    blocks.forEach(function (b, i) {
      var newest = i === blocks.length - 1, rec = b.rec;
      if (b.running || newest) { if (!rec.userClosed) { if (b.chat) openChatBlock(rec); else openBlock(rec, true); } }
      else if (!rec.userOpened) { if (b.chat) foldChatBlock(rec, true); else if (!rec.folded && rec.opened) foldBlock(rec, true); }
    });
  }
  function applyChatPolicy() { applyLeadPolicy(); }
  function upsertLeadMessage(cid, t) {
    var key = 'msg:' + cid + ':' + t.n;
    var rec = LEAD.msgRows[key];
    var list = $('lead-timeline');
    if (!rec) {
      rec = LEAD.msgRows[key] = { cid: cid, turn: t, row: el('div', 'tl-msg'), sig: null };
      rec.row.dataset.id = key;
      fillMsgRow(rec);
      insertKeyed(list, rec.row, ascSortKey(t.ts, key), true);
    } else {
      rec.turn = t;
      var stale = !rec.folded && (rec.box.children.length - (rec.noteEl ? 1 : 0)) !== leadLines(cid, t.n).length;
      if (rec.sig !== msgSig(cid, t) || stale) holdingPlace(list, function () { fillMsgRow(rec); }, function () { return rec.row; });
      if (rec.row.dataset.key !== ascSortKey(t.ts, key)) insertKeyed(list, rec.row, ascSortKey(t.ts, key), true);
    }
  }
  function renderLeadTimeline() {
    var conv = LEAD.conv; var cid = conv ? conv.id : null;
    var list = $('lead-timeline');
    // messages of another conversation leave; this conversation's are upserted
    Object.keys(LEAD.msgRows).forEach(function (key) {
      var rec = LEAD.msgRows[key];
      if (rec.cid !== cid) { if (rec.row.parentNode) rec.row.parentNode.removeChild(rec.row); delete LEAD.msgRows[key]; }
    });
    (conv && conv.turns || []).forEach(function (t) { upsertLeadMessage(cid, t); });
    applyChatPolicy();
    restick($('lead-timeline'));
    renderLeadEmpty();
  }
  function renderLeadEmpty() {
    // the prompt speaks to the CHAT: it shows while the current conversation
    // has no messages — even when the lead's cycle-turn cards are already in
    // the timeline (the watcher worked before you said anything)
    var hasMessages = !!(LEAD.conv && LEAD.conv.turns && LEAD.conv.turns.length);
    var hasTurns = Object.keys(LLANE.rows).some(function (id) { return !LLANE.rows[id].row.classList.contains('hidden'); });
    $('lead-empty').classList.toggle('hidden', hasMessages || hasTurns);   // Phase 68b: it took the stream's room
  }

  function loadConversation(cid, force) {
    return getJSON('/api/lead/' + encodeURIComponent(cid)).then(function (r) {
      if (!r.ok) throw new Error('conversation ' + r.status);
      if (LEAD.current !== cid) return;               // another conversation was chosen meanwhile
      LEAD.conv = r.body; LEAD.slot = r.body.slot || LEAD.slot;
      var running = (r.body.turns || []).some(function (t) { return t.status === 'running'; });
      LEAD.sending = running;
      renderLeadTimeline();
      renderLeadGate();
      $('lane-lead').classList.toggle('chatting', running);
      subscribeLead(cid);
    });
  }

  function subscribeLead(cid) {
    var key = 'lead:' + cid;
    if (LEAD.streamKey === key) return;
    if (LEAD.streamKey) offStream(LEAD.streamKey, 'lead');
    LEAD.streamKey = key;
    // Shared with the flat list's row for the same conversation (one connection).
    onStream(key, leadStreamPath(cid), 'lead', {
      line: function (d) {
        LEAD.cursor[cid] = d.id;
        appendChatLine(cid, d.turn, d.text);         // capped, keyed, holds the reader's place
      },
      end: function (d) {
        LEAD.cursor[cid] = d.id;
        LEAD.sending = false; LEAD.sentAt = null;
        $('lane-lead').classList.remove('chatting');
        loadConversation(cid, true).then(function () { refreshAll('lead-turn'); });
      }
    });
  }

  $('lead-select').addEventListener('change', function () {
    LEAD.current = this.value; try { localStorage.setItem('tagteam.cockpit.lead', LEAD.current); } catch (e) { /* ignore */ }
    loadConversation(LEAD.current, true);
  });
  $('btn-reviewer-last').addEventListener('click', function () { toggleLastSession(); });
  $('btn-lead-last').addEventListener('click', function () { toggleLastSession(); });
  // Phase 93: one request for a chat, answered with an id or a reason (never a rejection). `unsure`: the server
  // may have made it although the answer did not say so.
  function newChat() {
    return postJSON('/api/lead/new', {}).then(function (r) {
      if (!r.ok) return { error: (r.body && r.body.message) || 'Could not start a chat' };
      var cid = r.body.conversation && r.body.conversation.id;
      return cid ? { id: cid } : { error: 'Could not start a chat: the server\'s answer was incomplete.', unsure: true };     // postJSON reads a cut-off body as {}
    }, function () { return { error: 'Could not start a chat: no answer from the server.', unsure: true }; });
  }
  $('btn-lead-new').addEventListener('click', function (e) {
    if (e.detail > 1) return;                         // the rest of a double click: a fast answer has already released the button (the keyboard gives 0)
    var btn = this, focused = document.activeElement === btn;
    btn.disabled = true;                              // one request at a time
    newChat().then(function (n) {
      btn.disabled = false;
      if (focused && document.activeElement === document.body) btn.focus();        // disabling dropped it
      if (n.error) {
        toast('err', n.error + (n.unsure ? ' It may have been made anyway: check the chat list before trying again.' : ''));
        if (n.unsure) loadLead();                     // the list as it is now; the chat on screen stays
        return;
      }
      LEAD.current = n.id; try { localStorage.setItem('tagteam.cockpit.lead', LEAD.current); } catch (e) { /* ignore */ }
      loadLead(true);
    });
  });
  function sendLead() {
    var ta = $('lead-text'), draft = ta.value, text = draft.trim();
    if (!text || leadBlocked()) return;
    LEAD.posting = true; LEAD.sentAt = Date.now(); renderLeadGate();      // before the first request: it covers /new too
    var failed = function (msg, busy) {              // the draft stays, and another try is allowed
      LEAD.posting = false; LEAD.sentAt = null; renderLeadGate();
      leadStatus(msg, busy ? 'busy' : 'error'); toast('err', msg);        // the next refresh replaces the status line
    };
    var go = function (cid) {
      var unconfirmed = function () {                 // it may have arrived: say so, never resend by itself
        var msg = 'The send could not be confirmed. Check above before sending again.';
        failed(msg);
        loadConversation(cid, true).then(function () { if (!leadBlocked()) leadStatus(msg, 'error'); }, function () { /* still down: the message stands */ });
      };
      postJSON('/api/lead/' + encodeURIComponent(cid) + '/send', { text: text }).then(function (r) {
        if (!r.ok) { failed((r.body && r.body.message) || ('Send failed (' + r.status + ')'), r.body && r.body.busy); return; }
        if (r.body.ok !== true) { unconfirmed(); return; }                // postJSON reads a cut-off body as {}
        if (ta.value === draft) ta.value = '';        // raw, not trimmed: anything typed since is kept whole
        LEAD.slot = { held: true, kind: 'conversation' };                 // what accepting means; the reload has the rest
        var done = function () { LEAD.posting = false; renderLeadGate(); };
        loadConversation(cid, true).then(done, done);
      }, unconfirmed);
    };
    if (LEAD.current) { go(LEAD.current); return; }
    newChat().then(function (n) {
      if (n.error) { failed(n.error); return; }
      if (!LEAD.current) LEAD.current = n.id;
      go(n.id);
    });
  }
  $('lead-form').addEventListener('submit', function (e) { e.preventDefault(); sendLead(); $('lead-text').focus(); });   // disabling Send drops its focus
  $('lead-text').addEventListener('keydown', function (e) {
    if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229) return;  // composing: Enter confirms a candidate
    if ((e.shiftKey || e.altKey) && !e.metaKey && !e.ctrlKey) return;     // the browser's own new line
    e.preventDefault();
    if (!e.repeat) sendLead();
  });
  $('btn-lead-cancel').addEventListener('click', function () {
    if (!LEAD.current) return;
    act($('btn-lead-cancel'), '/api/lead/' + encodeURIComponent(LEAD.current) + '/cancel', slotRef(LEAD.slot && LEAD.slot.token), { confirm: { title: 'Stop ' + ((LEAD.cfg && LEAD.cfg.agent) || 'the lead') + '\'s turn?', body: 'Stops the running agent process (identity-checked); the turn is recorded as cancelled — whatever it already did stays done.', labels: { ok: 'Stop the turn', cancel: 'Keep going', danger: true } } });
  });

  // ---------- Live connection: SSE with polling fallback ----------
  var connMode = 'connecting', es = null, pollTimer = null, pollDelay = 3000, sseRetry = null, sseAttempts = 0;
  function setConn(mode, text) {
    connMode = mode;
    var c = $('conn'); c.dataset.mode = mode;
    $('conn-text').textContent = text || ({ live: 'Live', polling: 'Polling', disconnected: 'Disconnected — retrying', connecting: 'Connecting…' })[mode];
  }
  function startPolling() {
    if (pollTimer) return;
    setConn('polling');
    var tick = function () {
      refreshAll('tick');
      pollDelay = Math.min(15000, Math.round(pollDelay * 1.25));
      pollTimer = setTimeout(tick, pollDelay);
    };
    pollTimer = setTimeout(tick, pollDelay);
  }
  function stopPolling() { if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; } pollDelay = 3000; }
  function connectSSE() {
    // `?nosse=1` forces the polling path (dogfood / debugging the fallback).
    if (!window.EventSource || /[?&]nosse=1/.test(location.search)) { startPolling(); return; }
    try { es = new EventSource(url('/api/events')); } catch (e) { startPolling(); return; }
    es.addEventListener('open', function () { sseAttempts = 0; stopPolling(); setConn('live'); });
    es.addEventListener('change', function () { refreshAll('sse'); });
    es.addEventListener('error', function () {
      // EventSource auto-reconnects on transient errors; while it does, poll.
      if (es && es.readyState === EventSource.CLOSED) {
        setConn('disconnected');
        sseAttempts++;
        startPolling();
        if (sseRetry) clearTimeout(sseRetry);
        sseRetry = setTimeout(function () { try { es.close(); } catch (e2) { /* ignore */ } connectSSE(); }, Math.min(30000, 2000 * Math.pow(2, Math.min(sseAttempts, 4))));
      } else {
        setConn('disconnected');
        startPolling();
      }
    });
  }

  // ---------- boot ----------
  try { if (localStorage.getItem(DRAWER_KEY) === '1') setDrawer(true); } catch (e) {}   // Phase 68: the drawer stays as you left it
  var verMeta = document.querySelector('meta[name="tagteam-version"]');
  if (verMeta) $('now-version').textContent = verMeta.getAttribute('content') || '';
  if (BASE) {
    // Mounted by the hub: a way back, placed with the other navigation.
    var hubLink = el('a', 'theme-link', '\u2190 Hub'); hubLink.href = '/'; hubLink.title = 'the cross-project hub';
    hubLink.id = 'hub-link';
    var actions = document.querySelector('.now-actions');
    if (actions) actions.insertBefore(hubLink, actions.firstChild);
    // The Saloon's own JS talks to root-relative /api/… (a per-project
    // server); it is not offered under a hub mount.
    var saloon = document.querySelector('.theme-link[href$="theme=saloon"]');
    if (saloon) saloon.remove();
  }
  try { var saved = localStorage.getItem('tagteam.cockpit.tab'); if (saved) showTab(saved); } catch (e) { /* ignore */ }
  // Phase 69: the hub's "Start →" links to #start — Start now lives on the Roadmap tab
  if (location.hash === '#start' || location.hash === '#roadmap') showTab('roadmap');
  refreshAll('boot');
  connectSSE();
  window.addEventListener('resize', fitLanes);
  // Ages in the strip tick locally between refreshes.
  setInterval(function () { if (NOW) renderNowAges(); }, 1000);
  // Safety net in live mode: a slow full refresh (process liveness that
  // leaves no file trace, clock drift) — cheap, local.
  setInterval(function () { if (connMode === 'live') refreshAll('tick'); }, 30000);
  function renderNowAges() {
    // Cheap local re-render of the age chips (no fetch).
    if (NOW.owed && NOW.owed.age_s != null) NOW.owed.age_s += 1;
    if (NOW.inflight && NOW.inflight.age_s != null) NOW.inflight.age_s += 1;
    if (NOW.paused && NOW.paused.age_s != null) NOW.paused.age_s += 1;
    if (NOW.launch && NOW.launch.age_s != null) NOW.launch.age_s += 1;
    tickTurnBar();
    tickJobs();
    renderLaneAges();
  }
})();
