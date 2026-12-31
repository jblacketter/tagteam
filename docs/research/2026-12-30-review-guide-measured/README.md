# Does a review guide make one-window reviews better?

Phase 102, 2026-12-30. Plan and rules, fixed before the runs: `docs/phases/review-guide-measured.md`. Numbers: `results.json`.

## In 60 seconds
- **Result, by the rule fixed in advance: the guide helps.** Over 10 past submissions and two passes each, today's live prompt missed 8 and 8 of the 19 blocking
  defects. The same prompt with a review guide missed 5 and 4. The gap is 3.5 per pass. The line was 3.
- **It is a narrow pass.** Had the arbiter ruled differently on any one of three findings, the gap would be 2.5, which reads "no large difference seen". Leaving out any one of three submissions does the same.
- **Both graders alone point the same way:** 3.5 with Claude's grades, 2.5 with Codex's.
- **No false alarm warning.** No run in either arm sent a submission back without a blocking defect. No finding is confirmed false, and one guided finding may be: the graders split on it between false and minor.
- **The cost is small:** about 5% more new input tokens and 23% more cached ones for a typical review. The median time is the same when rounded (27 seconds), and the total time was 10% higher.
- **Next step by the rule:** propose a phase that adds the guide to the live prompt. That is the arbiter's choice.

## What was compared
| | Live | Guided |
|---|---|---|
| Prompt | what `tagteam review` sends today | the same text plus the guide |
| Guide | none | changed files with their diff commands, the review checklist, the plan's text |
| Runs | 2 per submission | 2 per submission |

Every run was a new Codex process (gpt-6.3-astra, medium). The 40 reviews became 102 single claims without their source. A Claude and a Codex process grouped and graded them separately, into 41 defects.
The arbiter settled the 19 where the graders differed on blocking, before the key was opened. The key's fingerprint matched at the count.

## Results
Blocking defects found per run. "A" means that run approved. "One pass only" counts the defects that one of an arm's two runs found and the other did not.

| Target | Blocking | Live 1 | Live 2 | Guided 1 | Guided 2 | Live, one pass only | Guided, one pass only |
|---|---|---|---|---|---|---|---|
| cockpit-rules-tab plan r2 | 1 | 1 A | 1 A | 1 A | 0 A | 0 | 1 |
| subagent-kit plan r2 | 3 | 2 | 2 | 3 | 3 | 0 | 0 |
| session-log-reader plan r3 | 0 | 0 A | 0 A | 0 A | 0 A | 0 | 0 |
| version-from-the-source-tree impl r1 | 2 | 1 | 2 | 2 | 1 | 1 | 1 |
| standing-orders impl r3 | 2 | 1 | 1 | 2 | 2 | 0 | 0 |
| roadmap-placeholders-are-not-phases impl r1 | 1 | 1 | 0 A | 1 | 1 | 1 | 0 |
| personal-grimoire plan r1 (Liminal) | 1 | 1 | 0 A | 0 A | 1 | 1 | 1 |
| loom-glimpses plan r1 (Liminal) | 3 | 1 | 2 | 2 | 3 | 1 | 1 |
| your-dictionary impl r1 (Liminal) | 4 | 2 | 2 | 2 | 3 | 0 | 3 |
| memory-games impl r1 (Liminal) | 2 | 1 | 1 | 1 | 1 | 2 | 0 |
| **Found** | **19** | **11** | **11** | **14** | **15** | **6** | **7** |
| **Missed** | | **8** | **8** | **5** | **4** | | |

| | Live 1 | Live 2 | Guided 1 | Guided 2 |
|---|---|---|---|---|
| Approved over a blocking defect | 1 | 3 | 2 | 1 |
| Sent back without a blocking defect | 0 | 0 | 0 | 0 |
| False findings | 0 | 0 | 0 | 0 or 1 |
| Minor findings | 10 | 9 | 13 | 15 |

Equal totals can hide different catches: in memory-games both live runs found one blocking defect, but not the same one.

13 of the 19 were found by both arms at least once, 5 by guided only, 1 by live only.

### Against the rule
| Condition | Needed | Got |
|---|---|---|
| Complete targets | 8 | 10 |
| Blocking defects | 10 | 19 |
| Gap | 3 or more | 3.5 |
| Gap larger than the stability figure | more than 1 | 3.5 |
| Same sign with each grader alone | both positive | 3.5 and 2.5 |
| False alarm warning | 3 more unsupported send-backs, or 5 more false findings | 0, and 0 or 1 |

Two defects stayed open: one is false or minor, the other is minor for both graders, who grouped it differently. Both are marked `unresolved` in `results.json`. They are in no count here except the "0 or 1", and neither can move the result.

## How solid is it?
| Check | Blocking | Missed: live 1, live 2 / guided 1, guided 2 | Gap | Stability |
|---|---|---|---|---|
| **As settled (the result)** | 19 | 8, 8 / 5, 4 | **3.5** | 1 |
| Claude's own groups and grades | 10 | 3, 6 / 1, 1 | 3.5 | 3 |
| Codex's own groups and grades | 27 | 9, 10 / 9, 5 | 2.5 | 4 |
| Only those both graders called blocking | 9 | 2, 5 / 1, 1 | 2.5 | 3 |
| Every real defect, minor ones included | 39 | 18, 19 / 12, 9 | 8 | 3 |

- **Two passes agree less than the totals suggest.** The two live passes both missed 8, but 6 defects were found by only one of them. For guided it is 7. So the
  stability figure of 1 flatters both arms. The plan said it might.
- **One ruling can undo it.** Changing any one of the 19 rulings leaves the gap between 2.5 and 4. For 3 of the 19 it falls to 2.5.
- **Leaving out any one target** gives a gap from 2.5 to 4. It is 2.5 without subagent-kit, standing-orders or loom-glimpses.
- **What speaks for it:** every check above has the same sign, and the gap is widest when minor defects count too.
- No probability is claimed. The defects cluster in few submissions.

**Exploratory, no conclusion drawn (gap):** plans 1.5, implementations 2.

## Cost
| Median per review | Live | Guided |
|---|---|---|
| New input tokens | 32,202 | 33,836 |
| Cached input tokens | 165,292 | 203,743 |
| Output tokens | 875 | 977 |
| Tool calls | 5 | 5 |
| Seconds | 27 | 27 |

Over all 20 runs per arm: 8% more new input, 21% more cached input, 10% more time. The guide adds 10 to 23 KB to a prompt. All reviews and the Codex grading together moved the weekly allowance from 9% to 12%.

## What went differently from the plan
- **One run was discarded and repeated** (live 1, memory-games impl). The check for reads outside the copy raised a false alarm: the reviewer had saved the contract to a temp file of its own. The
  repeat was made before anyone had read either review.
- The lead wrote the plain-language summaries the arbiter ruled from, without knowing the source of any claim. The lead graded nothing.
- After the count the lead read all 19 blocking defects for replay artifacts, like the one in Phase 101. None was seen. This was a reading, not a new grading.
- **Corrected in review.** The first `results.json` listed the defect with the open grouping as a settled minor one, which contradicted the tables here. The per-target "one pass only" columns were
  missing. The main count was not affected.

## Limits
- Ten submissions, one model, one effort. A gap this size could look different on another ten.
- It says the whole guide helps, not which of its three parts does.
- "Missed" counts only what one of the four runs found.
- It says nothing about an open reviewer tab. Phase 101 used another prompt, sample and definition of blocking, so the two results cannot be subtracted.

## Recommendation
1. **Add the guide to the live review prompt, as its own phase,** if the arbiter agrees. The evidence is thin, but the cost is low and there was no false alarm warning: none confirmed, one possible.
2. **Add it whole.** Nothing here says which part could be left out.
3. **Do not read it as the end of missed defects.** Guided runs still missed about a quarter of the blocking ones and approved over one 3 times in 20.
