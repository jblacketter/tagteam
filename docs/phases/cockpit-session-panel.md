# Phase 82: Cockpit session panel

## Status
- [x] Planning
- [x] Implementation
- [x] Implementation Review: approved round 1 (2026-12-24); gate: 2,878 passed, 7 skipped at `4888eaa`
- [x] Complete: merged (PR #78), released in 3.14.20 (2026-12-24); the arbiter looked at the live panel before release

## Summary
`tagteam context` (Phase 81) shows how full each agent's context is, what it has spent, and which
skills and subagents it used. The cockpit shows none of it, and its Usage tab only knows turns the
watcher ran. Put the same data at the top of the Usage tab: one card per agent, newest session
open, a few earlier ones folded under it.

```
Sessions, from the agents' own logs                       read 8:47 AM   [Refresh]
┌ claude · lead ─────────────────────────┐ ┌ codex · reviewer ──────────────────────┐
│ 062c7739 · headless · active 8:46 AM   │ │ 01a2a8f0 · active 8:44 AM              │
│ Context  107,512 tokens                │ │ Context  48,812 of 258,400 (19%) ▓░░░░ │
│          window size not in the log    │ │ Tokens   6 requests · 257.2k in …      │
│ Tokens   4 requests · …                │ │ Models   gpt-6.3-astra 6               │
│ Models   claude-opus-5-6 4             │ │ Limits   weekly 8% used, resets Dec 26 │
│ Skills   68 available · 1 called ▸     │ │                                        │
│ Subagents  none called                 │ │                                        │
│ ▸ 4 earlier sessions                   │ │ ▸ 4 earlier sessions                   │
└────────────────────────────────────────┘ └────────────────────────────────────────┘
```

No new data, no writes, no change to what leaves a log.

## Findings that shaped the plan (this repo's real logs, 2026-12-24)
1. **The CLI's default picks the wrong session for the cockpit.** `summary()` prefers an
   interactive session. A cockpit conversation is a headless one (`sdk-cli`), so the default
   returned a session from 8:36 AM while the cockpit's own was active at 8:46. The panel therefore
   asks for headless sessions too and shows the newest first, each tagged.
2. **The newest session is not proof of a role.** A panel lens, the briefer or any `claude -p` in
   the project writes the same kind of log. So the role is stated once per card, as how
   `tagteam.yaml` configures that agent, and never per session; and earlier sessions stay visible,
   so a lens run does not hide the lead's tab.
3. **"Never used" is only "not called through the Skill tool".** That is all the log says. The
   panel says "not called in this session".
4. **Cost.** Five sessions per provider here took 0.03 to 0.07 s. The largest logs on this machine
   (76 to 85 MB, cut at the 64 MB ceiling) took about 0.17 s each, so about a second at worst for five.

## Scope
### 1. `GET /api/sessions` (cockpit mode; `cockpit_api.sessions_payload`)
```
{"read_at": ISO,
 "agents": [{"provider": "claude"|"codex", "role": "lead"|"reviewer"|null,
             "sessions": [<agentlogs session> + {"headless": bool|null}],
             "notes": [str], "looked_in": str}]}
```
- Calls `agentlogs.summary(project_dir, limit=5, include_headless=True)`. Fixed limit; no query
  parameters, so nothing in a request chooses what is read.
- `role` comes from the rule the CLI's label already uses, moved into one function
  (`agentlogs.role_of(provider, roles)`): null when both roles, or neither, use the provider.
  Cards are ordered lead, then reviewer, then no role.
- `headless` is true for `HEADLESS_ENTRYPOINTS`, so the page does not carry its own copy of that
  list. For Codex, or a Claude log without an entrypoint, the log does not say: `null`, shown as nothing.
- Reads files only: never opens the database, creates nothing, works under `TAGTEAM_READ_ONLY`.
- Not in `read_api.STABLE`; `API_VERSION` and the digest do not change.

### 2. The panel
At the top of the Usage tab, above the rate line, with its own heading and Refresh. The existing
part gets a heading, "Turns the watcher or this page ran", because the two count different things
and must not be added together.

- **Context** is the most prominent line. A bar only when the log gives a percentage (Codex). Claude
  shows the token count and "window size not in the log": no bar, no guess.
- **Tokens** use the CLI's meaning: Codex "in" includes the cached part, which is shown beside it;
  Claude's cache reads and writes are listed apart.
- **Models**, **Limits** (name, percent used, reset time), **Compactions** when above zero.
- **Skills**: counts, the called ones with their counts, and a disclosure with the full list of
  the ones not called. **Subagents**: calls by type, and their tokens "apart from the main thread".
- **Partial log**: says so, and counts read "at least". Unknown values say "unknown", never 0.
- **Earlier sessions**: one line each (id, last activity, context, requests, headless); opening
  one shows the same detail.
- **No session**: "No session log found for this project", where it looked, and the notes.
- No dollar figure. Times in the browser's zone. Every string from the payload is written as a
  text node (skill names may contain `<` and `>`).

### 3. Refresh
Loaded when the Usage tab is opened and by its Refresh button, and on the page's normal refresh
passes only while that tab is showing. One request at a time; a pass that arrives during a read is
dropped. Open disclosures stay open across a refresh (keyed by provider and session id). A failed
read keeps the last data and says it is old. A failure here does not affect the rest of the tab.

## Out of scope
- History, per-phase attribution, or writing anything.
- A Claude percentage; "nearly full" warnings (there is no threshold to defend yet).
- A context figure in the lanes or header. Worth considering once this has been used.
- Changing `tagteam context`, including which session it prefers.
- The hub page. (The panel does work in a project page mounted by the hub.)

## Files
- `tagteam/cockpit_api.py` (`sessions_payload`), `tagteam/server.py` (route)
- `tagteam/agentlogs.py` (`role_of`, used by `_label`; no change in output)
- `tagteam/data/web/cockpit.html`, `cockpit.css`, `cockpit.js` (a banner-delimited "Phase 82" slice)
- `tests/test_cockpit_sessions.py` (new); `CLAUDE.md` (one bullet); `docs/roadmap.md`

## Success criteria
1. Payload, from the Phase 81 fixtures in a temporary home: a newer headless session comes before an
   older interactive one, and both are present and tagged; the limit is 5; roles are right for
   claude/codex, codex/claude, both the same, and a missing or broken `tagteam.yaml`.
2. The served endpoint returns that payload in cockpit mode and 404 in legacy mode. It creates no
   file in the project or the home and opens no database. The marker log from Phase 81 criterion 6
   leaves no marker in the response. The read API contract tests pass unchanged.
3. `tagteam context` prints the same text as before (its tests pass unchanged).
4. Real Chromium, shipped markup, CSS and script: a Codex card has a bar matching its percentage; a
   Claude card has a token count, no bar and the reason; a partial session says "at least" and
   shows context as unknown; unknown skills are not shown as 0.
5. Real Chromium: a name containing HTML characters is shown as text; no session, one provider only,
   and a failed read each say what happened; the failed read keeps the earlier data.
6. Real Chromium: disclosures stay open across a refresh; an overlapping refresh sends no second
   request; no request is sent while another tab is showing.
7. Real Chromium at 360 px wide: the cards stack and cause no horizontal overflow.
8. Live look before submission: the real cockpit on this repo, its numbers compared with
   `tagteam context --all 5 --json` taken at the same time. What was not exercised is stated.

## Answered at plan review
Usage tab, with the two headings; five sessions per provider (that bounds what is shown, not the number
of subagent files read). `subagents.partial` is honoured apart from the main log's `partial`, and the read
is started outside `refreshAll`'s `Promise.all`.

## Questions for the reviewer
1. Placement: the Usage tab (proposed) or a tab of its own? Usage is where one looks for tokens, and
   it is nearly empty for interactive work. The risk is two token counts on one tab, hence the headings.
2. Is five sessions per provider the right number? It matches `--all`. With a three-lens panel, one
   round adds up to three sessions.
