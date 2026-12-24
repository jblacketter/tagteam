# Phase 94: Since I last looked

## Status
- [x] Planning (approved round 2, 2026-12-24)
- [x] Implementation
- [x] Implementation Review (approved round 2, 2026-12-24; gate: 3,122 passed, 7 skipped at `4d90491`)
- [x] Complete (merged as PR #84; the arbiter tried it in Brave before the merge and reported that it works)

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
- Old markdown cycles (before the JSONL round files). Nothing writes them any more.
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

### 3. The mark is a position in each cycle's record, not a time
A time cannot carry this. An entry is stamped before the writer lock is taken, so two writers can append out of
order; clocks roll back, times can be equal, and a git pull brings in old ones. A cycle's round file is only ever
appended to: in all 291 committed versions of this repo's 125 files, each one continues the last. So the mark
says how far each file was seen, and **times are only used for words and sorting**.

`localStorage`, key `tagteam.cockpit.seen:<project folder>`:
`{at, cycles: {"<phase>_<type>": [born, line]}}`
- `line`: the last line acknowledged in that file (its physical number, so a damaged line does not shift the rest).
- `born`: the first entry's recorded time, as the exact text, compared and never parsed. `cycle init` on an
  existing phase starts the file over; then `born` differs and the whole new record is news.
- `at`: when Got it was pressed, for the words only.
- The project folder is in the key because the hub serves several projects from one address.

**Got it marks only what was shown.** For each cycle in the shown list it stores the line the server says that
answer reached (`through`). Everything else keeps its old mark. So a cycle beyond the limit, an unreadable one,
or an entry recorded a moment ago stays news without any special rule.

**Merging.** Got it reads the stored mark again, then per cycle keeps the larger line for the same `born`. A tab
with an older list therefore cannot move a mark back or hide anything, whichever tab writes last. If two writes
do collide, or the `born` values differ, the worst case is that something already seen shows again. The
`storage` event only makes the other tab redraw; nothing depends on it.

**First visit.** The current end of every readable cycle is the baseline, and the row says "Reviews from now on are
listed here."
- No cycles yet: the baseline is empty, and the first decision ever recorded is news.
- The first request failed: no baseline is stored, the row says it could not read the records, and the next
  refresh tries again.
- Some cycles could not be read: the others are stored. An unread one has no mark, so once it can be read its
  whole record is news. Too much is shown rather than something hidden.

A stored mark that is damaged is a first visit, and the row says that the position was lost. Without storage the
row says it cannot remember. Neither raises an error.

**Limits, to state in the docs:** another browser or port has its own mark. A file replaced by an older copy of
itself (another branch checked out) shows nothing until it grows past the mark again.

### 4. The server derives, the page presents
`GET /api/since` in `cockpit_api.since_payload()`, in two steps:

1. **Without a query: the index.** `cycles`: `{id, born, lines, last, ts, damaged}` for every cycle in `docs/handoffs/` or
   `.tagteam/legacy/` that has news in it, where `last` is the line of its newest reviewer entry that is not an
   arbiter's ruling. `cycles` also carries those without any (`last: 0`), for the baseline. `problems` names each
   file that could not be read. A plain read of the files: 0.04 s for 125 cycles here, so no cache.
2. **`?cycles=<id>:<line>/...`: the news after those lines.** The page asks only for cycles whose `last` is past
   its mark, newest first by `ts`, at most 20 phases. The answer has per phase `phase`, `text` (the sentence),
   `problems`, and per cycle `id`, `born`, `through` and `events`: `type`, `round`, `kind`, `action`, `by`, `ts`,
   `state`, `answered_by`, `id`, and the first line, at most 160 characters. Bad ids or lines: 400.

- **More than 20 phases:** the row says "+ 6 more phases", and Got it brings up the next ones. None is skipped.
- A last line without its line end is still being written. It is not counted in `last` or `through`.
- A damaged line inside the shown range is named in that phase's `problems` ("1 line could not be read"). Got it
  does move past it, because the reader was told.
- What the entries mean comes from `review_record()`, as in the reviewer lane. Nothing is derived a second time.
- The full texts are not in the answer. Details reads them from the existing `/api/rounds/<cycle>` by entry `id`.
- Not added to `read_api.STABLE`.

**This read writes nothing.** `_read_cycle()` today goes through `db.connect()`, which creates and migrates the
database. `/api/since` reads the round and status files directly (`read_status` already takes `FILES_ONLY`) and the
arbiter's notes through `db.connect_for_read()`, which opens an existing database read-only or says why not.
`_attach_interjections()` gets an optional connection for that; its other callers do not change. When the notes
are not available, for whatever reason, a question's answer is **not known**, which is different from "not
answered" and from "answered" (section 5).

### 5. The words
One sentence per phase, plan before implementation, each from its entries after the mark, in the file's order:

| Entries after the mark | Words |
|---|---|
| approved | "plan approved" / "implementation approved (round N)" |
| sent back k times, then approved | "sent back once / k times, then approved (round N)" |
| sent back, nothing after it | "sent back (round N)" / "sent back k times (round N)" |
| question or escalation, open | "a question is waiting for you" / "escalated to you" |
| the same, answered by a note (`rule answer`) | "asked you a question, answered" / "escalated to you, answered" |
| the same, closed by a ruling (`rule approve`, `rule request-changes`) | "asked you a question, ruled on" / "escalated to you, ruled on" |
| the same, answer not in the records, or the notes not available | "asked you a question" / "escalated to you" with no claim about the answer |
| an entry with an action not listed here | the action's own name, never dropped |

`review_record()` says "answered" for both kinds of answer, so `answered_by` (`note` or `ruling`) is taken from the
event that settled it, in that same function.

If several apply, an open question comes first; otherwise the newest outcome, with the earlier ones counted.
A later ruling or approval by the arbiter shows as the outcome but does not by itself make a phase news.

### 6. Details
- Lists each entry: time, phase and type, round, the word used by the reviewer card, who, and the first line.
  Pressing one shows the full text in place, with no jump to another tab: the Rounds tab holds only the current
  cycle.
- While Details is open the list does not change under the reader. New entries show as "2 newer" with a button.
  Got it marks only what the list shows (section 3), so the newer ones remain.
- A text that cannot be read says so and can be tried again.

### 7. Refreshing
Asked for on each page refresh, outside `refreshAll`'s own wait, one request at a time, late answers dropped (the
Sessions panel's pattern). A failed request keeps the last text and adds "could not refresh". It never turns
into "Nothing new".

## Settled while building
- The index also carries `lines` (the end of the file, for a first visit) and `damaged` (the last damaged line), so
  a damaged line is reported even when no new review follows it. Ids are separated by `/`, which no file name has.
- If a file was started over between the two requests, the page drops the answer and asks again from line 0.
- Below 700 px the row has two lines, still at a fixed height. In one line only a few letters of text would fit.
- The "2 newer" button is in the row beside Details, so it moves neither the open list nor the lanes.
- A press that the browser cannot save keeps the news and says so.
- The plan said "creates no file". SQLite's own list of readers (`-shm`) may be touched when it already exists.

## Files
- `tagteam/cockpit_api.py` (`since_payload`, `answered_by` in `review_record`), `tagteam/server.py` (the route),
  `tagteam/cycle.py` (an optional read-only connection for the notes)
- `tagteam/data/web/cockpit.html`, `.css`, `.js` (a banner-delimited "Phase 94" slice)
- `tests/test_cockpit_since.py` (new): the derivation, the route, and the shipped page in headless Chromium
- `README.md`, `docs/how-tagteam-works.md`, `CLAUDE.md`, `docs/roadmap.md`

## Success criteria
1. After a plan approval, one send-back and an approval in another phase than the current one, the row says so
   in one line, and each full text opens from Details.
2. Nothing but Got it clears it: not a reload, focus, scrolling, or a tab in the background.
3. Got it never hides something that was not shown: an entry recorded after the last refresh, the 21st phase, a
   cycle that was unreadable and recovers after a newer decision elsewhere, or an entry whose time is equal to,
   earlier than, or within the same millisecond as one already seen.
4. News arriving does not move the lanes, a scrolled log or an open Details list.
5. First visit, a first request that fails and then works, no records, no storage, a damaged mark, a failed
   request and an unreadable cycle each say what is the case. None of them reads as "Nothing new".
6. Two projects in the hub keep separate marks. A tab that acknowledges an older, frozen list after another tab
   went further leaves the further mark in place, also after a reload and without a `storage` event.
7. The words match the table for every row, and over all of this repo's recorded cycles no entry is dropped.
8. The row fits at 420, 960 and 1440 px with no sideways scrolling, and works by keyboard. New text is announced
   once, politely.

9. A cycle started over with `cycle init` is news again from its first decision.
10. `/api/since` creates no file, in a project without a database and in one with it, and never migrates an old
    one.

## Verification
- pytest for the derivation, including real cycles copied from this repo; the shipped page in Chromium with a
  stubbed network; guards broken one at a time.
- Headless Brave on a scratch copy with real records written while the page is open.
- The gate's run is the full-suite run on record. The arbiter then tries it before the merge.

## How to judge it
After a few real returns to the page: did the row answer "what happened?" without opening anything else, and was
Got it ever a chore? If it is, the next change is what clears it, not more content.
