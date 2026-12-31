# Phase 101: Are one-window reviews as good as tab reviews? (one-window-measured)

## Status
- [x] Plan review: approved round 2 (2026-12-30)
- [x] Runs and grading (2026-12-30): `docs/research/2026-12-30-one-window-measured/README.md`
- [x] Results review: approved round 2 (2026-12-30); gate: 3,347 passed, 7 skipped at `8f2bc9f`

## Summary
Arbiter request, 2026-12-30, after a day of using one-window mode: measure its token use, and find out whether the
reviewer's answers are as accurate as with three tabs. The arbiter asked for a handoff so that the reviewer can weigh in on
the analysis. No product code changes in this phase.

A one-window review is a fresh Codex process. A tab review happens in a session that still holds earlier reviews (median: the
7th verdict of its session). **The question here is whether losing that carried context makes reviews miss more, or raise more
false alarms.** This pilot tests that one thing, under a common prompt. It does not test the two modes end to end (see Known limits).

## What the logs already say (observational)
All 237 reviewer verdicts since 2026-12-10 in three projects (tagteam, Liminal, one private work project), each matched to the
Codex session log that made it. Inline: `tagteam review`, 2026-12-30. Headless: a headless watcher, 2026-12-24.

| Per review | Tab (199) | Inline (33) | Headless (5) |
|---|---|---|---|
| New input tokens, median | 10,068 | 28,479 | 32,006 |
| Cached input tokens, median | 620,544 | 144,028 | 137,836 |
| Output tokens, median | 1,006 | 708 | 629 |
| Tool calls, median | 6 | 4 | 4 |
| Round 1 plans sent back | 36 of 56 | 4 of 9 | 0 of 2 |
| Round 1 implementations sent back | 30 of 61 | 9 of 9 | 1 of 2 |
| Rounds to approval, mean (cycles wholly in one mode) | 1.67 (119) | 1.83 (18) | 1.25 (4) |

- Input per review, weighted before taking the median: inline is below tab when a cached token counts for about 3% or more of a new
  one (at 10%: 42,269 against 82,298). This is arithmetic on tokens, not a statement about what a subscription charges.
- Plans and implementations show different patterns. That is worth exploring and says nothing about accuracy.
- The lead accepted every finding in the 15 inline change requests. Weak evidence: a lead can accept a wrong finding.
- **This cannot answer the question.** The groups reviewed different work, 46 tab reviews used gpt-6.2-astra, tabs run with full access
  and fresh reviews in `workspace-write`, and nothing here shows what a review missed.

## Outcome
**A warning against fresh reviews**, by the table below: they missed 13 of the 39 defects graded blocking, the carried session 8. The gap is 5, with 10 complete pairs. It depends on
the grader (5 with Claude's grades alone, 1 with Codex's), and one of the 39 is a known replay artifact (gap 6 without it). Checks and deviations are in the research document.
Recommendation: keep one-window mode, and compare the live prompt with the detailed one before any product change.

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
| | Fresh (one window) | Carried (session continuity) |
|---|---|---|
| Session | a new `codex exec` per target | one line of sessions per chain: each step is a `codex exec fork` of the last good step |
| Reviews | 10 | 14 (10 targets, 4 warm-ups) |

Same in both: model gpt-6.3-astra, effort medium, `workspace-write`, the prompt from `bench.compose_bench_prompt()` with its verdict file,
`TAGTEAM_READ_ONLY=1`, saved memories off. The carried session is the only intended difference.

**Why fork and not resume:** the parent stays as it was, so a bad step can be dropped and repeated from a clean prefix. If a trial
before the first run shows that a fork does not carry the conversation, or changes the parent, the arm uses `resume`, and a bad step ends the chain there.

**Checked after every step, before the next one starts:**
- the session log's parent thread, thread id, working directory, model, effort and sandbox are the intended ones;
- the verdict file parses;
- no command read outside the replay copy, apart from system tools and the review's own temporary files.

**What the reviewer can see.** Each run gets its own directory under a neutral temporary path, holding that one replay. It is
moved away when the step ends. Other arms, earlier attempts, later snapshots and the key are kept elsewhere and never named in a prompt.
`workspace-write` does not stop reads elsewhere, which is why every step is checked.

**When a step fails:**
| Case | What happens |
|---|---|
| no verdict, or wrong settings | repeated once, from the same clean prefix (fresh arm: a new process) |
| it read something it should not have | discarded, repeated once from the clean prefix. It never becomes a parent |
| a target fails twice | that pair is missing. The chain goes on from the last good step |
| a warm-up fails twice | its follow-up target is a missing pair, the chain goes on from the last good step, and the later pairs are marked "shorter prefix" |

Nothing is repeated because of what a review said.

**First rounds and follow-ups.** Four targets are second rounds (beside-terminal plan, since-last-looked impl, symbol-deck impl,
voice-collage plan). Their round tail holds the historical round 1 review, which can contradict what the carried session itself said
in the warm-up. Each mismatch is recorded, and the 6 first rounds and 4 follow-ups are also reported apart.

### The recorded review
The review recorded at the time adds candidate findings and a descriptive comparison. It decides nothing: those verdicts helped choose
the sample, came from another prompt and other access, and for Liminal's 4 targets the settings are unknown. It does not measure repeatability.

### Blind grading, one target at a time
1. **Strip.** A script takes the findings of both arms and the recorded review and removes source, order, severity and round.
2. **Normalize.** A fresh Claude process that sees only those stripped texts rewrites them as single claims in one plain style: what is wrong,
   where, and what triggers it. Each claim keeps an id. The key goes to a separate file, whose sha256 is recorded before grading.
3. **Group and grade.** For each target, a fresh Claude process and a fresh Codex process work independently. Each gets that target's replay copy and
   claims and nothing from later rounds, which would show the verdict or the fix. It groups claims that are the same defect, and grades each group
   `real-blocking`, `real-minor`, `false` or `cannot tell`, with evidence. Blocking: breaks a success criterion or published contract, reports something
   untrue, loses or exposes data, gets round a safeguard, or would be met in ordinary use.
4. **Settle.** Differences in grouping first, then in grade, go to the arbiter unlabelled. Both graders' own answers are kept and their
   disagreements reported. What the arbiter leaves open is "unresolved".
5. **Open the key** when all targets are settled, and count.

### What is reported
Only complete pairs are compared. For every target: verdicts, real-blocking defects found by both, by **fresh only**, by **carried only**, and by the
recorded review only, plus false alarms. Then totals, so that a net gap of zero cannot hide two arms failing in different places.

- **Missed:** a settled real-blocking defect that any reading found and this arm did not. One defect counts once.
- **Verdict:** the grades call for `REQUEST_CHANGES` if the target has any real-blocking defect, otherwise `APPROVE`.
  A `REQUEST_CHANGES` where the arm's own findings are only minor or false is an **unsupported send-back**. An `APPROVE` over a real-blocking defect is a
  **wrong approval**. `ESCALATE` and `NEED_HUMAN` are listed and not scored; their findings still count.
- Tokens (new, cached, output), tool calls and seconds.
- Plans, implementations, projects, first rounds and follow-ups apart: exploratory, no conclusion drawn from them.

### How to read it, decided now
Gap = (missed by fresh) − (missed by carried), over complete pairs. Three is a practical line for a warning, not a calibrated margin.

| Result | Reading |
|---|---|
| fewer than 8 complete pairs, or the unresolved grades could move the result to another row | **inconclusive**: say what is missing |
| gap of 3 or more | **warning against fresh.** If all of it comes from one target, say so. Propose a larger run, or a trial of keeping the reviewer's session within a cycle |
| gap of −3 or less | **warning against carried**, same caveat |
| in between | no large difference seen. Not proof that they are equal. The fresh-only and carried-only lists are shown either way |

False alarms are read separately: 3 or more additional unsupported send-backs in one arm is its own warning, and does not cancel out missed defects.

## Known limits
- **It tests carry under a scaffolded prompt, not one-window mode against three tabs.** The bench prompt hands over the plan, checklist, diff
  instructions and round tail every time, which can hide a tab's advantage in remembering what to fetch. The live one-window prompt gives the
  contract, the state and the project context instead. The recommendation will say no more than this supports.
- 10 targets can only show a large difference. A defect that no reading found is invisible.
- The sandbox difference between the two real setups is not tested.
- The Codex grader may prefer familiar phrasing or share the reviewers' blind spots, and neither it nor the reviewer of this phase can rule that
  out. The Claude grader is the check on it, and normalizing removes some of the phrasing.

## Cost
24 Codex reviews and 10 short Codex grading runs (one per target) on the arbiter's subscription, at most doubled by repeats. The arbiter approved the 20
target reviews and their warm-ups on 2026-12-30. The weekly allowance is noted before and after; the runs stop if it moves by more than 15 points.

## Files
- `docs/research/2026-12-30-one-window-measured/README.md`, `results.json`: numbers, grades and tagteam findings (new)
- `docs/phases/one-window-measured.md`, `docs/roadmap.md`
- Scripts, replay copies, event logs, the key and all Liminal text stay in the ignored `.tagteam/one-window-measured/`.

## Success Criteria
- [x] All 10 targets are complete pairs, or the missing ones are named with the reason.
- [x] Every step's thread, directory, settings and reads were checked before the next step.
- [x] The key's sha256 is recorded before grading starts, and matches at the end.
- [x] Every real-blocking grade cites code or a reproduction, and both graders' answers are kept.
- [x] The result is read with the table above, unchanged.
- [x] No Liminal content and nothing from the private work project beyond the totals above is committed.

## Closeout
```
Phase report: one-window-measured: plan approved r2, impl approved r2
  plan   2 rounds · 1 change request · 0 bounces
  impl   2 rounds · 1 change request · 0 bounces · gate 2 runs, 4m 16s
  time   start→approve 49m 45s · implementation before first submit 41m 36s
         lead 1m 54s (2 spans, 2 unknown) · reviewer 1m 59s (4 spans) · gate 4m 16s (2 spans)  (elapsed; includes relay wait)
  usage  no usage rows stored under this phase
```
The replay and grading runs were made by a script outside tagteam, so they are not in this report.
