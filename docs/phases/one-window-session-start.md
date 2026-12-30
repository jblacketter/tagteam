# Phase 100: `session start` follows one-window mode (one-window-session-start)

## Status
- [x] Implementation (2026-12-30)
- [x] Implementation review: approved round 4 (2026-12-30; impl-only cycle: a fix inside the design approved in Phase 99); gate: 3,343 passed, 11 skipped at `8b07fc6`

## Summary
With `reviewer_runs: inline`, `tagteam session start` opens the lead's terminal only.

Arbiter report, 2026-12-30: the setting was added in Liminal, and `tagteam session start` opened the usual three tabs.
**Cause:** Phase 99 added the setting for `tagteam review` and the gate's message, and `session.py` never read it. It is worse than
two spare tabs: the watcher that `session start` launches makes `tagteam review` refuse.

## Scope
**In**
- iTerm2, Terminal.app, tmux and manual backends: the lead only, launched and primed as before. No watcher.
- `quickstart`'s box, the dashboard's session start (same function) and the agent health lines in `tagteam state`.
- A refusal, with the command to run, when a watcher runs for the project or its three-terminal session is still open.
- A refusal for an unknown value of `reviewer_runs`. Read as "not inline", a typo gave the same surprise.

**Out**
- Closing anything by itself. The lead's terminal may hold a conversation.
- `tagteam watch` refusing in an inline project, and the cockpit's own watcher start.
- Any change without the setting (except for an unknown value).

## Technical Approach
`session.session_roles(project_dir)` returns `("lead",)` or all three roles, and each backend builds what it returns.
`ensure_session()` checks before any backend runs, in this order: the setting's value, a live watcher or reviewer tab from the
session file, more than one pane in the tmux session, a live watcher (`watcher.other_live_watcher`, which does not count a
running `tagteam review`). A command that closes a session is printed only when the session is known to be this project's, and
carries `--dir` (review, rounds 1 to 3; `session.close_advice()`, used with and without the setting): a session file of a parent folder or of another project, and a tmux session whose folder is another's or
unknown, are refused without one. tmux sessions now record the absolute project folder; older ones recorded `.`. A session with only the lead's tab still open is an existing session, as before.

## Files
`tagteam/session.py`, `iterm.py`, `terminal.py`, `cli.py`, `state.py`; `tests/test_session_one_window.py` (new); `README.md`,
`docs/how-tagteam-works.md`, `docs/workflows.md` and its package copy, `CLAUDE.md`.

## Success Criteria
- [x] One terminal, launched and primed, on each backend; no watcher command is typed anywhere.
- [x] Refused with the pid while a watcher runs, and with the kill command while three terminals are open; nothing is opened or removed.
- [x] The existing three-terminal tests pass unchanged.

## Tried for real
iTerm2 on macOS, scratch project, a shell script in place of the agent: one tab in its window, primed; a second start says it exists; `session kill` closes
it; a running `watch --mode notify` and an open three-tab session are each refused.
tmux: one pane, primed; refused with a second pane.
**Not tried for real:** Terminal.app (mocked tests only), and a real Claude Code lead in the new tab.

## Closeout
```
Phase report: one-window-session-start — impl approved r4
  impl   4 rounds · 3 change requests · 0 bounces · gate 4 runs, 8m 32s
  time   start→approve 12m 53s
         lead 2m 38s (3 spans, 1 unknown) · reviewer 1m 42s (4 spans) · gate 8m 34s (4 spans)  (elapsed; includes relay wait)
  usage  4 rows stored under this phase · with tokens 4 · without token data 0 · non-ok 0
         in 868,924 · out 3,324 · cache_r 741,969 · cache_w 0
         reviewer   4 rows · in 868,924 · out 3,324 · cache_r 741,969
         codex (model not reported) (4 rows using it) · in 868,924 · out 3,324 · cache_r 741,969
  turns  matched 4 of 8 · no token data 0 · unmatched 3 · unknown 1
```
The reviews ran with `tagteam review` from the lead's own session, in a git worktree.
