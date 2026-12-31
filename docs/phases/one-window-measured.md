# Phase 101: Are one-window reviews as good as tab reviews? (one-window-measured)

## Status
- [ ] Plan review
- [ ] Runs and grading
- [ ] Results review

## Summary
Arbiter request, 2026-12-30, after a day of using one-window mode: measure its token use, and find out whether the
reviewer's answers are as accurate as with three tabs. The arbiter asked for a handoff so that the reviewer can weigh in on
the analysis. No product code changes in this phase.

A one-window review is a fresh Codex process. A tab review happens in a session that still holds earlier reviews (median: the
7th verdict of its session). **The question is whether losing that carried context makes reviews miss more, or raise more
false alarms.**

## What the logs already say (observational)
All 237 reviewer verdicts since 2026-12-10 in three projects (tagteam, Liminal, one private work project), each matched to the
Codex session log that made it. "Fresh" is 33 one-window reviews of 2026-12-30 and 5 headless ones of 2026-12-24.

| Per review | Tab (199) | Fresh (38) |
|---|---|---|
| New input tokens, median | 10,068 | 28,722 |
| Cached input tokens, median | 620,544 | 140,932 |
| Output tokens, median | 1,006 | 704 |
| Tool calls, median | 6 | 4 |
| Round 1 plans sent back | 36 of 56 | 4 of 11 |
| Round 1 implementations sent back | 30 of 61 | 10 of 11 |
| Rounds to approval, mean (cycles wholly in one mode) | 1.67 (119) | 1.73 (22) |

- Fresh costs less by medians unless a cached token weighs under about 4% of a new one. How a Codex plan weighs them is unknown.
- The lead accepted every finding in the 15 change requests of 2026-12-30. That is weak evidence: a lead can accept a wrong finding.
- **This cannot answer the question.** The groups reviewed different work, 46 tab reviews used gpt-6.2-astra, tabs run with full access
  and fresh reviews in `workspace-write`, and nothing here shows what a review missed.

## Scope
**In:** a paired replay of 10 past submissions, blind grading, a results document, a recommendation.

**Out:** changes to `tagteam review` or `tagteam bench`; the private work project (not replayed, and only the totals above are
used); committing any Liminal content (this repository is public: Liminal appears as ids, counts and verdicts only).

## Technical Approach

### Sample
Fixed before any run. Snapshots pinned by Phase 56, rebuilt with `bench.build_replay_repo()`: two commits, no later history, the
target cycle's outcome files left out. 5 plans, 5 implementations; 7 were sent back and 3 approved at the time.

| Chain | In order (**target**, warm-up) |
|---|---|
| tagteam | cockpit-beside-terminal:plan:1, **cockpit-beside-terminal:plan:2**, **reviewer-view:plan:1**, **reviewer-view:impl:1**, **cockpit-small-fixes:plan:1**, **cockpit-small-fixes:impl:1**, since-last-looked:impl:1, **since-last-looked:impl:2** |
| Liminal | symbol-deck:impl:1, **symbol-deck:impl:2**, **moon-calendar:impl:1**, voice-collage:plan:1, **voice-collage:plan:2**, **loom-look:plan:1** |

Left out on purpose: phases about one-window mode itself, and submissions committed before their cycle began (empty diff).
Liminal's leftover browser captures (`.playwright-mcp/`) are dropped from its replays.

### Two arms
| | Fresh (one window) | Carried (stands in for the tab) |
|---|---|---|
| Session | a new `codex exec` per target | one session per chain, continued with `codex exec resume` |
| Reviews | 10 | 14 (10 targets, 4 warm-ups) |

Same in both: model gpt-6.3-astra, effort medium, `workspace-write`, the prompt from `bench.compose_bench_prompt()` with its verdict file,
`TAGTEAM_READ_ONLY=1`, saved memories off. The carried session is the only intended difference. The arms run in separate directories.

After the runs, each event log is searched for paths outside the replay copy. A run that read the real repository could have
seen the outcome: it is discarded and repeated once, and reported.

A failed or unparsable run is repeated once, then counted as missing. Nothing is repeated because of what it said.

### The noise floor
Two tab reviews of the same submission also differ. The review recorded at the time is a third reading of each target. The
distance between it and the carried arm shows how much difference means nothing. For tagteam's 6 targets the logs confirm a tab
with the same model and effort. For Liminal's 4 the logs are gone, so model and mode are unknown and they are shown apart.

### Blind grading
1. A script pools the findings of the two arms and the recorded review, strips the source, shuffles them and gives them ids. The key goes
   to a separate file whose sha256 is written down before grading. Nobody opens it until grading is finished.
2. Two graders work independently, each a fresh process with no part in the runs: one Claude, one Codex. Each marks findings that are the same
   defect, and checks each against the replayed code: `real-blocking`, `real-minor`, `false`, `cannot tell`, with the evidence.
   Blocking: breaks a success criterion or published contract, reports something untrue, loses or exposes data, gets round a
   safeguard, or would be met in ordinary use.
3. Where they disagree, the arbiter gets the finding unlabelled and decides. Undecided ones are reported as such.

### What is reported
Per arm, split by plan and implementation and by project:
- **missed:** real-blocking defects found by any reading but not by this arm (the primary number);
- **false alarms;** **verdict** against what the graded findings call for;
- tokens (new, cached, output), tool calls, seconds.

### How to read it, decided now
Difference = (missed by fresh) − (missed by carried), over the 10 targets.

| Result | Reading |
|---|---|
| 3 or more, and larger than the gap between the recorded and carried readings | a warning: propose a larger run, or continuing the reviewer's session within a cycle |
| −2 to 2 | no large difference seen. Keep one-window mode. **Not** proof that they are equal |
| −3 or less | fresh did better here |

The same table is read for plans alone, because the logs hint that fresh reviews send fewer plans back.

## Known limits
- 10 targets can only show a large difference. "Missed" counts only what some reading found: a defect all three missed is invisible.
- 7 targets were chosen from submissions that a review had sent back, so the recorded reading cannot be scored against the arms.
- The carried arm is a replay of a tab, not a tab: it gets the full prompt each time, and nobody talks to it between reviews.
- The sandbox difference between the two real setups is not tested.
- One grader is the same model as the reviewers. It does not know the arm, so it may be lenient, but not to one side.

## Cost
24 Codex reviews and one Codex grading run on the arbiter's subscription, at most doubled by repeats. The arbiter approved the 20
target reviews and their warm-ups on 2026-12-30. The weekly allowance is noted before and after; the runs stop if it moves by more than 15 points.

## Files
- `docs/research/2026-12-30-one-window-measured/README.md`, `results.json`: numbers, grades and tagteam findings (new)
- `docs/phases/one-window-measured.md`, `docs/roadmap.md`
- Scripts, replay copies, event logs, the key and all Liminal text stay in the ignored `.tagteam/one-window-measured/`.

## Success Criteria
- [ ] All 10 targets have a verdict from both arms, or the missing ones are named.
- [ ] The key's sha256 is recorded before grading starts, and matches at the end.
- [ ] Every real-blocking grade cites code or a reproduction.
- [ ] The result is read with the table above, unchanged.
- [ ] No Liminal content and nothing from the private work project beyond the totals above is committed.

## Questions for the reviewer
1. Is the carried arm a fair stand-in for your tab? What would you change?
2. Is a margin of 3 sensible for 10 targets?
3. Does the bench prompt hide a difference that matters in live use?
