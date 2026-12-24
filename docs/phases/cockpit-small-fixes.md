# Phase 93: Two small cockpit fixes

## Status
- [x] Planning: approved round 1 (2026-12-24)
- [x] Implementation
- [x] Implementation Review: approved round 2 (2026-12-24); gate: 3,041 passed, 7 skipped at `62d88f8`
- [x] Complete: merged (PR #83, 2026-12-24)

## Summary
Two known gaps, asked for by the arbiter on 2026-12-24, before the ideas from the cockpit research:

1. **A pre-check's chip opens its log.** Today it opens one line saying "A pre-check keeps no turn log".
   That is true of `.tagteam/turns/`, but the gate writes its whole test output and its verdict to
   `.tagteam/gates/<stem>.log`. The page has no way to read it. This closes the part of Phase 68b's
   criterion 4 that was left PARTIAL.
2. **The New button says what went wrong.** `btn-lead-new` reads `r.body.conversation.id` unchecked. A
   cut-off answer raises an error, and a request that never gets an answer is an unhandled rejection. Both
   show nothing (`docs/cockpit-issues.md`, found in the Phase 91 review).

## Scope
**In:** the two fixes, their tests, and the sentences in the docs that describe them.

**Out:** streaming a running pre-check (the gate writes the test output only when the tests end; changing
that is engine work), the scope file list (it is in `tagteam gate status`, not in the log), any change to
what the gate records, the reviewer card, chat changes beyond New, and the research ideas (next, after this
merges).

## Technical approach

### 1. The pre-check's log
**Server (`cockpit_api.py`).**
- `gate_log_path(project_dir, stem)`: `.tagteam/gates/<stem>.log` under the same rules as
  `turn_log_path()` (validated stem, no separators or traversal, the resolved file must sit directly in that
  folder). The two share one helper, so there is one set of rules.
- `/api/tail?stem=…&kind=gate` reads it. The kind is explicit: nothing guesses a folder from a name, and a
  request without `kind` behaves exactly as today. `events=1` has no meaning for a gate and is ignored.
  A missing file returns the usual empty answer with a message.
- `/api/tail` is not in `read_api.STABLE`, so the promised contract does not change. No new route, no
  database read.

**Page (`cockpit.js`).** A pre-check's block in the checks strip and in the activity list:

| The run | What the block shows |
|---|---|
| running | "The test output appears here when the pre-check ends." No request. |
| finished, log found | the log, scrolled to its end, where the verdict is; the existing 2,000-line cap and its note |
| finished, no log (runner died, or an old row without a stem) | "This pre-check left no log.", with the recorded reason if there is one, and where its entry is |
| the read failed | "The log could not be read.", and closing and opening the chip tries again |

- **A block left open while the run ends** must swap the waiting sentence for the log by itself. The
  sentence is therefore not stored as if it were log output, which is what stops a later read today.
- The existing guards stay: a late answer for a folded or re-opened block is dropped (`rec.gen`), an
  unselected chip holds nothing, and a gate never asks for a stream.
- The chip's tooltip and `NO_GATE_LOG` change to match.

### 2. The New button
- One helper asks for a chat and answers with an id or with a reason. The New button and the composer's
  first send both use it, so there is one check and one set of words. The composer's behaviour does not
  change.
- Three failures, each a toast: refused (the server's own message), no answer, and an incomplete answer.
- After no answer or an incomplete one, the chat **may exist**. The message says so, the chat list is read
  again, and the current chat stays selected. Nothing is retried by itself.
- The button is disabled while its request is out, so a double click makes one chat. It is always released.

## Files
- `tagteam/cockpit_api.py`, `tagteam/server.py`
- `tagteam/data/web/cockpit.js` (and `cockpit.html` only if the button needs it)
- `tests/test_cockpit_api.py`, `tests/test_server_cockpit.py`, `tests/test_cockpit_activity.py`,
  `tests/test_cockpit_composer.py`
- `docs/cockpit-issues.md`, `docs/how-tagteam-works.md` if it describes the chip, `docs/roadmap.md`

Three existing tests assert the "keeps no turn log" sentence. They change to the new states; the submission
will list them.

## Success criteria
1. Clicking a finished pre-check's chip shows its log, ending in the verdict, for a pass and for a bounce.
2. A block open while the pre-check runs shows the log once it ends, with no click.
3. A run without a log, and a failed read, each say so. Neither looks like an empty pass.
4. A bad stem (separators, `..`, a symlink out of the folder) reads nothing, for gates as for turns.
   A turn's stem with `kind=gate` finds no file, and a gate's stem without it behaves as today.
5. New shows a message for each of the three failures, raises no page error, keeps the current chat, and
   works on the next click. Two quick clicks send one request.
6. The composer's first send passes its existing tests unchanged.

## Verification
- Server: pytest on real files in a temporary project, including the symlink case.
- Page: the shipped page in headless Chromium with the network stubbed, for the states in both sections.
- By hand: headless Brave on a scratch copy of this repo with its real gate logs (a pass and a bounce).
- The gate's run is the full-suite run on record.

## Implementation notes
- `/api/tail?kind=gate` is handled before the "no stem" fallback, so a missing or blank stem never returns an
  unrelated turn. A file that exists but cannot be read carries `error`; a missing one does not.
- A block reads its log once per recorded status. A refresh does not ask again; closing it forgets the read.
- Found while testing: the activity list, the lanes and the checks strip share one item object, so when a
  running row vanished only the first list's row was updated. All of its rows are now, which an open
  pre-check needs in order to stop saying "appears here when the pre-check ends".
- The New button gets its focus back after its request, because disabling it drops the focus.
- After a pass the log ends in the verdict. After a bounce it ends in the failing output, because the gate writes
  the `GATE: BOUNCE` line above a repeat of that output; the chip carries the word "bounced". Criterion 1 is met
  in that sense, and the gate's file is unchanged.
- From implementation review round 1: the second press of a double click is ignored by its click count, because a
  fast answer releases the button before it arrives. A pre-check without a log file also has its "log" button in
  the activity list, where an older cycle's run is the only way to the explanation.
