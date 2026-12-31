# One-window reviews against a session that carries earlier reviews

Phase 101, 2026-12-30. Plan and rules, fixed before the runs: `docs/phases/one-window-measured.md`. Numbers: `results.json`.

## In 60 seconds
- **Result, by the rule fixed in advance: a warning against fresh reviews.** Over 10 past submissions, a fresh Codex process missed 13 of 39
  blocking defects, and a Codex session carrying its earlier reviews missed 8. The gap is 5. The warning line was 3.
- **Fresh approved 2 submissions that had a blocking defect. The carried session approved none.**
- **It is a warning, not proof.** Fresh caught 6 blocking defects that carried missed, against 11 the other way. A split like that comes up by
  chance about one time in three.
- **It is about severity, not quantity.** Counting minor defects too, both missed 19 of 60.
- **Each missed things the other caught.** Neither replaces the other.
- This tested carrying a session, with the same detailed prompt in both arms. It did not test one-window mode against three tabs from end to end.

## What was compared
| | Fresh | Carried |
|---|---|---|
| Codex session | new for every review | continues from the reviews before it |
| Stands for | one-window mode today | a reviewer tab that stays open |

Same model (gpt-6.3-astra, medium), prompt and sandbox. All 10 pairs are complete. Findings were stripped of their source, rewritten in one style, and graded by
a Claude and a Codex process working separately. The arbiter settled the 28 of 68 groups where the graders differed, before the key was opened.

## Results
| Target | Blocking defects | Both | Fresh only | Carried only | Neither | Fresh verdict | Carried verdict |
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
| Check | Missed by fresh / carried | Gap |
|---|---|---|
| **As settled (the result)** | 13 / 8 | **5** |
| Only defects both graders called blocking | 10 / 5 | 5 |
| Claude's grades alone | 12 / 7 | 5 |
| Codex's grades alone | 19 / 19 | 0 |
| Every real defect, minor ones included | 19 / 19 | 0 |
| Without one replay artifact (below) | 13 / 7 | 6 |

- **Leaving out any one target** gives a gap from 3 to 6, so it does not come from one submission. Carried did better on 5 targets, fresh on 1, and 4 were level.
- **Exact tests:** p = 0.33 on the 6 against 11 defects, p = 0.22 on the 5 against 1 targets. Ten submissions cannot settle this.
- **Why Codex's grades alone give 0:** Codex graded 57 of its 70 groups as blocking, Claude 36 of its 68. With nearly everything blocking, the count
  becomes "all real defects", where the arms are level. The result therefore rests on where the line for blocking is drawn.

## Tokens
Live use is in the plan document: today's inline reviews use fewer tokens than tab reviews if a cached token counts for about 3% or more of a new one.
**The replay is not a cost comparison.** A fork in a new directory loses much of its cache, so the carried arm used 119,586 new input tokens
per target (median) against 44,388 for fresh. A live tab uses about 10,068. The runs and the Codex grading together moved the weekly allowance from 4% to 9%.

## What went differently from the plan
- **A replay artifact.** One fresh-only blocking defect in reviewer-view impl says a test fails because a status file is missing. The replay leaves
  that file out on purpose; the real submission had it. Both graders accepted it. It stays in the official count, and the table above shows the gap without it.
- **`.idea` findings.** The arbiter's uncommitted editor files were in the tagteam snapshots, and several findings are about them. None was settled as blocking,
  so they do not touch the main result.
- One warm-up attempt opened files in two other projects. It was discarded and repeated from the clean prefix.
- Reviewers and Codex graders ran the installed `tagteam contract`, so they saw today's contract and not the one of the time. Same in both arms.
- `--no-read-memories` is refused on a fork, so it was set on each chain's first session only. No memory setting appears in the Codex config or the logs of the trial.
- One log line showed the lead the verdict of one fresh run before grading. The lead graded nothing, but wrote the short summaries the arbiter read,
  without knowing any other source.
- Before ruling, the arbiter was told that one of the two graders calls nearly everything blocking, not which.
- **Warm-ups.** All 4 sent the submission back, as the recorded reviews did, but with partly different findings. So in second rounds the carried session
  held findings of its own next to the recorded ones, and in at least one case it raised its own earlier point again.

## Limits
- "Missed" counts only what one of the three readings found.
- The prompt hands over the plan, checklist, diff instructions and round history. Live reviews do not get all of that. The reviews recorded at the time named 15
  of the 39, which hints that the prompt may matter as much as the session. Those reviews helped choose the sample and had other conditions, so this
  is a question, not a finding.
- The carried session kept its context across phases. Whether a session kept only within one phase does as well was not tested.

## Recommendation
1. **Do not drop one-window mode over this.** The evidence is a warning from ten submissions.
2. **Try keeping the reviewer's session within a phase.** `tagteam review` would continue the same Codex session from the first plan round to the impl approval, and
   start clean with the next phase. That keeps the context this pilot suggests is useful, and still clears between tasks, which is what the arbiter asked for at
   the start. It would be opt-in, and a phase of its own.
3. **Until then,** for a phase where a missed defect would be costly, use the open reviewer tab, or ask for a second fresh review before merging.
4. **Before any larger replay,** settle what counts as blocking with examples. That line moved the result more than anything else.
