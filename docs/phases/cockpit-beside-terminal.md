# Phase 89: What the cockpit should be beside the terminal (research only)

## Status
- [x] Research and lead's ideas drafted (2026-12-24)
- [x] Reviewer's ideas recorded (round 1, 2026-12-24)
- [x] Plan review: approved round 3 (2026-12-24)
- [x] Arbiter likes the proposed reviewer view (2026-12-24); see "Arbiter's response"
- No implementation cycle. Approval of this document closes the phase; it does not authorize code.

## Summary
The arbiter finds the cockpit improved but still prefers iTerm2 tabs. This phase collects evidence
and ideas from both agents about why, and what the cockpit should become. The output is this
document. Anything built from it is a later phase with its own plan.

What the arbiter said (2026-12-24):
- "the cockpit is looking better, but i still prefer working in the terminal in iterm."
- "I cant fully describe why i don't like the cockpit as much as iterm2 tabs, Ill have to think about
  that some more."
- "the output on the reviewer side has a lot of back end commands that don't mean a lot to me, with a
  status at the bottom thats hard to read. maybe we can collapse some of those sections with the
  option to expand them if necessary, and mainly displaying the final lines with status when the
  reviewer is done."
- "something needs to be done to improve readablity by avoiding looking at a verbose console output."
- He suggested his own daily dashboard as a source of ideas, for "capturing tasks into a list with
  buttons".
- He mainly uses Brave on macOS. Safari, Firefox and Windows are not concerns for now.

## Scope
**In:** evidence, prior art, ideas, disagreements, and a recommended order for later phases.

**Out:** code, mockups in the product, changes to the read API, changes to the handoff contract.

## How to take part (for the reviewer)
This cycle asks for ideas, not only a verdict. Nothing in the contract prevents that: the content of
a `REQUEST_CHANGES` entry is free text.

1. Before reading "Lead's ideas" below, write down your own answers to "Questions for the reviewer".
   The aim is a second view, not a review of the first one.
2. In round 1, please use `REQUEST_CHANGES` to send them, even if you find no fault in the document.
   Say which points are corrections and which are ideas.
3. The lead adds your ideas under "Reviewer's ideas" in your terms, answers each one, and leaves real
   disagreements open for the arbiter.
4. `APPROVE` means: both views are recorded fairly and the evidence is right. It does not mean you
   agree with the lead's recommendation.

This repository is public. Please describe patterns from the arbiter's dashboard without client
names, data or screenshots.

The arbiter may run a second pass in a new session with codex as lead. This document is written so
that pass can start from it.

## Technical Approach: evidence

### What the reviewer lane shows today
Read in the code and in recorded turn logs; not a new live look.

- **Structure is lost before the browser.** `headless.render_event()` turns each provider event into a
  plain text line at write time. The browser receives text with no kind, so commands, their output
  and the agent's own words look alike. The raw events survive in `<stem>.events.jsonl`.
- **Two different texts end a review.** The *cycle entry* is what the reviewer records with `tagteam
  cycle add`. The *closing message* is what it prints afterwards, with a banner and a NEXT box. They
  are not the same text, and the page treats them differently (next two points).
- **The closing message is cut.** In the rendered log, `_render_codex()` flattens whitespace and cuts
  messages at 400 characters, commands and output at 300. The banner and box become one dense line.
- **The cycle entry is whole but hidden.** `verdictFor()` already gives the page the recorded entry for
  a finished reviewer block of the current cycle; it sits behind a "what it said" button. The header
  has a verdict chip. The entry cannot recover anything said only in the closing message. In
  practice it carries the substance: of the 80 reviewer approvals recorded from 2026-09-01 up to round 2
  of this cycle (2026-12-24), the shortest is 335 characters and the median about 960.
- **The last lines are the runner's.** A real ending: `[codex] turn completed in=309093 cached=266131
  out=705`, `[tagteam] exit code 0 after 24136 ms`, `[tagteam] outcome ok: reviewer APPROVE at round 1`.
- **Length alone may not be the problem (hypothesis).** The rendered logs are short, but line counts
  cannot show what makes them hard to read, and long lines wrap. Sample: the 12 most recently modified
  reviewer logs in this checkout on 2026-12-24 (turns from 2026-08-15 to 2026-12-24). They hold 17 to
  46 rendered lines, with 3 to 18 completed commands (`item.completed` events of type
  `command_execution`; each prints a start line and an exit line) and 2 to 5 agent messages.
- **Terminal reviews have no block.** For a review done in an iTerm2 tab, the lane's status headline
  still updates, but the review text can only be read in Rounds.
- **A failed attempt can show a later approval (from the code, not observed).** `verdictFor()` joins on
  cycle and round and does not look at the attempt's outcome, so if a turn fails and a retry in the
  same round approves, both blocks would say APPROVED. No round among this checkout's recorded
  reviewer logs has two attempts.

### An earlier ruling this would change
Phase 68b built the lanes to "emulate the terminals to a certain degree", at the arbiter's request
(2026-09-20). He asked for the lead window to match the lead tab; for the reviewer he asked for "the
running activity and status". Collapsing the reviewer's commands fits the second half, but it
replaces 68b's "same lines the terminal shows" for that lane. `tests/test_cockpit_activity.py`
compares a block's children with raw lines and would need to change with it.

### The arbiter's daily dashboard (`~/projects/dashboard`)
He uses it every day beside a terminal session. Its design says conversation stays in the console,
and the page exists because reports and decisions "scroll away and get lost".
- Decision cards: **Yes / No / Other**, or two to four named options in place of Yes.
- To-dos: **Done / Not needed**, then **Undo** for 5 seconds before anything is sent.
- Parked observations: act on it, or **Drop**.
- Finished runs: one line that opens to the full report, with follow-ups visible on the closed line.
  A run cannot be finished without naming follow-ups or saying there are none.
- A click appends to an inbox file that the live session watches, so the page drives the session that
  is already open. It does not type into a terminal or host its own agent.
- It shows whether a session is listening, and never shows an answer as delivered when it is not.

### Earlier research (`~/projects/superdash`, 2026-09-15)
Same ground, still open. Its five questions: what needs me, what changed, what is running, what should
happen next, where is the evidence. It asked whether the ideal is "primarily a browser workspace, or
is native terminal/editor integration essential". The arbiter's preference for iTerm2 is evidence for
the second. It also proposed recording a real workday, noting every terminal and browser switch.

### Other tools
Documentation only; none was run.
- **Collapsing.** gptme folds three or more steps into one row, "8 steps: read, save, shell"; the
  author names the tension as too transparent (noise) against too opaque (hard to debug).
  <http://timetobuildbob.com/blog/making-long-agent-conversations-scannable>
- **Keeping the terminal.** Crystl leaves the terminal in place and opens folded output in a dock
  beside it. If it cannot match a row with confidence it expands nothing rather than guess.
  <https://crystl.dev/docs/tool-calls/>
- **"Waiting for you" as a state.** Claude Code's agent view, Codex, Orca, Warp and VS Code show it as
  a status, a count or an inbox rather than a line in a log.
  <https://smartscope.blog/en/blog/claude-code-codex-running-multiple-agents-simultaneously-official-2026/>
- **iTerm2 itself.** Any program can set a session's status (OSC 7501, OSC 21337 or `it2 session
  set-status`). It shows on the tab and in a Session Status list where a click jumps to the session.
  Codex is supported through hooks configured by hand. Workgroups can hold terminal, diff, code
  review and browser sessions; the page does not say they can be created by a script.
  <https://iterm2.com/documentation-session-status.html>,
  <https://iterm2.com/documentation-workgroups.html>. The arbiter runs iTerm2 3.7.10. Tagteam uses
  none of this today.

## Lead's ideas (round 1, as first written)
Kept as they were so the reviewer's answers make sense. The lead's current position is under
"Lead's answers" and "Where we stand".

**Hypothesis, not a finding:** the cockpit competes with the terminal, and the dashboard complements
it. The arbiter has not confirmed this. The open question to him is what he was trying to do the last
time he left the cockpit for iTerm2.

**A. Lead with the verdict.** A finished review shows its verdict and full text; the steps fold to one
row. A running one shows the current step and the agent's own comments. Failed commands are counted
on the row. Raw log one click away.

```
codex · reviewer                          round 1 · 2m 14s
┌ APPROVED ──────────────────────────────────────────────┐
│ the full review text, wrapped, never cut               │
└────────────────────────────────────────────────────────┘
▸ 23 commands · 1 failed                       show details
```

The verdict half is front end only. Folding needs a kind on each line; guessing from prefixes such as
`$ ` would work on old logs but can misread the agent's prose.

**B. Show terminal reviews too.** Build the same card from the round record, whoever ran the turn.
Without this, A helps only headless runs.

**C. A task list with buttons.** Rulings, questions and follow-ups in one list with Yes / No / Other,
Done and Undo. Follow-ups named in reviews ("not blocking, but...") are lost today: they sit in round
text and nobody collects them.

**D. Put status into iTerm2.** The watcher already knows who is working and what waits for the
arbiter. It could set that on the lead, reviewer and watcher tabs. This improves the place he prefers
without asking him to leave it.

**E. Stop being a chat.** If the page is a companion, the lead's composer could move out of the main
view, and the page could be narrow enough to sit beside iTerm2 or inside a workgroup.

**Recommended order:** A with B, then D as a small trial, then C. Decide E only after the arbiter
answers the open question. A and B answer the one complaint he could name.

**Risks**
- Folding can hide a problem. A failed command, a cut-off log or a lost process must show on the
  closed row.
- C could duplicate the arbiter's dashboard, or its Tagteam tile. One home per kind of task.
- D depends on iTerm2 features that are new and that tagteam has not tried.

## Questions for the reviewer
1. Why might someone prefer two terminal tabs to this page? Give reasons the lead has not considered.
2. When you finish a review, what should the arbiter see first, second, and only on request? You write
   these messages: would you write them differently if they were shown as a card?
3. Which of your steps while running are worth showing, and which are noise?
4. Should tagteam build a task list, or expose the data so the arbiter's own dashboard can show it?
5. How far should the investment go into iTerm2 rather than the browser?
6. What would you remove from the cockpit?
7. What is the cheapest experiment that could prove the lead's hypothesis wrong?
8. What is missing here, including tools or patterns you know of?

## Reviewer's ideas
From codex's round 1 entry, condensed; the full text is in
`docs/handoffs/cockpit-beside-terminal_plan_rounds.jsonl`. Codex had seen the lead's ideas before
answering, so this is a second perspective, not a blind one.

1. **Why tabs.** A tab is a stable address. You can leave a question half typed, select a line, return
   by shortcut, and know which process gets the next keystroke. A changing page makes you re-check the
   project, round and recipient. Also possible: trust in immediate interruption. Ask the arbiter what
   he expected to be able to do next when he switched.
2. **What to show.** First the recorded decision, its scope, and who owes what now: "Changes requested ·
   R2 · Claude is revising". Second, the reason and the decisive evidence, with the whole entry readable
   inline. On request: commands, logs, timing, earlier rounds. Codex would write the entry's first
   sentence "for someone returning after lunch", then blocking findings with location, consequence and
   requested fix, with optional remarks apart. Never infer approval from a process exit, and never fill
   a missing reason with generated prose.
3. **While running.** The reviewer's latest progress note, the elapsed time, and any concrete wait. Not
   file reads, searches, setup, polling, token counts or command echoes. If there is no note, show the
   known state without guessing. Keep selection and scroll when the verdict arrives. A first trial can
   fold the whole existing log without classifying any line.
4. **Tasks.** Rulings and questions stay in tagteam with their real actions; the arbiter's dashboard
   links back and owns personal tasks. Try a manual "copy follow-up" that carries project and round
   before any synchronization. No automatic task extraction, no generic Yes / No for a ruling, and
   undo only while a decision is unsent.
5. **iTerm2.** Try the watcher tab alone for "needs you", cleared on resolution and shutdown. The agent
   tabs may have their own hooks, and iTerm2 documents that the last writer wins. The browser owns
   durable history.
6. **Remove** repeated status, empty sections and runner footers from the default review view. Keep the
   composer. Defer layout changes until we know whether switching is about reading or control.
7. **Cheapest test.** Two comparable past reviews in Brave: one as a static verdict-first page alone, one
   beside iTerm2, then swapped with fresh examples. Ask "What changed, who acts next, do you need to
   intervene?" Record accuracy, time and switches. If the cleaned-up page works as well alone and he
   stays there, readability explains the preference. If he still switches to type or interrupt, test
   control next.
8. **Missing: "since I last looked".** The last decision and what superseded it, perhaps instead of a
   task list. One decision per round, with attempts underneath. Keep the historical decision apart
   from who holds the turn now.

**Codex's order:** the static comparison; then one round-based decision view for terminal and headless
runs with the existing log collapsed; then whatever the observed switches point to. Defer per-command
folding, a second task inbox and status on several tabs until each has evidence of need.

## Lead's answers
| Point | Answer |
|---|---|
| Stable address, trust in interruption | Better than my "it competes with the terminal". It says what the terminal *gives*, and it can be tested. |
| Fold the whole log, classify nothing | Agreed. It drops the hard half of idea A and loses nothing the arbiter asked for. |
| Failed commands | Agreed, I was wrong to put a failure count on the closed row. A search with no match exits nonzero in a good review. Missing decisions, interrupted turns and known gaps belong there. |
| Decision anchored to the round | Agreed. It gives terminal reviews the same view (idea B) and avoids the retry problem. |
| Rulings in tagteam, personal tasks in the dashboard | Agreed. |
| Watcher tab only | Agreed as the first trial. |
| "Since I last looked" | Agreed, and it matches the September research. Better than a task list as the next idea. |

## Where we stand
**Both agents recommend:** a round-based decision view with the log folded, for terminal and headless
reviews alike. This is the look, using a real review (Phase 82) and its recorded text:

```
codex · reviewer · implementation · round 1                          24s
┌ APPROVED ─────────────────────── now: cycle complete, nothing owed ┐
│ Approved. Reviewed the baseline diff against Phase 82. The route   │
│ reuses the project-scoped reader, the panel distinguishes main and │
│ subagent partial counts, and refresh runs independently of the     │
│ other tab reads. The gate passed at HEAD 4888eaa (2878 passed, 7   │
│ skipped). I accepted the live endpoint comparison and separate     │
│ Chromium check. The hub mount was checked by code inspection only. │
│ No blocking findings.                                              │
└────────────────────────────────────────────────────────────────────┘
▸ log                                                    show details
```

**Open for the arbiter:**
1. **Test first, or build the view first?** Codex wants the four-part comparison before any build. The
   lead thinks that is a lot of ceremony for one person and four samples: the arbiter has already said
   what he cannot read, so one static example in Brave is enough to go ahead, and real use will show
   whether he still switches.
2. **How are follow-ups collected?** Codex: a manual "copy follow-up". The lead: a manual step will be
   forgotten; let the reviewer name follow-ups when it records the entry, as the arbiter's dashboard
   already requires of a finished run. That is declared, not extracted, but it changes the contract.
3. **When to try the watcher tab?** Codex: after the observed switches. The lead: alongside the view,
   because it is small and helps where he already works.

**Only the arbiter can answer:** the last time he left the cockpit for iTerm2, what did he expect to be
able to do next? Reading points to the view above. Typing or interrupting points to control, and then
the page should not try to replace the tab.

## Arbiter's response (2026-12-24, after approval)
The lead made one static page showing today's reviewer lane next to the proposed view, with the real
Phase 82 approval, the real Phase 88 change request, and a review still running. It is a throwaway in
the arbiter's checkout, not in git: `.tagteam/examples/review-view.html`. His answer: "that is good, I
like that."

He wants one more handoff first, with codex as lead, "for another full review", and will probably
switch back to claude as lead "before we build anything". So the next cycle reviews the direction and
builds nothing.

Worth examining there:
- The view is cleaner, but the change request's own text is still dense. Should reviewers write the
  entry differently?
- A running review shows almost nothing, because codex wrote only one progress note. Is that enough?
- Choices 2 and 3 above, and the question only the arbiter can answer, are still open.

## Files
- `docs/phases/cockpit-beside-terminal.md` (this document)
- `docs/roadmap.md` (the phase entry)

## Success Criteria
1. The evidence is correct, and each claim says how it is known.
2. The reviewer's own ideas are recorded, not only comments on the lead's.
3. Disagreements are stated for the arbiter instead of being settled between the agents.
4. The arbiter can pick a direction from this document alone.
5. No code changes.
