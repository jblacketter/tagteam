# One-window reviews against a session that carries earlier reviews

Phase 101, 2026-12-30. Plan and rules, fixed before the runs: `docs/phases/one-window-measured.md`. Numbers: `results.json`.

## In 60 seconds
- **Result, by the rule fixed in advance: a warning against fresh reviews.** Over 10 past submissions, a fresh Codex process missed 13 of the 39 defects
  graded blocking, and a Codex session carrying its earlier reviews missed 8. The gap is 5. The warning line was 3.
- **It depends on who grades.** With Claude's grades alone the gap is 5. With Codex's alone it is 1, below the line, because Codex called far more defects blocking.
- **One of the 39 is known not to be real.** It is an artifact of the replay, found by fresh only. It stays in the count fixed in advance. Without it the gap is 6.
- **Fresh approved 2 submissions that had a defect graded blocking. The carried session approved none.**
- **Each caught things the other missed:** 6 blocking defects by fresh only, 11 by carried only. Counting minor defects too, both missed 19 of 60.
- This tested carrying a session, with the same detailed prompt in both arms. It did not test one-window mode against three tabs from end to end.

## What was compared
| | Fresh | Carried |
|---|---|---|
| Codex session | new for every review | continues from the reviews before it |
| Stands for | one-window mode today | a reviewer tab that stays open |

Same model (gpt-6.3-astra, medium), prompt and sandbox. All 10 pairs are complete. Findings were stripped of their source, rewritten in one style, and graded by
a Claude and a Codex process working separately. The arbiter settled the 28 of 68 groups where the graders differed, before the key was opened.

## Results
| Target | Graded blocking | Both | Fresh only | Carried only | Neither | Fresh verdict | Carried verdict |
|---|---|---|---|---|---|---|---|
| cockpit-beside-terminal plan r2 | 3 | 1 | 0 | 2 | 0 | changes | changes |
| reviewer-view plan r1 | 6 | 3 | 1 | 1 | 1 | changes | changes |
| reviewer-view impl r1 | 7 | 2 | 2 | 3 | 0 | changes | changes |
| cockpit-small-fixes plan r1 | 3 | 2 | 0 | 1 | 0 | **approved** | changes |
| cockpit-small-fixes impl r1 | 3 | 2 | 0 | 1 | 0 | changes | changes |
| since-last-looked impl r2 | 1 | 0 | 0 | 1 | 0 | **approved** | changes |
| symbol-deck impl r2 (Liminal) | 3 | 3 | 0 | 0 | 0 | changes | changes |
| moon-calendar impl r1 (Liminal) | 1 | 1 | 0 | 0 | 0 | changes | changes |
| voice-collage plan r2 (Liminal) | 6 | 3 | 1 | 1 | 1 | changes | changes |
| loom-look plan r1 (Liminal) | 6 | 3 | 2 | 1 | 0 | changes | changes |
| **Total** | **39** | **20** | **6** | **11** | **2** | | |

"Neither" was found only by the review recorded at the time.

| | Fresh | Carried |
|---|---|---|
| Blocking defects missed | 13 | 8 |
| Approved over a blocking defect | 2 | 0 |
| Sent back without a blocking defect | 0 | 0 |
| False findings (all / without `.idea`) | 5 / 2 | 5 / 2 |

In cockpit-small-fixes plan, the fresh review did name two of the three blocking defects. It called them minor and approved.

**Exploratory, no conclusion drawn (missed by fresh / by carried):** plans 8 / 6, implementations 5 / 2, first rounds 8 / 6, second rounds 5 / 2, tagteam 10 / 4,
Liminal 3 / 4.

## How solid is it?
| Check | Graded blocking | Missed by fresh / carried | Gap |
|---|---|---|---|
| **As settled (the result)** | 39 | 13 / 8 | **5** |
| Without the replay artifact | 38 | 13 / 7 | 6 |
| Both graders agreed on grouping and on blocking, no ruling needed | 32 | 10 / 5 | 5 |
| Claude's own groups and grades alone | 36 | 11 / 6 | 5 |
| Codex's own groups and grades alone | 57 | 19 / 18 | 1 |
| Every real defect as settled, minor ones included | 60 | 19 / 19 | 0 |

- **The grader matters most.** Codex graded 57 of its 70 groups as blocking, Claude 36 of its 68. With Codex's line the gap falls below the warning, though it does not
  disappear. The rule left room for both readings: "reports something untrue" can cover a small imprecision in a document, and "would be met in ordinary use"
  can cover something frequent but harmless. That is a plausible explanation, not a shown one.
- **The whole net gap is in tagteam:** 10 / 4 there, 3 / 4 in Liminal.
- **Leaving out any one target** gives a gap from 3 to 6. Carried did better on 5 targets, fresh on 1, and 4 were level.
- **No significance claim is made.** The defects are not independent: they cluster in submissions, all targets sit in two chains, and one issue (the double click on New)
  appears in both a plan and its implementation.

## Tokens
Live use is in the plan document: today's inline reviews use fewer tokens than tab reviews if a cached token counts for about 3% or more of a new one.
**The replay is not a cost comparison.** The carried arm used 119,586 new input tokens per target (median) against 44,388 for fresh, while a live
tab uses about 10,068. Probably a fork in a new directory loses much of its cache; that was not checked. The runs and the Codex grading together moved the weekly allowance from 4% to 9%.

## What went differently from the plan
- **A replay artifact.** One fresh-only blocking defect in reviewer-view impl says a test fails because a status file is missing. The replay leaves
  that file out on purpose; the real submission had it. Both graders accepted it, and it is the only agreed grade the lead checked again. It stays in the official count, and the table above shows the gap without it.
- **`.idea` findings.** The arbiter's uncommitted editor files were in the tagteam snapshots, and several findings are about them. None was settled as blocking,
  so they do not touch the main result.
- One warm-up attempt opened files in two other projects. It was discarded and repeated from the clean prefix.
- Reviewers and Codex graders ran the installed `tagteam contract`, so they saw today's contract and not the one of the time. Same in both arms.
- `--no-read-memories` is refused on a fork, so it was set on each chain's first session only. No memory setting appears in the Codex config or the logs of the trial.
- One log line showed the lead the verdict of one fresh run before grading. The lead graded nothing, but wrote the short summaries the arbiter read,
  without knowing any other source.
- **Corrected in review.** The first version of the grader checks used the settled groups, gave both halves of a split group the same grades, and carried a
  probability that assumed independent defects. The main count was not affected.
- Before ruling, the arbiter was told that one of the two graders calls nearly everything blocking, not which.
- **Warm-ups.** All 4 sent the submission back, as the recorded reviews did, but with partly different findings. So in second rounds the carried session
  held findings of its own next to the recorded ones, and in at least one case it raised its own earlier point again.

## Limits
- "Missed" counts only what one of the three readings found.
- The prompt hands over the plan, checklist, diff instructions and round history. Live reviews do not get all of that. The reviews recorded at the time named 15
  of the 39. Those reviews helped choose the sample and had other conditions, so that number says nothing about why.
- The carried session kept its context across phases. A session kept only within one phase was not tested.

## Recommendation
1. **Keep one-window mode as it is for now.** Ten submissions gave a warning, not a verdict.
2. **Compare the prompts first.** Run the live one-window prompt and the detailed replay prompt on the same submissions, both in fresh processes. The live prompt is what
   people use, and this pilot cannot say how much it matters: the 15 of 39 above cannot be put down to the prompt.
3. **A possible trial after that: keep the reviewer's session within a phase** and start clean with the next one. It would fit the arbiter's habit of clearing between
   tasks. Nothing here tested it. Part of what the carried session won was on first plan rounds, where a session kept only within the phase would start empty too.
4. **Next time, define blocking by consequence,** with examples on both sides of the line.

Until then, an open reviewer tab or a second fresh review is a reasonable precaution where a missed defect would be costly. Neither was tested here.
