# Phase 92: The reviewer lane shows the review

## Status
- [x] Planning: approved round 2 (2026-12-24)
- [x] Implementation
- [x] Implementation Review: approved round 2 (2026-12-24)
- [x] Complete: merged (PR #82, 2026-12-24); the arbiter tried it in Brave and reported that it works

## Summary
The arbiter leaves the cockpit for iTerm2 to "verify what happened", because the reviewer lane shows a
turn's console output. Put the review itself in the lane: the decision, who made it and when, the full
text, and the recorded gate result beside it. Logs stay one action away, folded.

This builds [the direction approved in Phase 90](reviewer-view-direction.md). What it already settles is
not argued again here.

```
┌ codex · reviewer ───────────────────────────────────────────┐
│ ▸ Earlier rounds (1)                                         │
│                                                              │
│ Approved                                                     │
│ Implementation · Round 2 · codex · 12:19:45 PM               │
│ Gate passed · 2915 passed, 7 skipped · eb11200               │
│ Submission   Gate entry                    (links to Rounds) │
│                                                              │
│ Approved at eb11200. Round 1 resolved. An interrupted …      │
│ (the whole entry, never clipped)                             │
│                                                              │
│ ▸ Turn log · done · 24s          or: No captured log         │
└──────────────────────────────────────────────────────────────┘
```

## What is wrong today (read in the code and in this repo's records)
1. **Reviews made in a terminal never appear.** The lane is built only from `/api/activity`, which lists
   processes tagteam ran. For the Phase 91 implementation cycle it holds two gate runs and no reviewer
   turn, so the lane says "No reviews yet" although both reviews are recorded. That is the arbiter's
   normal setup, and probably the largest reason he goes to iTerm2.
2. **A failed attempt can be shown as approved.** `verdictFor()` gives the round's verdict to every
   finished reviewer turn of that round, including a failed one before a retry.
3. **A gate "pass" is not always a pass.** Of the 88 recorded `GATE_PASS` entries, 2 say "gate could not
   complete", so there is no test result. The bounce cap also writes `GATE_PASS` with failures in it.
4. **An answered question still reads as open.** `tagteam rule answer` writes a note and re-arms the
   round, so the last reviewer entry stays `NEED_HUMAN`.
5. **A failed read looks like no reviews.** `/api/rounds` answers an empty list on any error.

## Scope
1. `/api/rounds` gains a derived, ordered review record per round (below).
2. The reviewer lane shows one card per round from that record, with turn logs folded inside it.
3. The reviewer lane opens at the decision and does not follow output unless asked.
4. Missing or failed data is said to be missing, never shown as "no decision".

Not in scope, as Phase 90 decided: a latest-note line, a summary or rewrite of the review text, log
parsing or failure counts, follow-up extraction, unread tracking kept between visits, the watcher tab,
and moving the composer. The lead lane, the checks strip and Needs-you keep their behavior. No change to
the contract, the cycle files, the database or `read_api.STABLE` (`/api/rounds` is not promised there).

## Technical Approach

### Server: one derivation, in Python
As with the Phase 68 headline, the server decides what the record means and the page presents it. New
`cockpit_api.review_record(rounds, status)`, pure, added to the cockpit's `/api/rounds` answer as
`record`. The existing keys do not change, so the Rounds tab and the Saloon are unaffected. The route
uses `rounds_payload()` in cockpit mode instead of its own copy of the read.

```
{"complete": true, "problems": [], "notes_ok": true, "roster": {"lead": "claude", "reviewer": "codex"},
 "reviews": [{"round": 2, "submissions": [{"action": "SUBMIT_FOR_REVIEW|AMEND", "ts": "…"}],
   "events": [{"kind": "decision|question|answer|ruling", "action": "APPROVE", "by": "codex",
               "ts": "…", "text": "…", "state": "open|answered|unknown"}],
   "gate": {"outcome": "passed|failed|allowed|incomplete|unknown", "tests": "2915 passed, 7 skipped",
            "commit": "eb11200", "line": "GATE: …", "ts": "…", "before_amendment": false}}]}
```

- **Who.** Ruling prefix first, then the entry's `updated_by`, then `reviewer` from the cycle's own
  status record (`roster`). If none is known, `by` is null and the page says "reviewer". Never `tagteam.yaml`,
  which names today's roles. A panel entry already carries `updated_by: "<reviewer> panel"`.
- **Text.** The stored text, unchanged. For a ruling or an answer the `[ARBITER … by X]` prefix moves to
  `by`. For legacy rounds with no `entries`, `reviewer_text` and `action` are used, with no time.
- **Questions.** `NEED_HUMAN` and `ESCALATE` are questions. An automatic escalation has no entry of its own:
  the cycle is `escalated` and its last entry is the reviewer's `REQUEST_CHANGES`. That stays a decision,
  and the card adds "Escalated: waiting for you". An `[ARBITER ANSWER by …]` note of the same round answers
  the latest of these before it by time. Only that prefix counts, never an ordinary note. A question is
  `open` only when it is the last event and the cycle is waiting for a human. One with neither an answer
  nor a waiting cycle is `unknown` ("answer not found in the record"). If times are missing or equal, both
  are shown and neither is paired.
- **Gate.** The round's last gate entry. `GATE_BOUNCE` is `failed`. A `GATE_PASS` is `passed` only when
  its first line has the normal `GATE: PASS | …` form and nothing in it says the gate could not
  complete; the bounce-cap wording is `allowed`; anything unrecognized is `unknown` and shows its line.
  `before_amendment` is true when the lead amended the submission after that gate ran.
- **Incomplete record.** `complete` is false, with the reason in `problems`, when:
  - the read raised, or the newest round in the record is older than the cycle's round;
  - the parser skipped a line it could not read. Today it does so silently; `parse_jsonl_rounds()` gains
    an optional collector for the count, and other callers are unchanged;
  - the last entry of the cycle's round, leaving out `AMEND` and `GATE_PASS`, cannot have led to the
    cycle's state:

    | Cycle state | Last entry must be |
    |---|---|
    | in progress, reviewer's turn | `SUBMIT_FOR_REVIEW`; or `NEED_HUMAN`, `ESCALATE`, `REQUEST_CHANGES` re-armed by an answer |
    | in progress, lead's turn | `REQUEST_CHANGES`, `GATE_BOUNCE`; or `NEED_HUMAN`, `ESCALATE` re-armed by an answer |
    | needs human | `NEED_HUMAN` |
    | escalated | `ESCALATE`, or `REQUEST_CHANGES` (automatic escalation) |
    | approved | `APPROVE` |

    A state not in the table is not judged. Where a re-arm needs an answer that is not there, that is a
    missing note, not a damaged record. The rule holds for all 122 cycles recorded in this repo.
  The rounds file is written just before the status file, so a mismatch is read once more before it is
  reported.
- **Notes that could not be read.** `_attach_interjections()` hides a database failure behind empty lists.
  It will report it, and the record says `notes_ok: false`. Then "no answer" means "not known".

### Page: a card per round
A banner-delimited "Phase 92" slice in `cockpit.js`. Cards are keyed by cycle and round and patched in
place. The order stays oldest to newest, as in a terminal: earlier rounds in one closed disclosure, then
the latest decision in full, then the current round's turn if it has no decision yet.

- **Head:** the outcome in words and color ("Approved", "Plan approved", "Changes requested", "Question
  for you", "Escalated", "Answered", "Ruling: approved"). Then type, round, author and local time.
- **Gate line,** separate from the verdict and labeled as the gate's: "Gate passed", "Gate failed", "Gate
  let failed checks through (bounce cap)", "Gate did not complete", or "No gate result recorded" for a
  decided round without one. Followed by the counts and the commit when recorded.
- **Links** to the round's submission, each amendment and the gate entry: they open the Rounds tab at that
  entry, expanded. An open question links to its Needs-you card.
- **Body:** every event in order, whole, as text nodes with line breaks kept, at most 72 characters wide,
  selectable. No clipping.
- **Turn log:** each attempt of the round (the existing activity rows) sits under its card with its own
  outcome and duration, log folded. A failed, lost or interrupted attempt stays visible with its reason.
  With no attempt: "No captured log".
- **Verdicts and attempts:** a verdict goes on an attempt only when exactly one attempt's start and end
  enclose the decision's time. Two matches, no match, or an unknown time put it on none; the decision is on
  the card either way. An attempt without a recorded duration has an unknown start, because
  `_iso_minus_ms()` then returns the end time. An arbiter's ruling is never put on a reviewer's attempt.
  This also corrects the chip in the flat activity list.
- **Not decided yet:** the turn bar already says who is working and for how long. The card for the current
  round says "Review in progress" only while an attempt is running. Otherwise it says "Waiting for review",
  which is also true after the watcher has typed the command into a terminal: that proves delivery only. The lane header stops repeating the headline, except
  for a stalled or lost turn.
- **Incomplete answers never erase what was read.** A complete answer replaces the record. An incomplete one
  (failed request, `complete: false` or `notes_ok: false`) is merged into the last record of the same cycle:
  new events are added, and events it no longer carries stay, with their question still shown as answered.
  The lane then says what is stale and since when, for example "Notes could not be read. The answer shown
  was read at 12:19 PM." The next complete answer removes the warning.
- With nothing read before, it shows what did arrive and "This record is incomplete: 1 line could not be
  read", or "The review record could not be read." "No reviews yet" needs a complete record.
- Answers older than the newest request are dropped. Nothing is carried into another cycle.
- "Show last session" keeps working and shows other cycles' turns below the cards.

### Page: the reader's place
- The lane remains the only scroller. A new card is placed with its first line at the top.
- **Following is off by default in this lane.** It starts only when the reader scrolls to the end of an
  open running log, and stops on scrolling away, folding that log, or the turn ending. The lead lane keeps
  its default.
- **A new decision while the lane is untouched** (no scroll, click, focus or selection in it since the
  shown decision was placed) replaces it as the latest card. This is what someone returning from iTerm2
  wants to see.
- **Otherwise nothing moves.** The new card is added below and the lane's button reads "New decision ·
  Round 2". Pressing it goes to that decision's first line and folds the earlier ones.
- Polling, retries and completion keep selection, focus, open logs and scroll position.
- `aria-live` moves from the whole lane, where it announces log lines, to a small region that announces
  the new decision.

### Existing tests
Several Phase 68b tests use the reviewer lane as the example for "newest block opens by itself" and
"follows by default". Both rules stay for the lead lane, so those tests move to it with the same
assertions. The reviewer lane gets its own tests for the new rules. None is deleted without a
replacement, and the submission will list each one that moved.

## Files
- `tagteam/cockpit_api.py`, `tagteam/server.py`
- `tagteam/parser.py`, `tagteam/cycle.py` (report a skipped line and a failed notes read; nothing they print
  or write changes)
- `tagteam/data/web/cockpit.js`, `cockpit.html`, `cockpit.css`
- `tests/test_cockpit_review.py` (new), `tests/test_cockpit_activity.py`, `tests/test_cockpit_api.py`,
  `tests/test_server_cockpit.py`, `tests/test_parser.py`
- `CLAUDE.md` (architecture note), `README.md`, `docs/how-tagteam-works.md` (what the lane shows), `docs/roadmap.md`, this file
- `docs/phases/lead-composer-keys.md`: records the arbiter's Brave check, made after that phase closed

## Success Criteria
**Record (pytest)**
1. Author: ruling, `updated_by`, cycle roster and unknown, each in that order. After a role swap in
   `tagteam.yaml`, Phase 89's reviews are still Codex's and Phase 90's Claude's.
2. A question, its answer, then a second question in the same round: only the second is open. An answer
   whose note cannot be read gives `unknown`. An ordinary note answers nothing. Equal times pair nothing.
3. Gate: pass, bounce, bounce cap, could not complete, skipped tests, an unknown line, no gate, and a gate
   older than an amendment. The two real "could not complete" entries in this repo are fixtures.
4. Incomplete: a failed read; a record behind its cycle; a damaged `NEED_HUMAN` line under `needs-human`;
   a missing `REQUEST_CHANGES` under the lead's turn; an approval missing from an approved cycle; a damaged
   line in an earlier round. Complete: a new cycle without a review; a gate bounce; automatic escalation,
   and its answer to either role; a question re-armed to either role; a ruling after each kind of stop.
5. Every recorded cycle in this repo's `docs/handoffs/` derives without an error, and no text is lost.

**Page (the shipped page in Chromium, network stubbed)**
6. A terminal review with no activity shows the whole decision, its gate line and "No captured log".
7. A failed attempt then an approved retry: the first stays failed, only the second carries the approval.
   Overlapping attempts, a missing duration and an arbiter's ruling put no verdict on any attempt. A sent
   terminal command reads "Waiting for review", a running attempt "Review in progress".
8. Opening a running log does not move the decision. Following starts only at that log's end, and stops
   on scrolling away, folding and completion.
9. A new decision: replaces the old one in an untouched lane; in a touched one nothing moves, the button
   appears, and pressing it lands on the first line. Selection and focus survive a refresh.
10. A failed refresh keeps the record and says so. Question and answer shown, then a failed notes read:
    the answer stays, marked stale, and a decision that arrives with that read is shown. Recovery clears
    the warning. A first load without notes says the answer is unknown. A damaged first load never says "No
    reviews yet". An older answer arriving late is dropped. A cycle switch shows nothing from the previous
    cycle.
11. Text containing HTML is shown as text. A long path and the longest recorded review (6,554 characters)
    cause no horizontal scroll at 1440, 960 and 420 px.
12. Each control is reachable by keyboard, with a visible focus style.

**By hand in Brave,** against this repo's real records: Phase 91's two rounds beside the terminal that made
them. The submission will say what was not exercised. The measure of success comes later and is the
arbiter's: over the next few reviews, what still made him switch to iTerm2.

## Settled in review (round 1)
One phase; the server derivation is reviewed first. An attempt with a missing time gets no verdict chip.

## Implementation notes
- The record also carries `cycle` (round, state, whose turn) and an `id` per item, the Rounds tab's own id, so the
  page can word an undecided round and link to an entry.
- A ruling settles the question or the automatic escalation right before it, so that is `answered`, not `unknown`.
- An undecided round says "Returned by the gate" after a bounce, and "No decision in the record" when the cycle
  is not waiting for a reviewer.
- A failed `/api/rounds` also leaves the Rounds tab's list as it was, instead of emptying it.
- "No captured log" says "in the newest 50 turns" when the activity list is cut there.
- `applyBlockPolicy()` had only the reviewer lane as a user and is gone, with the round-verdict cache.
- From implementation review round 1: a cycle with no record at all is "missing", not "empty", when the handoff
  state shows it was written to (`_record_expected`), and the page never lets an empty answer replace rounds it
  has shown. The Rounds list is cleared when the cycle changes, not when the next answer arrives. The bounce-cap
  entry's counts are read from its second line, where the gate writes them.
