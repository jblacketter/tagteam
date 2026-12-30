# Phase 99: One-window mode, where the reviewer's questions reach you (one-window-mode)

## Status
- [x] Plan review: approved round 3 (2026-12-30)
- [x] Implementation (2026-12-30); see "As built"
- [x] Implementation review: approved round 3 (2026-12-30); gate: 3,295 passed, 7 skipped at `f08eb52`

## Summary
The lead's own session runs the reviewer with a new command, `tagteam review`. No watcher and no second
terminal. When the reviewer needs the arbiter, the question appears in the lead's window, the arbiter answers
there, and the answer goes back to the reviewer.

```
lead submits -> tagteam review (background) -> approved          -> lead goes on
                                            -> changes requested -> lead fixes and resubmits
                                            -> needs the arbiter -> question shown here -> answer typed here
                                                                    -> tagteam review --answer Q -> review runs again
                                            -> failed            -> lead shows what was found and stops
```

It builds design B of Phase 97 (`docs/phases/review-evidence-and-one-window.md`), called "the design" below.
Where the two differ, this document wins. Arbiter request, 2026-12-30. Opt-in; three terminals stay the default.

## The requirement the design missed
The arbiter, 2026-12-30: "sometimes the reviewer can stop the process by requiring the human arbitrator to make a
decision [...] i need to see the reviewer console to answer the question, because it doesn't send it back over to
the lead. If we hid the reviewer then the handoff would be stuck."

What the record shows: the 133 round files in this repository hold 274 reviewer verdicts and **no** `NEED_HUMAN` or
`ESCALATE`. The questions the arbiter has answered were therefore never recorded. They were typed in the
reviewer's console only.

In a headless turn, such a question ends the process normally with nothing recorded. Today the engine calls that
`no_round`, writes the pause marker and names a log file. `tagteam rule answer` then refuses, because the cycle is not
`needs-human`. So both ways of asking have to work:

| The reviewer | Today, headless | After this phase |
|---|---|---|
| records `NEED_HUMAN` or `ESCALATE` | the cycle waits for `tagteam rule` | the same, and the lead's window shows the full text |
| only says it in its last message | "failed", paused, the text is in a log | the lead's window shows that message in full, and it can be answered |

## Scope
**In**
1. `tagteam review`: runs the owed reviewer turn once, prints the result, exits.
2. `tagteam review --answer`: delivers the arbiter's answer, whichever way the question was asked, and runs the review again.
3. `tagteam review --question`: prints what is waiting for the arbiter. For a new session, or after a closed window.
4. The review limit and `--allow-one-more`.
5. The setting `reviewer_runs: inline`, and the contract text for the lead.
6. One more instruction in the headless reviewer's prompt: record a question, do not only say it.

**Out**
- Quickstart and README. After a trial on this repository.
- Reviewer panels: refused. The automatic escalation brief: `tagteam brief --generate` still works by hand.
- Resuming the same Codex session. Each review, also after an answer, is a fresh process.
- Codex as lead. The command is role-neutral, but whether a Codex session can wait for it is unchecked.
- Any change to how reviewers in their own terminal ask questions.
- Contract wording A1 of Phase 97. A separate trial.

## Technical Approach

### 1. The command (`tagteam/review.py`, new)
`HeadlessEngine.run_owed_turn()` does the work, as for the watcher, with `retries=0`. Order:

1. Take the per-project watcher lock, then read the state. A running watcher means refusal: it will wake the reviewer.
2. Check everything that needs no slot: configuration, the reviewer's executable and the contract file, the turn.
   With `--answer` to a recorded question the turn is still the arbiter's here. Step 4 hands it to the reviewer.
3. **Claim the slot.** A held slot is a refusal. If a leftover agent holds it, the message names `tagteam cancel-turn`.
4. **Commit**, in one section under the project's writer lock: check state, pause, gate, panel, review limit and question
   id again, then store the answer if there is one. Any refusal here releases the slot and has stored nothing.
5. **Build the prompt.** Today the engine builds it before the claim. It moves behind it, for the watcher too. The watcher's
   `--confirm` question ("Press Enter") stays **before** the claim, so that waiting for a key never holds the slot. Any error
   while building releases the claim.
6. **Last check**, in one section under the writer lock that also marks the slot as starting:
   - dispatch is not paused, and `seq`, turn, phase, type, round and status are what they were after step 4 (so after a
     re-arm, not before it). Otherwise release and start nothing. This is Phase 98's check, moved to the later point;
   - the round file has no entry the prompt does not contain (an `AMEND` leaves `seq` alone). Otherwise build again.

   An `AMEND` after this point arrived during the review, and the output says that the result may not cover it.
7. Start the agent, then classify by what is recorded, not by the process's exit code alone.

| Exit | Meaning | The lead |
|---|---|---|
| 0 | approved | plan: implement. impl: close out and stop |
| 10 | the turn is the lead's | address the changes, resubmit |
| 20 | the arbiter is needed: recorded question, escalation, unrecorded message, or review limit | show it in full, ask, wait |
| 1 | failed. A verdict may or may not be recorded; the output says which | show it, stop, ask |
| 2 | refused, nothing started | say why |

The last line is always one of a fixed set, `review: <result> <phase>_<type> r<N>`, so the lead does not have to
rely on the exit code reaching it. The verdict or question is printed in full, never shortened.

**After a failed run** (timeout, cancel, non-zero exit) the command looks for a reviewer entry on that exact submission:
recorded, not recorded with the process gone, or cannot tell. The first is reported with its text and is not run again.

**A late answer.** The command keeps cycle, round and time of the lead's entry. If the cycle has moved on, it says so and
returns 1.

### 2. Questions
**Recognising an unrecorded one.** Outcome `no_round`, process exit 0, no new entry in the round file, and a non-empty last
message. The message is read whole from the events file (the readable log cuts it at 400 characters):
Codex's last completed `agent_message`, Claude's `result`.

The command does **not** judge what the message means. It prints: "The reviewer ended without recording a verdict. It said:"
and the text. A message such as "looks good, approved" is not a verdict and is never recorded as one. If the message is empty
it is an ordinary failure, exit 1.

**What the arbiter sees.** The lead shows the text verbatim, then may add its own view, marked as its own. The
command also sends a desktop notification, since the arbiter may be elsewhere.

**Every question has an id.** It is printed with the question, and the answer has to name it:
`tagteam review --answer <id> --by <name> "<text>"`, or the text on stdin.

- The id is a short hash of the event and of the number of entries in the round file. The event is the escalation
  event key for a recorded question, and the turn's log stem for an unrecorded one. So two questions in one round differ.
- For that, the stem has to be unique. Today it ends in a time in whole seconds, so two quick attempts in one round share
  it, and their log files too. Every turn's stem gets a random suffix. Nothing in the code reads the parts of a stem.
- An answer to an id that is not the open question is refused, and the open one is shown with its id. That covers a late
  answer to an earlier question. It also covers an `AMEND` after the question: the id changes, and the question is shown again
  with the amendment.

**Where an unrecorded question is kept.** In its own file, `.tagteam/review-question.json`: id parts, cycle, round, log stem,
the whole text, and the id of the pause that came with it. The engine writes it before the pause, under the same writer
lock, when `tagteam review` asks it to. It does not live in the pause marker, so an operator's `pause` or `resume` cannot
lose it. While a question is open, plain `tagteam review` starts nothing, shows it and returns 20. It is open only while its cycle and round are
current, no reviewer entry has followed it, and no answer to it is stored. Otherwise the file is ignored, and the next one replaces it.

**When an answer counts as given.** At one point: when it is stored as an interjection for the reviewer, whose text starts with
`[ARBITER ANSWER by <name> to <id>]`. That happens in step 4, with the slot already claimed. After it, in the same section:
a recorded question's cycle is re-armed (the code of `tagteam rule answer`), an unrecorded one's pause is removed, and the
question is marked as answered. If the process dies between these, the next `tagteam review` finds the stored answer by its id and
finishes them. It does not ask again.

| Result | Output | The lead |
|---|---|---|
| refused before storing | exit 2, `answer: not stored (<reason>)` | says why. The answer may be sent again |
| stored, then the run fails | exit 1, `answer: stored` | **never sends it again**. After `tagteam resume` on the arbiter's word, plain `tagteam review` delivers it |
| sent again anyway | exit 2, `answer: already stored` | nothing |

An interjection is marked as delivered only after a good turn, so a stored answer survives failed runs.

**When a stored answer ends.** Pending notes are selected by phase and type only. So if the reviewer records
`REQUEST_CHANGES` and then exits with an error, the answer stays undelivered and would reach the next round, with its permission.
Therefore:
- The answer's row records what it belongs to, in the existing `observed_state` field: question id, round, and the number of round
  entries when it was stored.
- It is **live** only while the round is the same and no reviewer entry has been recorded after that number. An `AMEND` does not end
  it. One function decides this from the round file.
- Everything that selects notes for the reviewer uses that function: the prompt (engine and panel), the limit's
  permission, the recovery after a kill, and `--question`. An ended answer is in none of them.
- An ended answer is also retired in the table, at the end of the run or in the next step 4. That is bookkeeping. The rule above holds
  if the process dies before it.
- Ordinary interjections and `tagteam rule answer` are selected as today.

**An answer that cannot be loaded stops the start.** Today an error while reading the notes is logged and the turn runs without them.
For `tagteam review`, when the notes cannot be read, or the stored answer is not among them in step 5, nothing is
started: the claim is released, the result is exit 1, and `answer: stored` if one is known to be. Recovery finishes the follow-up steps
only for a live answer.

**In the prompt.** For an unrecorded question the next prompt also carries the reviewer's own earlier message, because the new
process does not know that it asked. A recorded one is in the round tail already.

**Closing the matter instead.** `tagteam rule approve` or `request-changes` works as today for a recorded question. For an
unrecorded one the arbiter answers, for example "approve if that is your only concern", and the reviewer records it.

### 2b. Pauses that do not overwrite each other (`headless.py`, `controls.py`, `panel.py`)
Today a failed turn replaces whatever pause is there, and `clear_pause()` deletes whatever is there. So a pause the arbiter
sets during a review is lost when that review fails, and a check followed by a delete can remove a newer one.

- Every write and removal of the marker happens under the project's writer lock, which is re-entrant and works across processes.
  Every marker gets a `pause_id`.
- **An operator's pause is never replaced by a turn's.** The failed turn is added to it as `previous`, the field that
  `tagteam pause` already uses for the opposite order. This holds for the engine, panels and `cancel-turn`.
- `clear_pause(expect=<pause_id>)` removes only that one. `--answer` and the engine's own retry use it. A marker without an id,
  from an older version, is never removed this way.
- `tagteam resume` reads and removes in one section, and reports the one it removed.
- `--answer` while an operator's pause is there, whether set before, during or after the run: refused in step 4, nothing
  stored. After the arbiter's `tagteam resume`, the question is still open and the same id works.

### 2c. Who may answer
**The lead never answers for the arbiter.** It passes on the arbiter's words from this session. This is a contract rule. The
record says who answered, but the command cannot prove it.

**Asking less often in the wrong way.** The headless prompt gains, for the reviewer: "If you need a decision from the
human, record it with NEED_HUMAN and put the whole question in it, with the options you see. A question that is only in your
last message is not a recorded verdict." This helps headless watchers too. It is an instruction, so the second path stays needed.

**Permission prompts** cannot appear: headless Codex runs with `approval_policy=never`, so a command outside the sandbox
fails instead of asking. What the reviewer says about that arrives like any other message.

### 3. The review limit
After 4 `REQUEST_CHANGES` by the reviewer in one cycle, the next `tagteam review` starts nothing and returns
20. Gate bounces and questions do not count.

- `tagteam review --allow-one-more --by <name>` permits the run it starts, and nothing else. It is checked and recorded in
  step 4. There is no stored permission to go stale. If that run fails, the next one needs it again.
- **An answer is a permission too, for the run that delivers it.** The limit is there so that a cycle does not use allowance
  unseen, and an arbiter who answers has seen it. So a question asked in an allowed review can be answered without a second flag. The
  permission lasts as long as the answer is live (part 2), so a failed run without a verdict does not lose it. It covers nothing
  after that: if the reviewer asks for changes, whether or not that run then ends well, the next submission stops at the limit.
- At the limit the question is shown with one more line: "Answering starts one more review, beyond the limit of 4."

### 4. Stopping it
- TERM, HUP and Ctrl-C end the reviewer and free the slot (the watcher's handlers, shared).
- After an outright kill, Phase 98 holds the slot, and `tagteam cancel-turn` ends the leftover agent.
- `tagteam cancel-turn` during a normal review works, since the slot is an ordinary one.

### 5. Setting and contract
- `reviewer_runs: inline` at the top level of `tagteam.yaml`; absent or `terminal` is today's behaviour. Any other value is
  a config error. If it is there but cannot be read (no PyYAML), say so and do not guess.
- `tagteam review` works without the setting. The setting only tells the lead to use it.
- Contract (`SKILL.md`, both copies), one section: after a submission that leaves the turn with the reviewer, run
  `tagteam review` in the background and act on the result by the table; show questions verbatim; do not `AMEND` or edit files under
  review meanwhile; start of a session with something waiting: `tagteam review --question`. It states that `--answer`,
  `--allow-one-more` and `tagteam resume` are the arbiter's: the lead runs them only when the arbiter has said so in this
  session, and never sends a stored answer again.
- The gate's "next: tell the reviewer" line and the NEXT box say that the lead runs the review.
- `TAGTEAM_READ_ONLY`: `--question` is a read and creates nothing. Everything else is refused.

### 6. Who says what is running
`tagteam watch status` and the cockpit see the watcher lock held. The lock file records mode `review`, and they say "a review is
running" and not "a watcher is running". The cockpit's in-flight card needs nothing new.

## Files
- `tagteam/review.py` (new), `tagteam/cli.py`
- `tagteam/headless.py`: validate one role only, claim before the prompt is built, the commit step, the round-file check, the
  last check, unique stems, the question file, live answers, pause ids and conditional removal, the prompt sentence, reading the last message
- `tagteam/controls.py`: the core of `rule answer` as a function both commands call; `pause` and `resume` under the lock
- `tagteam/panel.py`: its pause and its notes, by the same rules
- `tagteam/watcher.py`: shared signal handlers, the lock's mode in refusals and status
- `tagteam/config.py`: the setting. `tagteam/gatekeeper.py`: the "next" line
- `tagteam/cockpit_api.py`: wording while a review holds the lock
- `tagteam/data/.claude/skills/handoff/SKILL.md` and its copies, `tagteam/data/workflows.md` and its copy, `CLAUDE.md`
- `tests/test_review.py` (new), and the sibling tests of the modules above

## Tests
With a fake agent, real processes and a temporary project:
- **Written first:** a reviewer that only says its question. The full text, longer than 400 characters, is printed; exit 20;
  `--answer` reaches the next prompt together with the earlier message; that run approves; exit 0.
- The same with a recorded `NEED_HUMAN`, and with `ESCALATE`.
- A last message that says "approved" with nothing recorded: exit 20, and no entry is written.
- Two questions in a row. An answer followed by a failed run: the answer is still delivered later.
- `--answer` with nothing waiting, and with a watcher running: refused, and nothing stored.
- **Pauses:** the arbiter pauses during a run that ends with an unrecorded question: that pause is still there, with the failed turn
  as `previous`. The arbiter's pause replaces the turn's between the question and `--answer`, and inside `--answer` just before
  step 4: refused, the pause stays, nothing stored. After `resume`, `--question` still shows it and the same id works. The
  engine's retry does not remove an operator's pause.
- **Ids:** a late answer to Q1 while Q2 is open, for recorded and for unrecorded questions in the same round: refused, Q2 shown. An
  `AMEND` between question and answer: refused, shown again with a new id.
- **Commit:** another process claims the slot between the first checks and the claim: exit 2, nothing stored. A start that fails
  after storing: `answer: stored`, and the next plain review delivers it exactly once. The process killed after storing and before each
  of the follow-up steps: the next review finishes them. The same answer sent twice: stored once.
- **Limit and questions:** the allowed review asks, recorded and unrecorded: `--answer` runs without another flag, also after a failed
  run, and the next submission after a further rejection stops at the limit again.
- **Unique ids:** with a frozen clock, two attempts in one round each end with an unrecorded question: different stems, log files and
  ids, Q2 is open, and the answer to Q1 is refused.
- **Last check:** a pause, and a state change without a round entry, while the prompt is being built: no start, slot free. An
  error while building: slot free. `--confirm` with end of input: nothing was claimed. While it waits, another process can claim.
- **Ended answers:** an answered review records `REQUEST_CHANGES` and exits non-zero. After `resume` and a new submission, the old answer
  is not in the prompt and gives no permission at the limit. The same with the process killed right after the verdict,
  before anything was retired, and with a panel. An `AMEND` leaves the answer live.
- **Notes that cannot be read:** the agent is not started, the slot is free, exit 1.
- `--question` after the first process is gone, for both kinds, and under `TAGTEAM_READ_ONLY`.
- Each exit code. `REQUEST_CHANGES` that the stale-round rule turns into an escalation gives 20.
- A verdict recorded before a timeout, a cancel and a non-zero exit: reported, not run again.
- An `AMEND`, a pause and a new submission between the start steps.
- The limit: stop, one allowed, stop again. Bounces and questions do not count.
- The headless watcher's existing tests, with the prompt now built after the claim.
- Watcher against review, both ways. HUP and TERM end the agent. KILL leaves the slot held.
- Without the setting, the contract's and the gate's texts are as before.

By hand, before the submission, with real Claude Code and real Codex on a scratch project:
- a plan and an impl cycle from one window, with one rejection;
- one task that makes Codex ask, answered in the lead's window;
- closing Claude Code during a review. What it does to a background command has not been checked.

## Success criteria
1. A whole phase runs from one window with no watcher.
2. A reviewer that needs the arbiter never leaves the handoff stuck: the question is shown whole in the lead's window, and
   can be answered there, whether or not it was recorded.
3. Nothing is recorded as a verdict that the reviewer did not record, and no answer is given that the arbiter did not give.
4. Never two reviewers on one submission.
5. An operator's pause is never lost to a failing turn, and never removed by an answer.
6. An answer reaches the question it was given for, or none, is stored at most once, and ends with the reviewer's next entry.
7. Projects without the setting behave as before, apart from the prompt sentence for headless reviewers and the pause rules
   in part 2b, which are a fix for every mode.

## Not known yet
- **Cost.** A fresh review reads everything again, and so does the one after an answer. Compare with an interactive tab with
  `tagteam context` during the trial, before recommending the mode.
- **How often** Codex will record its questions with the new sentence. The second path does not depend on it.

## Decisions taken from the arbiter's go-ahead (2026-12-30)
Opt-in for now. Stop after 4 requests for changes.

## As built
- `tagteam/questions.py` (new) holds what a question is and how long an answer counts, because the engine, the panel and the
  command all need it.
- **Cycle incarnation** (reviewer's note with the approval): questions and answers carry the time of the cycle's first entry, so a cycle
  that was started over under the same name revives neither a question nor a permission.
- "Answered" is not a mark in the question file. It is the stored answer itself, found by what was asked. So nothing can be
  killed between storing and marking.
- A round that is already in the history keeps its answer there, with its round number, as any delivered note does. "Not in the prompt"
  holds for the block of pending arbiter notes, the one the reviewer has to follow.
- The setting is edited by hand. `tagteam config set` works on `block.key` names, and this one has no block.
- If entries keep arriving through three prompt builds, nothing starts and the turn stays owed.
- **A run killed while it hands the turn over** (after a recorded question's answer is stored) leaves the status file ahead of the state file
  or the database. The next `tagteam review` finishes that, under the lock, only for the very question the stored answer belongs to, and
  only while the state is still the one the answer was given in or the finished one. (Review, round 2.)
- **The submission is fixed by the first check.** If anything but an `AMEND` was added before the claim, nothing starts and no answer or
  permission is recorded. (Review, round 2.)
- **Found on the way and fixed:** the engine's retry would have removed an operator's pause when its own was not the one in place.

### Tried with real agents
A scratch project, reviews by real Codex, started in the background from a real Claude Code session, answers by a stand-in arbiter.

| What | Result |
|---|---|
| The plan leaves a decision to the arbiter | Codex recorded `NEED_HUMAN` (2 of 2), the text was shown whole; after `--answer` it approved |
| Told by an arbiter note not to record it | Codex only said the question; shown whole, answered with the same command, approved |
| Impl with a planted bug | `REQUEST_CHANGES` naming the bug, fixed, approved in round 2 |

The complete phase (a question, an answer, a rejection, two approvals) took 4 reviews, 12 to 20 s each on a very small project:
356,175 input tokens, 292,132 of them cached, and 1,734 output. This says nothing about how it compares with an open Codex tab.

**Not tried:** closing Claude Code while a review runs. A stopped and a killed command are covered by tests with real processes.
