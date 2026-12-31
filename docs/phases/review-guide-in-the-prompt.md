# Phase 103: The reviewer's prompt carries the review guide (review-guide-in-the-prompt)

## Status
- [ ] Plan review
- [ ] Implementation
- [ ] Implementation review

## Summary
Arbiter request, 2026-12-30, after Phase 102: add the review guide to the prompt a reviewer gets when tagteam starts it.

In Phase 102 reviews with the guide missed 5 and 4 of 19 blocking defects, and reviews without it missed 8 and 8. The margin was narrow (`docs/research/2026-12-30-review-guide-measured/README.md`).
So this phase ships what was tested, as closely as the live prompt allows, and nothing more.

## Scope
**In:** the reviewer's turn when tagteam runs it: `tagteam review` and `tagteam watch --mode headless`. Both use `_build_prompt()`.

| Part of the guide | Reviewer's prompt today | After this phase |
|---|---|---|
| Changed files and the diff command | implementations only | plans too, when something changed |
| Review checklist | no | yes |
| The plan's text | no | yes |

**Out:**
- The lead's prompt. It stays byte for byte the same.
- The reviewer panel. Its prompt already carries the plan and has its own briefs.
- A reviewer in an open tab. It gets no composed prompt, and it was not measured.
- The checklists' wording. They are frozen, and they are what was tested.
- A setting to turn the guide off. Nobody asked for one.
- New model runs.

## Technical Approach
All in `tagteam/headless.py`, in the style of the two Phase 47 blocks: a collector that never fails the turn, and a renderer that gives an empty string when there is nothing.

- `collect_review_guide(phase, cycle_type, project_root)` returns the checklist and the plan, each with its source, or None.
  - **Checklist:** `code_review.md` for an implementation, `plan_review.md` for a plan. The project's own `docs/checklists/` file wins, otherwise the package's. This is what bench does and what was tested.
  - **Plan:** `docs/phases/<phase>.md`. Over 40,000 characters it is cut, with a line that says so, gives both lengths and names the file to open for the rest. Of this repository's 115 phase documents, 3 are longer.
  - A missing, unreadable or empty file drops its own block only. Bytes that are not UTF-8 are replaced.
- `render_review_guide(guide)` writes `=== REVIEW GUIDE: CHECKLIST (<source>) ===` and `=== REVIEW GUIDE: PLAN (docs/phases/<phase>.md) ===`.
- `compose_prompt(…, review_guide=None)` puts them right before `=== COMMAND ===`, after the change surface, where they were tested.
- `_build_prompt()` collects the guide for the role `reviewer` only, from the cycle the turn is verified against (`target_phase`, `target_type`), and logs one line with the sizes.
- `collect_change_surface()` also answers for plan cycles, and `_build_prompt()` asks for that for the reviewer only.

### Two differences from the tested prompt
1. **One file list, not two.** On implementations the tested prompt named the changed files twice: in today's CHANGE SURFACE block and in the guide. The set of files and the diff command were the same. The guide's list
   also had status letters (`M`, `A`). The second list is left out.
2. **A plan with no changes since its baseline gets no file list.** The replay always had a difference to show. Live, a first-round plan usually has none: in most past cycles the plan was committed before the
   baseline was taken, and in the others it was already an uncommitted file then. Today's text for an empty list tells the reviewer to report that something is missing. That is right for an
   implementation and wrong here, so the block is left out. The plan's text is in the prompt either way.

## Files
- `tagteam/headless.py`: the collector, the renderer, two call sites
- `tests/test_headless.py`: new tests
- `docs/phases/review-guide-in-the-prompt.md`, `docs/roadmap.md`, `CLAUDE.md` (one bullet)

## Success Criteria
- [ ] A reviewer's prompt for a plan and for an implementation carries the right checklist and the plan's text, before `=== COMMAND ===`. Tested through `_build_prompt()`, not only the renderer.
- [ ] For the same state, the lead's prompt is byte for byte what it was, on plan and implementation cycles. Tested against text built without the new code path.
- [ ] A project's own checklist wins over the package's. The package's is found when tagteam is installed from a wheel.
- [ ] A plan cycle with changes since the baseline lists them with a diff command that gives output. One without changes has no CHANGE SURFACE block. An implementation without changes still gets today's warning.
- [ ] A missing plan, a missing checklist, a file that is not UTF-8 and an unreadable file each leave a prompt that works. A plan over the limit is cut, and the prompt says so and names the file.
- [ ] For all ten Phase 102 targets, the shipped code's prompt equals the tested guided prompt, apart from the block headings, the second file list on implementations and the place of the list on plans. Checked by
  a script without a model. The counts go into the submission, no Liminal text.
- [ ] One real `tagteam review` turn runs with the new prompt: this phase's own implementation review, if the arbiter runs it that way. Otherwise the submission says it was not tried.

## Known limits
- The evidence is one pilot: ten submissions, one model, one effort. The guide's three parts were not tested apart.
- The guide adds 10,000 to 23,000 characters to a prompt. In the pilot that was about 5% more new input tokens and 23% more cached ones per review.
- `git diff <baseline> -- <path>` shows nothing for a new file that git does not track yet. That is so today, and it stays.
