# Phase 97: Two designs for later: evidence-based reviews and one-window mode (documentation only)

## Status
- [x] Designs drafted (2026-12-29)
- [x] Plan review: approved round 2 (2026-12-29)
- No implementation cycle. Approval of this document closes the phase. It does not authorize code.

## Summary
The arbiter asked for two designs on 2026-12-29, "just documentation for the future". Each would be a
later phase with its own plan, started only when he asks.

| | What it is | Lead's recommendation |
|---|---|---|
| **A1** | A few contract sentences: what a rejection must show, and what is worth blocking for | Try it. Almost free, and it may save rounds |
| **A2** | The gate runs a fix's new tests against the rejected code | Do not build yet. Our own record shows no need |
| **B** | One-window mode: the lead's session runs the reviewer itself, with no watcher and no second terminal | Build this first, for convenience. What it costs is still unknown |

What the arbiter said:
- On A: "i am concerned about extra time and token burn so im not sure about this."
- On B: "I like option 2 as well. write that up."

In conversation the lead had ranked A first. Working out the cost and the evidence changed that.

## Scope
**In:** the two designs, their costs, risks and open choices.

**Out:** code, contract edits, config keys, prototypes, any change to how tagteam behaves today.

## Success criteria
1. Statements about current behavior match the code.
2. Costs are measured, or are marked as estimates or unknown.
3. Each design can be turned into a phase plan without redoing the research.
4. The choices only the arbiter can make are listed as such.

---

## Technical Approach, design A: evidence-based reviews

### What the record says
From `docs/research/2026-12-29-review-grading/` (37 rejected implementation submissions whose tests
had passed, out of 95 such submissions, August to December 2026):

- The tests added with each fix were run on the rejected code, then on the fix. In 37 of 37 they failed
  on the rejected code for wrong behavior, and passed on the fix. This holds per rejected submission. It was
  not checked for every single finding in a review.
- 24 of the 37 reviews mention a reproduction. The contract does not ask for one.
- In 37 of 37 the fix changed a Python test file.
- Claude graded 11 of the 37 as edge cases. No person checked the grades.

So most of the good behavior already happens. A rule would protect it, not create it.

### A1. Contract wording
Add to the reviewer's part of the contract:

> For each blocking finding, give a reproduction, or the exact input or state that fails and where.
> Reading the code is enough. Do not run something only to satisfy this rule.
>
> A finding blocks when it breaks a success criterion or a published contract, reports success or a state
> that is not true, loses or exposes data, gets around a safeguard, or would be met in ordinary use. The
> first four block however rare the case is. List anything else under "Not blocking". If nothing blocks,
> approve with those notes.

Add to the lead's part:

> A blocking code defect gets a regression test where practical. If not, say why.

After an approval with notes, the lead fixes a note only if it is small and safe, or records it. Notes do
not open another round.

### A2. Replaying new tests on the rejected code
When a lead resubmits after `REQUEST_CHANGES` on an impl cycle, the gate would:

1. Take the tree of the rejected round from `refs/tagteam/snapshots/` (Phase 56 pins one per submission and
   per `AMEND`, best effort). Use the last one recorded before the verdict. If there is none, skip.
2. Find the test files that changed between that snapshot and the new submission.
3. Build a temporary copy: the new submission's tests, everything else from the rejected snapshot.
4. Run only those files with a command the project configures, then delete the copy.
5. Add one line to the gate entry: `replay: 3 new failures on the rejected code`, `replay: no new test
   fails on the rejected code`, or `replay: not run (<reason>)`.

It would be opt-in and advisory. It never bounces: some fixes are docs, and a test can also fail only
because a name did not exist yet (up to 104 of 400 failures in our replay looked like that).

The hard part is a correct environment per project. An editable install imports the real checkout and not
the copy, unless the command prevents it. Our replay needed `PYTHONPATH` for that.

### What A costs

| | Time | Tokens |
|---|---|---|
| A1, reading the rule | none | roughly 200 per contract read (estimate), on a contract of 21.9 KB |
| A1, reviewer proving a finding | unknown, only on rejections | unknown for the reviews that do not already do it. "Reading is enough" is there to limit it |
| A1, rounds saved | unknown. 11 of the 37 were graded edge cases, but at least two of those would still block (an API that broke its contract, a retry that claimed success), so 9 is a hypothetical ceiling | one review and one lead turn for each round saved |
| A2, replay | median 6 s, slowest tenth 31 s or more, worst 83 s, only on a resubmission after a rejection | none, no model is involved |

The A2 times are 34 of the 37 runs, include making the copy, and ran several at once on the arbiter's
Mac. Building and maintaining A2 is its real cost.

**The trade in A1:** the edge cases in the record were real defects. Fewer rounds means some ship as notes.

### Recommendation for A
- **A1: try it for five phases.** Compare rounds per cycle and reviewer minutes from `tagteam report` with
  the five phases before. Take it out if reviews get slower and rounds do not drop. Five is a small sample,
  so this can show a clear problem, not a small effect.
- **A2: wait.** In all 37 rejected submissions the fix already brought a test that fails on the old code, so
  it would have flagged none of them. Reconsider when a fix is found whose new
  test passes on the broken code, or when other people use tagteam with leads that behave differently.

---

## Technical Approach, design B: one-window mode

### What the user sees
Today the usual setup is three terminals: lead, watcher, reviewer. In one-window mode the user opens
Claude Code in the project and works there:

1. The lead submits with `tagteam cycle init` or `cycle add`, as now. Where a gate applies, it runs inside
   that call, as now.
2. If the turn is now the reviewer's, the lead starts `tagteam review` in the background. That includes cycles
   with no gate. After a bounce the turn is the lead's, and there is nothing to start.
3. Codex reviews in its own process and records its verdict in the cycle, as a headless turn does now.
4. The command ends and prints the full verdict, naming the submission it belongs to. Claude Code wakes the session when a background command
   ends, so the lead carries on: fixes and resubmits, or implements the approved plan.
5. The arbiter can talk to the lead at any time, and is asked when the two cannot settle something.

The three-terminal setup stays, unchanged, and stays the default.

### What exists already
`HeadlessEngine.run_owed_turn()` already builds the reviewer's prompt, claims the turn slot, runs the
agent, enforces the timeout, checks that the round was really recorded, stores usage and writes the
log. Today only the watcher calls it (`tagteam/watcher.py`, headless mode). `tagteam review` would be a
second caller, for one turn. The normal path is mostly wiring. The failure paths below are the real work.

### The command
`tagteam review` runs the reviewer turn that is owed now, once, then exits. It never retries by itself.
The exit code comes from the cycle's **resulting status**, not from the action the reviewer chose, because
a `REQUEST_CHANGES` can be turned into an escalation (the stale-round rule).

| Exit | Meaning | What the lead does |
|---|---|---|
| 0 | The run ended well, the cycle is approved | plan: implement. impl: close out and stop |
| 10 | The run ended well, the turn is the lead's | address the changes and resubmit |
| 20 | The arbiter is needed: escalated, a question, or the review limit | ask the arbiter and stop |
| 1 | **The run failed, and a verdict may or may not be recorded** | show what was found, stop, ask the arbiter |
| 2 | Refused, nothing was started | say why |

**Exit 1 needs care.** A reviewer can record `APPROVE` and then time out, be cancelled or exit with an
error. Today the engine does not look for the verdict in those cases. It reports a failure and pauses. So
after any failed run the command looks at that exact submission and says one of:
- a verdict is recorded: it prints it in full. The turn has moved on, so running the command again refuses;
- no verdict, and the reviewer process is confirmed gone: the arbiter may resume and ask for a new run;
- it cannot tell: nothing may be started until that is settled (see "A killed command").

**A late answer must not act on newer work.** The command remembers which submission it started for: cycle,
round, and the time of the lead's entry. If the cycle has moved on by the end, it says so and returns 1. The
lead also checks that the named submission is still the current one before acting.

### Before it starts
The order matters, because the state can change between two steps:

1. Take the per-project watcher lock, **then** read the state. If a watcher holds it, refuse: that watcher
   will wake the reviewer.
2. Check that it is the reviewer's turn, dispatch is not paused, the gate has decided, no panel applies,
   and the review limit is not reached.
3. Claim the turn slot. A busy slot is a refusal (exit 2), as is every case where the engine starts nothing.
4. Check step 2 again, and that the round file has no new entry since the prompt was built. The engine
   builds the prompt before it claims the slot, and an `AMEND` does not change the state's `seq`. If there is
   a new entry, build the prompt again.
5. Start the reviewer.

The watcher lock only keeps two dispatchers apart. It does not stop other cycle writes, which is why
step 4 exists.

**Gate not run yet.** With `on_submit: false` the gate normally waits for a watcher, and here there is none.
The command refuses and names the way forward: `tagteam gate run`, then `tagteam review` if it passed. One
window works best with `on_submit: true`.

**Panel.** The reviewer panel is run by the watcher. The first version refuses when it applies.

**Read-only.** Under `TAGTEAM_READ_ONLY` the command is refused, like every command that writes.

### Amendments during a review
In this mode the lead does not `AMEND`, or edit the files under review, while the review runs. It holds the
change until the verdict and includes it in the next submission. If the change cannot wait, the arbiter
has the review cancelled, and the command settles what was recorded before anything else starts.

If an amendment is written anyway, the command says that the verdict may not cover it. After an approval,
the lead takes that to the arbiter and does not go on by itself.

### The review limit
Without a person moving the turns, a cycle could use a lot of allowance unseen.

- **What counts:** `REQUEST_CHANGES` entries by the reviewer in this cycle. Not the round number, because a
  gate bounce also uses up a round.
- **When it stops:** suggested after 4. The next `tagteam review` starts nothing and returns 20. Of the 129
  approved cycles whose rounds are stored as JSONL, 5 had 4 or more.
- **How to go on:** `tagteam rule` does not fit, since the cycle has no escalation or question to rule on. The
  arbiter allows one more review with `tagteam review --allow-one-more --by <name>`. It is recorded for that
  one submission, outside the round file, so nobody writes a reviewer entry that the reviewer did not make.
- **When it ends:** the permission is used up when that review starts. If the result is another request for
  changes, the next submission stops again. The count starts over only with a new cycle.
- The lead may run it only after the arbiter has said so in the session. That is a contract rule. The
  command records who allowed it but cannot prove it.

The other way on is for the arbiter to settle it in conversation: narrow the scope, or stop the phase.

### A killed command
This is a gap in today's code that one-window mode would make easier to hit. On macOS and Linux the reviewer
is started in its own session. If the command is killed outright:
- the reviewer keeps running, and can still write its verdict;
- the watcher lock is released with its owner;
- the turn slot is judged by its **owner** (`slot_owner_gone`), so it counts as free and the next dispatcher
  takes it. Two reviewers could then work on one submission;
- `tagteam cancel-turn` does not help, because it needs the owner alive to trust the recorded process.

What the design requires:
1. **A slot with a dead owner is not free while its reviewer may be alive.** Before taking it over, check the
   recorded child process by id and identity. Alive, or impossible to tell, means refuse. That includes a marker
   with no child recorded yet, since the owner may have died just after starting it.
2. **The rule lives in the slot claim itself**, so watchers follow it too. This changes existing behavior and
   needs its own tests.
3. **A way to stop such a reviewer**, on the arbiter's word, when its recorded identity still matches.
   Where no child was recorded, the message says how to look for one, and the arbiter clears the slot.
4. **Settle first, then go on.** Once the process is gone, look for a recorded verdict as after exit 1.
5. An ordinary stop signal ends the reviewer too, and frees the slot. Only an outright kill leaves the case above.

### Other rules that must hold
- **One writer per turn.** The lead writes its round, the reviewer process writes its own. The lead never
  records a verdict for the reviewer, also when the review fails.
- **Explicit setting.** The contract has to tell the lead which way to hand over, so the project says so
  in `tagteam.yaml`. The lead does not guess from which terminals are open. Suggested name:
  `reviewer_runs: inline`; without it, today's behavior.
- **Failure is loud.** A failed headless turn writes the pause marker today. That stays, and the message
  names the log, what was found, and `tagteam resume`.

### What has to change

| Where | Change |
|---|---|
| new small module, `cli.py` | the command, its refusals and exit codes, its read-only classification |
| `headless.py` | validate only the role being run; today `validate()` needs both agents to be usable headless. Check again after the slot is claimed. Do not take over a slot whose reviewer may be alive |
| `controls.py` | a safe way to stop a reviewer whose owner is dead |
| `config.py` | the setting and its validation |
| the contract (`SKILL.md`, both copies) | in this mode, run `tagteam review` after a passing submission, and what each exit means. The NEXT box says the reviewer is running here |
| `gatekeeper.py` | the "next: tell the reviewer" line after a pass |
| `quickstart`, README | offer one window as the short way to start |
| `watch status`, cockpit | say "review running" and not "watcher running" while the command holds the lock |

### Roles and accounts
- **Claude lead, Codex reviewer:** only Codex runs non-interactively, on the user's own `codex` sign-in. No
  `claude -p` is involved, so a change to how Anthropic counts `claude -p` would not touch this mode.
- **Codex lead, Claude reviewer:** the same command, running `claude -p`. Whether a Codex session can wait
  for a long command, or be woken by one, has not been checked. It may have to run in the foreground.

No API key is needed in either case. OpenAI's docs recommend API keys for automation such as CI. This is a
person's own machine and session, which those pages do not rule out.

### What B costs
Recorded headless Codex reviews in this repository, medians, 2026-08-15 to 2026-12-24:

| Review | Turns | Time | Input tokens | of which not cached | Output |
|---|---|---|---|---|---|
| plan | 18 | 1.7 min | 260,261 | 42,342 | 4,143 |
| impl | 15 | 3.3 min | 715,789 | 63,872 | 4,093 |

- Every review is a fresh process, which reads the contract, the round tail and the files again. An open
  Codex tab keeps its context between turns, but also carries it along. Which one uses more of the
  allowance is **not known**: interactive turns are not in the usage table. Measure it in the first phase
  run this way, before recommending the mode for its cost.
- The lead uses no tokens while it waits. It reads the verdict once, from the command's output.
- If fresh reviews turn out expensive, later rounds could resume the same Codex session. The lead chat
  already builds such a command (`build_conversation_argv`). Not in the first version.

### Alternatives considered
- **A Stop hook that forces the review** (what claudex and OpenAI's optional review gate do). It fires on
  every stop, not on a submission, and OpenAI warns that its own can drain usage limits.
- **Calling OpenAI's Codex plugin.** It returns review text but knows nothing of cycles, so the lead would have
  to record the reviewer's verdict. That breaks "one writer per turn".
- **Starting a headless watcher in the background.** It exists today, but it runs the lead's turns too, in
  fresh processes, so the user's own session would not be the lead.
- **An MCP server.** More to install and maintain, and a command already does the job.

### To prove before calling it done
- A real plan and impl cycle from one Claude Code window, including one rejection, on a scratch project.
- Closing Claude Code during a review, stopping the command, and killing it outright. In each case: never two
  reviewers on one submission, and a clear way to go on. What Claude Code does to a background command when
  it closes has not been checked.
- A reviewer that records a verdict and then fails, times out or is cancelled: the verdict is reported and the
  review is not run again.
- An amendment, a pause and a new submission, each arriving between two of the start steps.
- The review limit: stop, one allowed review, stop again. Gate bounces do not count.
- `tagteam cancel-turn` stops the review.
- Starting a watcher during a review, and a review during a watcher: one refuses, with a reason.
- The usage comparison above.

### Suggested order
1. The slot rule for a dead owner. It is a fix worth having without this mode.
2. The command and its refusals, with the contract text and the setting. Try it on this repository.
3. After the trial: quickstart and README.
4. Only if needed: panel support, resumed sessions, Codex as the lead.

---

## Reviewer's notes for a future plan
Given with the approval in round 2, and added here afterwards:
- When `tagteam cancel-turn` cannot verify a live child, keep the slot marker. Today it removes the marker.
- The slot claim covers headless turns only. Watchers that type into a terminal do not claim the slot, so a
  future plan has to cover them separately.
- For A2, pick the lead's last entry first, then skip if that entry has no snapshot, even if an earlier one does.

---

## Choices for the arbiter
1. A1: is it acceptable that some edge cases ship as notes, in return for fewer rounds?
2. B: stop and ask after 4 requests for changes in one cycle, or another number?
3. B: stay opt-in, or become the default for new projects once it is proven?

## Files
This phase adds this document and its roadmap entry. The evidence for A is in
`docs/research/2026-12-29-review-grading/`.
