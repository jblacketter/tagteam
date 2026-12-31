# Phase 102: Does a more detailed prompt make one-window reviews better? (review-guide-measured)

## Status
- [x] Plan review: approved round 3 (2026-12-30)
- [x] Runs and grading: 40 of 40, one repeated (2026-12-30)
- [x] Results review: approved round 2 (2026-12-30)

## Outcome
**The guide helps, by a narrow margin.** Missed blocking defects, of 19: live 8 and 8, guided 5 and 4. Gap 3.5, stability 1, and both graders alone agree on the direction (3.5 and 2.5). No false alarm warning.
One different ruling on any of three findings would bring the gap to 2.5, under the line. Proposed next, for the arbiter to decide: a phase that adds the guide to the live prompt.
Details: `docs/research/2026-12-30-review-guide-measured/README.md`.

## Summary
Arbiter request, 2026-12-30, after Phase 101: compare the prompt a one-window reviewer really gets with the more detailed one used in that experiment.

Ten past submissions, each reviewed by fresh Codex processes with today's live prompt, and with the same prompt plus a **review guide**. Each version runs twice, so
that chance can be seen. The question: **does the guide make reviews miss fewer blocking defects?** If it does, a later phase can add it. No product code here.

## What differs today
| The reviewer is handed | Live prompt | Phase 101 prompt |
|---|---|---|
| Handoff contract, state, project context (CLAUDE.md) | yes | no (a short replay contract) |
| Last rounds, gate entry among them | yes | yes |
| Changed files and how to diff them | implementations only | both |
| The plan's text | no, it must open it | yes |
| Review checklist | no | yes |
| Verdict | `tagteam cycle add` | a JSON file with severities |

Size on the ten targets: live 32,000 to 62,000 characters, Phase 101 16,000 to 40,000. So "more detailed" means more about the review, not longer.

## Scope
**In:** 40 replayed reviews, blind grading, a results document, a recommendation.

**Out:** changes to `tagteam review`, the headless prompt or the checklists; carrying a session; the private work project; committing Liminal content (ids, counts and verdicts only).

## Technical Approach

### Two arms, one difference
| | Live | Guided |
|---|---|---|
| Prompt | `headless.compose_prompt()`, as `tagteam review` builds it | the same text, plus the guide before `=== COMMAND ===` |
| Guide | none | three blocks: changed files with `git diff <baseline> -- <path>`, the checklist for the cycle type, the plan's text |
| Verdict | `tagteam cycle add` in the replay copy | the same |
| Runs per target | 2 | 2 |

**Why not the Phase 101 prompt itself:** it differs from the live one in six ways at once, so a win would not say what to change, and it cannot be shipped, because
its contract is written for replays. The guide is the part that could be added to the live prompt. It says nothing that is true only in a replay (no `HEAD~1`, no
"`git status` is empty").

Same in all runs: gpt-6.3-astra, effort medium, `workspace-write`, a new `codex exec` with saved memories off, today's contract, one replay directory per run.

### Replay
`bench.build_replay_repo()`, with two corrections from Phase 101:
- the cycle's status file and `handoff-state.json` are written into the copy, in the state the reviewer would have found. Their absence caused a false finding last time, and
  the live prompt needs them;
- the arbiter's `.idea/` files and Liminal's `.playwright-mcp/` are left out.

**The live arm must have a working diff too,** or the guide would win for the wrong reason. `prep.py` stops unless, for every implementation, the baseline is the copy's own base commit, the live
prompt lists files, the list equals the real diff (handoff records aside), and the diff command it shows gives output for each of them. The restored status and state files stay
uncommitted, as in a live review.

Checked without a model on 2026-12-30, for all ten: the copies build and both prompts compose; the guided prompt with the guide taken out is the live prompt, byte for byte; two builds of a target give the
same prompts once the copy's path is normalized; the five implementations list 9, 18, 16, 15 and 17 files, each list equal to the real diff and every file with output. Given a list with a file missing, a file too many, no files, no list or a wrong
baseline, the build stops. No prompt contains the target's own verdict, and a real `tagteam cycle add`
in a copy left this repository's state as it was.

### Sample
Drawn at random (seed 102), at most one submission per phase, from phases since 2026-09-20 with a pinned snapshot and a diff that is not empty. The script did not read the recorded verdicts.

| | Plans | Implementations |
|---|---|---|
| tagteam | cockpit-rules-tab:2, subagent-kit:2, session-log-reader:3 | version-from-the-source-tree:1, standing-orders:3, roadmap-placeholders-are-not-phases:1 |
| Liminal | personal-grimoire:1, loom-glimpses:1 | your-dictionary:1, memory-games:1 |

Left out: the phases used in Phase 101, and those about reviewing, one-window mode, leftover agents or the demo. At the time, 5 of the 10 were sent back and 5 approved.
Later rounds hold the historical earlier reviews in their round tail, the same in both arms.

### Order
Four passes, named before the first run: live 1, live 2, guided 1, guided 2. A script writes the launch order once (seed 102): each target's four runs are spread over four blocks, one per block,
with every pass equally mixed in, as far as ten targets allow. The order file is kept.

### Checks after every run
Thread, directory, model, effort and sandbox are the intended ones. Exactly one reviewer entry was added, in the copy. This repository's and Liminal's own state files are unchanged. No command
read outside the copy, apart from system tools and the installed tagteam. A run that fails a check, times out (30 minutes) or records no verdict
is discarded and repeated once from a new copy, under the same pass label. A target with a run that fails twice is incomplete and leaves every count.

**The first run in the order is the trial, and it counts if it passes.** The script prints only whether the checks passed, never the review. If the set-up itself is at fault, all runs so far are discarded,
the fault is fixed and written down, and the order starts again. After the first review text has been read by anyone, the set-up no longer changes. Nothing is repeated because of what a review said.

### Blind grading
As in Phase 101: strip the source, rewrite as single claims in one style, then a Claude and a Codex process group and grade each target separately. The key's sha256 is recorded first. Changes:
- **Blocking is defined by consequence.** *If this shipped as it is, would someone get a wrong result, lose or expose data, be stopped in the work the phase is for, or rely on a safeguard or a
  test that does not do its job?* For a plan: would building it as written lead to one of these?

  | Blocking | Minor |
  |---|---|
  | a command reports success when the write failed | a help text names an old flag, and the command says so |
  | a success criterion that a broken build would pass | a criterion that is vague, while the approach is clear |
  | a retry can send the same message twice | a retry waits longer than needed |
  | a document tells the reader to run something that deletes their work | a document's count is off by one |

  A small imprecision is minor even if it is untrue. A frequent annoyance is minor if it costs nothing more.
- **A blocking grade needs all three: a concrete trigger, evidence, and a material consequence.** Without one of them it is minor at most. For a plan, the evidence is the plan's own words and
  what building them would do, not something it merely leaves open.
- **Tests:** blocking if a test passes with the broken behavior it says it catches, shown by the code or a run. Wanting more coverage is minor.
- **The arbiter settles, blind and unlabelled, every disagreement that can change the main count:** blocking against not blocking, and any grouping that changes how many blocking defects there are or
  which runs found them. So two defects found by one run and graded as one are asked about.
- Disagreements between false and minor are not asked at first. A script reports the lowest and highest count of false findings they allow. If that range crosses the warning line, all of them go to the arbiter,
  and the lead is told only that it does.
- What stays open is **unresolved**: its own class, not minor and not false.
- The recorded reviews add no claims. They decided nothing last time and made more to grade.

### What is counted
Everything is counted over the same complete targets, all four runs each. A settled blocking defect that a run did not report is one miss for that pass.

- **Gap** = (misses in live 1 + live 2 − guided 1 − guided 2) ÷ 2: blocking defects missed per pass.
- **Stability** = max(|live 1 − live 2|, |guided 1 − guided 2|), on pass totals. It describes how far two passes of one arm came apart. It is not an estimate of noise, because swings on different
  targets cancel out. So the **discordant catches** (defects found by one run of an arm and not the other) are shown per target and arm.
- **Each grader alone:** the gap from that grader's own original groups and grades, each group counted once.
- **Unsupported send-back:** a run that says `REQUEST_CHANGES` while none of its own findings is settled as blocking. **Wrong approval:** a run that approves a target with a blocking defect.
- False findings per run, tokens, tool calls, seconds. Plans and implementations apart, with no conclusion drawn.

### How to read it, decided now
**The three conditions,** the same in both directions: |gap| is 3 or more, |gap| is larger than the stability figure, and the signed gap has
the same sign with each grader alone. A positive gap favors guided, a negative one live.

| Result | Reading |
|---|---|
| fewer than 8 complete targets, fewer than 10 blocking defects, or unresolved grades that could move the result to another row | **inconclusive** |
| all three conditions, gap positive | **the guide helps.** Propose a phase that adds it to the live prompt |
| all three conditions, gap negative | **the guide hurts** |
| \|gap\| of 3 or more, without both other conditions | **a hint** in that direction, not enough to act on |
| \|gap\| under 3 | **no large difference seen.** Not proof that they are equal |

In every row but the second the live prompt stays as it is, since the guide costs tokens. Three is a practical line for a pilot, not a calibrated one.

**False alarm warning:** guided has 3 or more additional unsupported send-backs, or 5 or more additional false findings, over the complete targets. The same lines hold for live. If unresolved grades could
change it, the warning is inconclusive. **If the guide helps and also trips the warning,** the reading is "finds more, at a price": no proposal to add it, both numbers go to the arbiter, and the
next step would be a shorter guide.

## Known limits
- Ten targets and two passes can show only a large difference. Defects that no run found are invisible.
- It says whether the whole guide helps, not which of its three blocks does.
- It says nothing about an open tab, or about other models or efforts.
- The contract is today's, not the one of the time. Same in both arms.
- The Codex grader may share the reviewers' blind spots. The Claude grader is the check on it.

## Cost
40 Codex reviews and 10 Codex grading runs. Phase 101 used 25 and 10, and moved the weekly allowance by 5 points. Expected here: 6 to 9. The allowance is read before and after, and the
runs stop at +15. Reviews run four at a time, each in its own copy.

## Files
- `docs/research/2026-12-30-review-guide-measured/README.md`, `results.json` (new)
- `docs/phases/review-guide-measured.md`, `docs/roadmap.md`
- Scripts, copies, logs, the key and all Liminal text stay in the ignored `.tagteam/review-guide-measured/`.

## Success Criteria
- [x] All ten targets are complete, or the missing ones are named with the reason.
- [x] The two prompts of a target differ only by the guide, and the live one has a working diff, checked by script at every build.
- [x] Pass labels and launch order are written before the first run.
- [x] Every run passed the checks above, and the discarded ones are listed.
- [x] The key's sha256 is recorded before grading and matches at the count.
- [x] Every blocking grade names its trigger, evidence and consequence, and both graders' answers are kept.
- [x] The result is read with the table above, unchanged.
- [x] No Liminal content is committed.
