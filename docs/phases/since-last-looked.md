# Phase 94: Since I last looked

## Status
- [ ] Planning
- [ ] Implementation
- [ ] Implementation Review
- [ ] Complete

## Summary
The arbiter comes back to the cockpit and has to work out what happened from two lanes that show only the
current cycle. Add one line that says which decisions were made since they last cleared it, with the
reviews behind it one click away.

```
Needs you    Nothing needs you.
Since 2:10 PM   cockpit-small-fixes: plan approved · implementation sent back once, then approved (round 2)
                                                                     + 1 more phase   Details   Got it
┌ claude · lead ───────────────┐   ┌ codex · reviewer ─────────────┐
```

Both agents ranked this above a task list in Phase 89. Codex also advised against tracking what has been seen
until real use shows a need. The arbiter chose it as the next phase on 2026-12-24, so this plan keeps it small
and says how to judge it.

## Scope
**In:** one always-present row in the cockpit, a read endpoint, and the wording for each case.

**What counts as news:** the reviewer's decisions (approved, sent back), questions to the arbiter, and
escalations, in every cycle of the project.

**Out**
- The arbiter's own rulings and answers. They made them. They do change how the question reads.
- Submissions, turns, gate results, jobs and logs. The lanes, checks and turn bar show those.
- Commits, merges and releases. Tagteam runs no git and has no record of them.
- "Nothing needs you" in this row. The Needs you panel directly above says it, from the one place it is derived.
- Notifications, the iTerm2 tab signal, follow-ups, and any mark shared between browsers.

## Decisions

### 1. Only "Got it" clears it
The page cannot know whether anybody is looking. It often stands open beside the terminal while nobody is
there, so visibility, focus and scrolling prove nothing. News therefore stays until the arbiter presses
**Got it**, also news that arrived while they were watching. The row says "Since" and the time they last
cleared it, which is the true statement.

### 2. The row is always there
A row that appears with the first news would push the lanes down while someone is reading, which Phase 92
promised not to do. It is one line of fixed height, cut with an ellipsis, and only its text changes. With no
news it reads, muted, "Nothing new since 2:10 PM". Only the reader's own press on Details changes its height.

### 3. The mark is the newest entry shown, kept in the browser
- `localStorage`, key `tagteam.cockpit.seen:<project folder>`, value `{after, at}`. `after` is the time of the
  newest entry that was **on screen** when Got it was pressed, so something recorded a moment earlier but not
  yet shown stays news. `at` is the time of the press and is used only for the words.
- The project folder is in the key because the hub serves several projects from one address.
- It never moves back. Another tab of the same page follows through the `storage` event.
- First visit: the mark is set to the newest entry there is, and the row says "Reviews from now on are listed
  here." The project's whole history is not news.
- A mark that cannot be read, or lies in the future, is treated as a first visit and the row says so once. With
  no storage at all the row says it cannot remember, and raises no error.
- Limits to state in the docs: another browser, or another port, has its own mark. An entry pulled in by git
  with an older time than the mark is not shown.

### 4. The server derives, the page presents
`GET /api/since?after=<time>` in `cockpit_api.since_payload()`:
- Find the cycles in `docs/handoffs/` with a reviewer entry later than `after` (a plain read of the round files:
  0.04 s for this repo's 125 cycles, measured). Only those go through `_read_cycle()` and `review_record()`, the
  existing derivation of who decided and whether a question is open. Nothing is derived a second time.
- Answer: `latest` (newest entry time, or null), `phases` (newest first), `more`, `problems`. A phase has
  `phase`, `text` (the sentence) and `events`: `cycle`, `type`, `round`, `kind`, `action`, `by`, `ts`, `state`,
  `id`, and the first line, at most 160 characters.
- At most 20 phases. `more` counts the rest and the row says so.
- `after` missing: only `latest`. Not a time with an offset: 400.
- A cycle that cannot be read adds to `problems` and never looks like "nothing new". The full texts are not in
  the answer: Details reads them from the existing `/api/rounds/<cycle>` by entry `id`.
- Not added to `read_api.STABLE`. No database table, no file written.

### 5. The words
One sentence per phase, plan before implementation, each from its entries after the mark:

| Entries after the mark | Words |
|---|---|
| approved | "plan approved" / "implementation approved (round N)" |
| sent back k times, then approved | "sent back once / k times, then approved (round N)" |
| sent back, nothing after it | "sent back (round N)" / "sent back k times (round N)" |
| question or escalation, open | "a question is waiting for you" / "escalated to you" |
| the same, answered | "asked you a question, answered" / "escalated to you, ruled on" |
| the same, answer not found in the records | "asked you a question" / "escalated to you" with no claim about the answer |
| an entry with an action not listed here | the action's own name, never dropped |

If several apply, an open question comes first; otherwise the newest outcome, with the earlier ones counted.
A later ruling or approval by the arbiter shows as the outcome but does not by itself make a phase news.

### 6. Details
- Lists each entry: time, phase and type, round, the word used by the reviewer card, who, and the first line.
  Pressing one shows the full text in place, with no jump to another tab: the Rounds tab holds only the current
  cycle.
- While Details is open the list does not change under the reader. New entries show as "2 newer" with a button.
  Got it marks only what the list shows, so the newer ones remain.
- A text that cannot be read says so and can be tried again.

### 7. Refreshing
Asked for on each page refresh, outside `refreshAll`'s own wait, one request at a time, late answers dropped (the
Sessions panel's pattern). A failed request keeps the last text and adds "could not refresh". It never turns
into "Nothing new".

## Files
- `tagteam/cockpit_api.py` (`since_payload`), `tagteam/server.py` (the route)
- `tagteam/data/web/cockpit.html`, `.css`, `.js` (a banner-delimited "Phase 94" slice)
- `tests/test_cockpit_since.py` (new): the derivation, the route, and the shipped page in headless Chromium
- `README.md`, `docs/how-tagteam-works.md`, `CLAUDE.md`, `docs/roadmap.md`

## Success criteria
1. After a plan approval, one send-back and an approval in another phase than the current one, the row says so
   in one line, and each full text opens from Details.
2. Nothing but Got it clears it: not a reload, focus, scrolling, or a tab in the background.
3. An entry recorded between the last refresh and the press on Got it is still news afterwards.
4. News arriving does not move the lanes, a scrolled log or an open Details list.
5. First visit, no records, no storage, a damaged mark, a failed request and an unreadable cycle each say what is
   the case. None of them reads as "Nothing new".
6. Two projects in the hub keep separate marks. A second tab follows the first.
7. The words match the table for every row, and over all of this repo's recorded cycles no entry is dropped.
8. The row fits at 420, 960 and 1440 px with no sideways scrolling, and works by keyboard. New text is announced
   once, politely.

## Verification
- pytest for the derivation, including real cycles copied from this repo; the shipped page in Chromium with a
  stubbed network; guards broken one at a time.
- Headless Brave on a scratch copy with real records written while the page is open.
- The gate's run is the full-suite run on record. The arbiter then tries it before the merge.

## How to judge it
After a few real returns to the page: did the row answer "what happened?" without opening anything else, and was
Got it ever a chore? If it is, the next change is what clears it, not more content.
