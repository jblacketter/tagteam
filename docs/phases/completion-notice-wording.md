# Phase 87: The completion notice says what happened

## Status
- [x] Planning (arbiter: "let's continue, your choice", 2026-12-23; no plan cycle, a small wording fix)
- [x] Implementation
- [x] Implementation Review: approved round 2 (2026-12-23); gate: 2,825 passed, 7 skipped at `82422a0`
- [x] Complete: merged (PR #76), released in 3.14.19 (2026-12-24)

## Summary
When a cycle ends, a terminal watcher (iTerm2, Terminal.app, tmux) types a notice to the lead. It
always began with the standard turn text, "Read the handoff contract ... then act on your turn". For
an approved plan that is right, and a sentence asking for the implementation follows. For an
approved implementation or a finished roadmap run it was the whole message, and it is untrue: no
turn is due.

Evidence: it arrived after each of three approvals in this repo on 2026-12-23 (Phases 84, 85 and
86), twice in the middle of the lead's close-out. The watcher log has `Cycle complete: approved`
followed by `Sending completion notice to claude...` each time.

## Scope
`watcher._completion_message(state, result)` chooses the text:

| Ending | Notice |
|---|---|
| Plan approved | unchanged: act on your turn, implement it now |
| Implementation approved | approved, cycle closed, no handoff turn is due; finish the project's own close-out; do not start another phase unless the arbiter asked |
| Roadmap run complete | complete, no handoff turn is due |
| Any other result | which review closed, the result, no handoff turn is due |

The phase, type and result are free-form state values (`tagteam state set --result` accepts any
text) and the notice is typed as keystrokes, so line breaks and control characters in them become
spaces: a line break would submit half the notice (reviewer, round 1).

Not in scope: when the notice is sent and to whom (it still wakes the lead, so close-out can
start); headless mode, which sends none; the `command` stored in the state file, which other
surfaces read.

## Files
- `tagteam/watcher.py`, `tests/test_watcher.py`, `docs/how-tagteam-works.md`

## Success Criteria
- No ending except an approved plan sends "act on your turn" (tests, iTerm2 and tmux).
- The approved-plan notice is unchanged (existing tests).
- A line break or control character in a state value never reaches the terminal (tests, both modes).
