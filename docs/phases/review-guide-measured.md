# Phase 102: Does a more detailed prompt make one-window reviews better? (review-guide-measured)

## Status
- [ ] Plan review
- [ ] Runs and grading
- [ ] Results review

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
| Guide | none | three blocks, worded as in `bench.compose_bench_prompt()`: changed files with the diff command, the checklist for the cycle type, the plan's text |
| Verdict | `tagteam cycle add` in the replay copy | the same |
| Runs per target | 2 | 2 |

**Why not the Phase 101 prompt itself:** it differs from the live one in six ways at once, so a win would not say what to change, and it cannot be shipped, because
its contract is written for replays. The guide is the part that could be added to the live prompt.

Same in all runs: gpt-6.3-astra, effort medium, `workspace-write`, a new `codex exec` with saved memories off, today's contract, one replay directory per run.

### Replay
`bench.build_replay_repo()`, with two corrections from Phase 101:
- the cycle's status file and `handoff-state.json` are written into the copy, in the state the reviewer would have found. Their absence caused a false finding last time, and
  the live prompt needs them;
- the arbiter's `.idea/` files and Liminal's `.playwright-mcp/` are left out.

Checked without a model on 2026-12-30: all ten copies build, both prompts compose, no prompt contains the target's own verdict, and a real `tagteam cycle add` in a copy writes there and
leaves this repository's state as it was.

### Sample
Drawn at random (seed 102), at most one submission per phase, from phases since 2026-09-20 with a pinned snapshot and a diff that is not empty. The script did not read the recorded verdicts.

| | Plans | Implementations |
|---|---|---|
| tagteam | cockpit-rules-tab:2, subagent-kit:2, session-log-reader:3 | version-from-the-source-tree:1, standing-orders:3, roadmap-placeholders-are-not-phases:1 |
| Liminal | personal-grimoire:1, loom-glimpses:1 | your-dictionary:1, memory-games:1 |

Left out: the phases used in Phase 101, and those about reviewing, one-window mode, leftover agents or the demo. At the time, 5 of the 10 were sent back and 5 approved.
Later rounds hold the historical earlier reviews in their round tail, the same in both arms.

### Checks after every run
Thread, directory, model, effort and sandbox are the intended ones. Exactly one reviewer entry was added, in the copy. This repository's and Liminal's own state files are unchanged. No command
read outside the copy, apart from system tools and the installed tagteam. A run that fails a check is discarded and repeated once from a new copy. A target with a run
that fails twice is incomplete. Nothing is repeated because of what a review said.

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
- Graders name the consequence for every blocking grade.
- **The arbiter is asked only where the answer can change the count:** blocking against not blocking, or a grouping that changes who found a blocking defect. Other disagreements are reported and count as neither.
- The recorded reviews add no claims. They decided nothing last time and made more to grade.

### What is counted
A settled blocking defect that a run did not report is one miss. Every arm has two runs, so a defect can cost an arm 0, 1 or 2.

- **Gap** = (misses by live − misses by guided) ÷ 2: blocking defects missed per pass over the ten targets.
- **Noise** = the larger of the two differences between an arm's own first and second pass.
- For every target: blocking defects, how many of 2 runs found each, and all four verdicts.
- False findings, unsupported send-backs and wrong approvals, as defined in Phase 101. Tokens, tool calls and seconds per run.
- Plans and implementations apart, and each grader's own groups and grades alone.

### How to read it, decided now
| Result | Reading |
|---|---|
| fewer than 8 complete targets, or fewer than 10 blocking defects | **inconclusive** |
| gap of 3 or more, larger than the noise, and above zero with each grader's own grades | **the guide helps.** Propose a phase that adds it to the live reviewer prompt |
| gap of 3 or more, but not both of the other conditions | **a hint, not enough to change the prompt** |
| gap of −3 or less | **the guide hurts.** Leave the prompt as it is |
| in between | **no large difference seen.** Leave the prompt as it is, since the guide costs tokens. Not proof that they are equal |

If guided has 3 or more additional unsupported send-backs, or 5 or more additional false findings, over its 20 runs, that is its own warning and is stated next to the result.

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
- [ ] All ten targets are complete, or the missing ones are named with the reason.
- [ ] The two prompts of a target differ only by the guide, checked by script for all ten.
- [ ] Every run passed the checks above, and the discarded ones are listed.
- [ ] The key's sha256 is recorded before grading and matches at the count.
- [ ] Every blocking grade names its consequence, and both graders' answers are kept.
- [ ] The result is read with the table above, unchanged.
- [ ] No Liminal content is committed.
