# Phase 96: A failed Start can be tried again

## Status
- [x] Planning: none. The arbiter asked for these two fixes directly (2026-12-26), so this goes straight to an
  implementation review.
- [x] Implementation
- [x] Implementation Review: approved round 2 (2026-12-26)
- [x] Complete: merged (PR #86, 2026-12-26)

## Summary
Two cockpit defects found during Phase 95 (`docs/cockpit-issues.md`):

1. **A failed Start could not be repeated from the page.** `launch()` refuses a start whose record says
   "failed" unless the request carries `retry`, and the page never sent it.
2. **A missing space** in the idle line: "Nothing in progress.2 phases ready on the Roadmap tab".

## Scope
**In:** the two fixes, their tests, the sentences in the guide and the issues list.

**Out:** any change to what `launch()` accepts, claims or sends; the "at most one message" rule; the
read API promise (`last_failed` is not in `read_api.STABLE`); a release.

## Technical approach
- **Which rows failed.** `last_failed` came from `launch_view()`: the newest start only, and only for 24
  hours. The refusal has neither limit, so a button based on it would be missing on rows that need it.
  `launch.failed_starts()` looks up each startable row by the key `launch()` itself uses. It reads through
  `db.connect_for_read`, so it creates nothing. `launch_view()` is unchanged for the "Now" payload.
- **`can_retry`** is the rule `_attempt()` already applies: true when no turn was recorded, when the turn
  never reached the agent (`_never_ran`), or when the turn in fact succeeded (a retry then only settles the
  record). Otherwise the command was delivered and is never sent again.
- **Which turn is the launch's** (impl review, round 1). A launch stored turn number 1 before the turn
  existed. If the start then failed and the arbiter wrote in that chat, their message was turn 1, a retry
  settled on it, and the phase could never be started. `launch_turn()` now finds the turn by its text, the
  command, in the launch's own conversation. The page, the retry, the "Now" payload and the partial state all
  use it, and no number is stored before there is a turn. Records from older versions are read the same way.
- **The row.** `can_retry` true: the button reads **Try again** and posts `retry: true`. False: no button, a
  sentence that points to the lead chat, and **Copy command** stays.
- **The space** is a text node between the sentence and the link. Inside the button, layout drops it.

## Success criteria
1. Every startable row whose recorded start failed says so, whatever its age and whichever start came last.
2. Try again starts the phase once, through the existing retry path.
3. A command that reached the lead is not offered again.
4. A failure recorded in an earlier state does not mark today's row.
5. The idle line reads as two sentences, measured in a real browser.
6. The arbiter's own message in the launch's chat is never taken for the start.
