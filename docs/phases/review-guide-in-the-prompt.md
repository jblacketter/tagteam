# Phase 103: The reviewer's prompt carries the review guide (review-guide-in-the-prompt)

## Status
- [x] Plan review: approved round 2 (2026-12-30)
- [x] Implementation
- [x] Implementation review: approved round 2 (2026-12-30)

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

- `collect_review_guide(phase, cycle_type, project_root)` returns the checklist and the plan, each with its source, and a reason for each one it could not use.
- `render_review_guide(guide)` writes `=== REVIEW GUIDE: CHECKLIST (<source>) ===` and `=== REVIEW GUIDE: PLAN (docs/phases/<phase>.md) ===`. A block without text is left out, the other stays.
- `compose_prompt(…, review_guide=None)` puts them right before `=== COMMAND ===`, after the change surface, where they were tested.
- `_build_prompt()` collects the guide for the role `reviewer` only, from the cycle the turn is verified against (`target_phase`, `target_type`). It logs one line with the sizes, and any reason.
- `collect_change_surface(…, for_review=False)`: with `for_review`, it also answers for plan cycles and says which listed files git does not track. Only the reviewer's turn passes it. Without it, the function
  and the text it leads to are what they are today.

### Reading the two files
The prompt is built before the reviewer starts, so a bad file must not stall or bloat the turn. Every read goes through `safe_read.read_bounded()` (no links in any part of the path, regular files only, never
blocks, stops at the limit) with a path relative to the project, or to the package's data.

- **Phase name:** used only if it is one plain path component: not empty, not `.` or `..`, no `/`, `\` or NUL, not absolute. Otherwise there is no plan block.
- **Plan:** at most 48,000 bytes. The longest phase document in this repository has 46,065, so none is cut today. A longer one is cut there. The prompt then says so, gives the shown and the full size in bytes
  (from `fstat`, without reading the rest), names the file, and tells the reviewer to open the rest, success criteria included.
- **Checklist:** at most 16,000 bytes per file, cut with the same kind of note. The package's two files have 1,418 and 1,136.
- Bytes that are not UTF-8 are replaced. A character split by the cut is dropped.

| The project's `docs/checklists/<name>` | Used |
|---|---|
| a regular file with text | it |
| the same, over the limit | its first 16,000 bytes, with the note. Not the package's: the project chose its own |
| absent | the package's, silently. This is the normal case |
| blank, unreadable, a link, or not a regular file | the package's, and the log says why |

The heading names the file that was really used. If the package's cannot be read either, there is no checklist block. A plan that is absent, blank, unreadable, a link or not a regular file gives no plan block, and the log says why.

### New files git does not track
`git diff <baseline> -- <path>` prints nothing for them. In the reviewer's list they are marked `(new, not tracked: open it)`, on plans and implementations. A new folder that git reports as one entry gets the
same mark. Without such files the block for an implementation is byte for byte today's.

From the plan's approval: a plan's list holds only files that differ from the baseline now. A commit undone in the working tree is left out, because its diff is empty. The phase name is checked before the scope
lookup too.

### File names (added in implementation review)
Git writes a name such as `café.md` in an escaped form by default, and a diff command with that form shows nothing. The reviewer's list gives the real name, compared with git's NUL-separated output. A name with a
line break or another control character, or with bytes that are not UTF-8, keeps git's escaped form: it could otherwise add lines to the prompt or stop it from being sent. For such a name the printed command does
not work as it stands. The lead's list is unchanged, escaped names included.

### Differences from the tested prompt
1. **One file list, not two.** On implementations the tested prompt named the changed files twice: in today's CHANGE SURFACE block and in the guide. The set of files and the diff command were the same. The guide's list
   also had status letters (`M`, `A`). The second list is left out.
2. **Plans get their list in today's CHANGE SURFACE form.** The tested one came from `git diff --name-status`, with status letters and its own two lines of instructions. Same files, same baseline, same command;
   the letters, the order and the wording around them differ. One form for both cycle types is simpler than keeping two.
3. **A plan with no changes since its baseline gets no file list.** The replay always had a difference to show. Live, a first-round plan usually has none: in most past cycles the plan was committed before the
   baseline was taken, and in the others it was already an uncommitted file then. Today's text for an empty list tells the reviewer to report that something is missing. That is right for an
   implementation and wrong here, so the block is left out. The plan's text is in the prompt either way.

## Files
- `tagteam/headless.py`: the collector, the renderer, `for_review`, the call site
- `tests/test_headless.py`: new tests
- `tests/test_upgrade_smoke.py`: the package's checklists in an installed wheel
- `docs/phases/review-guide-in-the-prompt.md`, `docs/roadmap.md`, `CLAUDE.md` (one bullet)

## Success Criteria
- [x] A reviewer's prompt for a plan and for an implementation carries the right checklist and the plan's text, before `=== COMMAND ===`. Tested through `_build_prompt()`, not only the renderer.
- [x] For the same state, the lead's prompt is byte for byte what it was, on plan and implementation cycles. Tested in a git project with a real cycle baseline and a plan changed since, where the reviewer's prompt
  does list that plan. The existing plan test has no cycle, so it proves nothing here and is replaced.
- [x] The checklist table above holds row by row. The package's checklist is found when tagteam is installed from a wheel.
- [x] For every tracked file listed on a plan cycle, the printed command gives output. An untracked one is marked. A plan cycle without changes has no CHANGE SURFACE block. An implementation without changes
  still gets today's warning.
- [x] A linked file, a linked parent folder, a FIFO, a folder in place of the file, an unreadable file, bytes that are not UTF-8, and a phase name that is absolute, has `..` or has two components: each leaves a
  prompt that works, reads nothing outside the project, and keeps the other block. A plan and a checklist over their limits are cut with the note, and no more than the limit plus one byte is read.
- [x] **Equivalence with what was tested,** by a script without a model, for all ten Phase 102 targets. The reference is the **saved prompt file** of a guided run, never a rebuilt one. Only the replay folder's path and the
  rebuilt baseline commit are normalized. Then:
  - the checklist and the plan are equal to the saved ones, character for character;
  - on plans, the set of listed files is equal to the saved list, the baseline is the copy's base commit, and the printed command gives output for each;
  - on implementations, the CHANGE SURFACE block is equal, and the saved second list names the same files;
  - with the guide and the file list taken out of both, the remaining prompts are equal, character for character.
  The script fails on any mismatch, shown by breaking one input of each kind. The counts go into the submission, no Liminal text.
- [x] One real `tagteam review` turn runs with the new prompt. Done after the merge: four turns in another project on 2026-12-30 (two plan, two impl), each with the checklist and the plan in the prompt and a recorded verdict.

## Known limits
- The evidence is one pilot: ten submissions, one model, one effort. The guide's three parts were not tested apart.
- The guide adds 10,000 to 23,000 characters to a prompt. In the pilot that was about 5% more new input tokens and 23% more cached ones per review.
