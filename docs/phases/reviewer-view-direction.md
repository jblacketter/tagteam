# Phase 90 — Verifying a review beside iTerm2

## Summary

**Plan only. Approval closes this phase. Do not implement or open an impl cycle, even if
the watcher sends its generic implementation prompt.** The plan record is the approval record.

On 2026-12-24 the arbiter answered [Phase 89](cockpit-beside-terminal.md)'s last question.
He switched to iTerm2 to "verify what happened" because the console output is hard to read.
He also wants to hit Enter in the cockpit instead of reaching for Send. These are two concrete
jobs. Keep the terminal and the lead composer. Give the reviewer lane a different reading order
from the lead stream, and make sending a message feel familiar.

My recommendation as Codex lead is to proceed to a separate build plan for the reviewer view.
The arbiter liked the static comparison and has identified the task. I withdraw my earlier
four-way comparison as a prerequisite. A static page cannot tell us whether the reader can
still verify a finding as the next round starts. Test that in real use. For future builds, take
the keyboard change first. It addresses a direct request and has no dependency on the review
data. Then take the reviewer view, including the small server change below.

## Scope

Review the proposed view, the writing it depends on and the surrounding workflow. This document
and its roadmap entry are the entire deliverable apart from handoff records. No edits to the
prototype, product, contract, API, configuration or tests. No role switch or release.

## Technical Approach

### What I saw

I opened the local, untracked `.tagteam/examples/review-view.html` in headless Chromium,
switched through all three comparisons and opened and closed each proposed log. The examples
use historical roles. They do not demonstrate live updates, terminal capture or Brave behavior.

| Example | Keep | Change |
|---|---|---|
| Phase 82 approval | The verdict stands out immediately. I can read what passed and what was checked only by inspection without opening 26 lines. | Drop “Nothing owed” from the decision. Approval has a scope. A plan can still need implementation and a finished review cannot predict the next turn. |
| Phase 88 changes | The 20 log lines stay out of the way. The entry explains the defect, remedy and limits. | Lead with the lost directory name and the repair. The reader has to get through glyph counts and layout arithmetic to learn the consequence. “Claude is revising” needs live evidence. |
| Running | An elapsed time and eight lines available on demand are enough for this short interval. | “Working”, “Codex is reviewing” and “Reviewing lead's submission” convey one fact. Use the live headline once. The sample time is illustrative. |

At 800 px viewport height the proposed body had 489 px available. The change request fit
at 688 px body width (1440 px viewport), needed 582 px at 448 (960 viewport) and 652 px at
376 (420 viewport). The other two fit at all three widths. A bottom-following log would put
the first line at risk here. Start a newly opened decision at the top. Give the evidence
disclosure a stable, keyboard-reachable place near the heading, with its contents after the
entry. Keep the comfortable line spacing, short measure, paragraph breaks and wrapping of paths.
Allow the header to wrap. Use words alongside color.

### What I would put on screen

Keep project and phase visible in the surrounding page. State review type, round, recorded
author and decision time on the review. A timestamp is more useful than duration when matching
a terminal session. Keep a single current turn bar from the server. Below it, show the latest
decision in full, even when the next review is already pending, with its own round clearly
marked. For example, a possible rewrite of Phase 88 for future authors follows. This is an
editorial example only. Always display the original historical entry verbatim.

> **Changes requested · Implementation · Round 1 · Codex**
>
> **Blocker.** At 360 px the project button can hide the final directory, so two projects
> can look identical. In splitPath and .brand-path, keep the suffix visible and cut the
> middle by rendered width, even below 36 characters.
>
> **Check.** Try ~/ followed by 資料/ ten times and 本番, then a longer wide path above
> the threshold. Check the actual suffix, unchanged ASCII behavior and full copied value.
>
> **Evidence.** Layout inspection indicates the 34-character tail exceeds 332 px.
> Chromium could not start for my probe. I accepted the gate at 2d5c8d9 (2,842 passed,
> 7 skipped). Criteria 3–4 remain open.

Recommend a writing habit now. Start with impact and action, separate independent blockers,
then give evidence and limits. For approval, name the decisive check and any untested surface.
For a question, put the actual question first. Omit empty sections. Keep optional work separate.
No mandatory template, generated synopsis, sentence splitting or rewriting stored text. Old
dense entries still need to be readable and selectable in full. Render as inert text.

### Trust and continuity

1. **Read the round first.** In `tagteam/data/web/cockpit.js`, `loadFeed` already reads the
   entries independently of whether a reviewer process has a block. Build one review per
   project, phase, type and round. Ordinary entries can lack
   `updated_by` (see `cycle.add_round`'s metadata branch). Give the ruling prefix priority,
   then entry-level `updated_by`, then the original role holder from the cycle status file.
   The rounds response needs to gain that historical lead/reviewer roster. If unknown, show
   the role alone. Today's YAML would miscredit Phase 89 to Claude. Use legacy
   reviewer text/action where available. Keep previous rounds one disclosure away and preserve
   the existing session boundary. Link to the matching submission and amendments in Rounds
   so the reader can check what was under review. Keep Rounds as the full chronology.
2. **Preserve who decided.** `applyRounds` retains the last reviewer entry. In `cycle.add_ruling`
   an arbiter ruling also occupies that role. Show the effective decision with explicit
   attribution and keep the earlier question or escalation in order underneath. Use the same
   ruling recognition as the feed. Attribute a panel result to the panel, preserve lens
   failures and leave gate and lens activity in Checks. Point outstanding human decisions to
   Needs-you. In contrast, `controls.rule` stores an answer as an `[ARBITER ANSWER by …]`
   interjection and rearms the same round. Pair it with the preceding open question in that
   round, show the answer and mark the question answered, preserving later questions. Keep
   delivery and present turn separate. If ordering is ambiguous, show the records together
   without guessing a pairing. Ordinary notes cannot resolve questions.

   Put a separate gate line beside the verdict using the same round's gate entry. Show the
   recorded outcome (including failed checks allowed through at the bounce cap), test counts
   and checked commit where available, with details in Checks. Label missing evidence “No gate
   result recorded” when the round is available. Keep a reviewer's test claim in their words.
   Never turn a gate pass, an exit code or a closing message into approval.
3. **Separate attempts from decisions.** `verdictFor` can paint the same round's approval on
   a failed retry predecessor. Nest attempts with their own outcomes, times and disclosures.
   A failed first attempt stays failed even after approval. Keep visible warnings for lost or
   interrupted attempts and known gaps. Call it “Turn log” or “Rendered log”, since provider
   text can already be flattened and shortened. Show known truncation and distinguish a
   retained tail from the whole record. No command failure count, raw event viewer, parsing
   shell prefixes or new stream format. With no matching log, show the entry alone and a
   quiet “No captured log” where useful. Never invent a terminal transcript or duration.
4. **Quiet is acceptable.** Use `cockpit_api.headline` and its age, including sent, held,
   stale, lost and waiting states. A sent terminal command proves delivery only. Keep the
   running log available in one action. Skip “Latest note” in the first build because rendered
   lines lack reliable kinds. Add it later only from an attributable source if real waits
   prove confusing. No forced chatter, activity guesses or fabricated percentage.
5. **Respect the reader.** Preserve selection, focus, disclosure state and position through
   polling, retries and completion. When someone is reading an earlier item, offer “New
   decision · R2” to jump explicitly. Keep the lane as the single scroller with following off by
   default for the reviewer lane. Opening a log alone never moves the reader. Follow only
   after the reader explicitly goes to the end of an open running log. Stop on scroll away,
   collapse or completion. Leave the lead lane's default unchanged. Drop late responses across cycle
   changes and older responses within a cycle. On failed refresh retain same-cycle evidence
   marked stale. `cockpit_api.rounds_payload` can return an empty list on error. Treat missing
   expected data as unavailable, never proof of no decision. Don’t carry old evidence into a
   new cycle or invent a reason for missing data.

### Decisions on adjacent work

- **Follow-ups.** Try an optional “Follow-up” paragraph written by the reviewer and manual
  selection into the personal dashboard. Include project and round when copying. This makes
  the item easy to find without imposing a new contract. If items are forgotten, first check
  whether they went unnamed or uncopied. The former argues for declared follow-ups, the latter
  for a copy action with provenance. Keep actual rulings in Tagteam. Drop a duplicate inbox,
  task extraction, generic decision buttons and undo after delivery.
- **Watcher tab.** Defer. A tab signal helps missed calls for attention and does little for
  verification. If missed calls recur, try only the watcher tab for “needs you”, clearing on
  resolution and shutdown. Leave agent tabs alone. Defer moving the composer, a global layout
  redesign and persistent unread tracking. First try the previous decision alongside current
  state and an explicit jump when it changes.
- **Keyboard.** The lead textarea currently accepts Cmd/Ctrl+Enter in `cockpit.js` and hints
  it in `cockpit.html`. Make plain Enter send there, Shift+Enter insert a newline, and keep
  the existing shortcuts and Send button. Show the new hint before first use. Leave paste,
  input method composition (including candidate confirmation), other fields and ruling forms
  alone. Route click and keys through the same eligibility check. Suppress repeat, empty,
  busy and duplicate sends including while creating the first conversation. Today the draft
  can remain editable with Send disabled and the key handler calls `sendLead` directly.
  Preserve drafts on refusal or error, avoid clearing newer edits on success and retain focus.
  Never queue a blocked Enter for later. Verify one request per intentional send in Brave.

## Files

- `docs/phases/reviewer-view-direction.md`
- `docs/roadmap.md`

## Success Criteria

Approval means the direction, tradeoffs and evidence are clear enough to choose future work.
All three examples, both arbiter comments and all three Phase 89 choices are addressed.
Approval ends this documentation phase. No implementation is authorized.

For a later build, use the following checks in Brave on macOS at normal and split widths,
plus reproducible Chromium coverage. These are proposed checks, not results from this review.

- On a terminal approval and a headless change request, identify the scope, blocker or basis
  for approval, verification limit and current owner without opening a log. Find the submission
  and open any available attempt log with the keyboard. Check a long path and a long paragraph.
- Follow a quiet turn through failure, retry and approval, then an escalation through a ruling.
  Verify authorship, visible failures, stable reading position, stale refresh and cycle switch.
  Answer a question in the same round, then ask another. Only the second should be open.
  Swap roles after completion and verify historical names. Compare the gate line to a real
  gate record, a bounce-cap exception and a round without a gate. Open a live log and check
  it follows only after deliberate navigation to its end. Check a paused terminal dispatch
  separately from a live headless process.
- On the next few real reviews ask what still required a terminal switch. A switch to inspect
  an exact command is a useful escape route. A switch to discover the verdict, its evidence
  limits or who acts next means the view still needs work.
