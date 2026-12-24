# Phase 88: The cockpit shows where the project is

## Status
- [x] Planning
- [x] Implementation
- [x] Implementation Review: approved round 2 (2026-12-24); gate: 2,848 passed, 7 skipped at `00c9a8f`
- [x] Complete: merged (PR #77), released in 3.14.20 (2026-12-24)

## Summary
The cockpit's header shows only the project's folder name. The full path is a hover tooltip on
that name, so it is easy to miss, and two checkouts with the same folder name look alike. In the
2026-12-24 trial the arbiter had to ask the lead "what repo are you in now?"
(`docs/cockpit-issues.md`). Show the path under the project name; clicking it copies the full path.

```
tagteam   Tagteam cockpit 3.14.19
~/projects/tagteam
```

## Scope
1. A path line under the project name, always visible, with the home folder shown as `~`.
2. A path too long for its space is cut in the middle, so its start and its end stay readable.
3. Clicking the path (or Enter / Space on it) copies the full, unshortened path and says so. If the
   copy fails, the message says that and shows the full path.

Not in scope: the git branch (the page does not receive it); the hub's project list; the Saloon
theme; the Roadmap tab's existing "Copy command" button, which says "Copied." without waiting for
the result (seen while reading; a separate small fix).

### One deviation from the roadmap entry, for the reviewer to rule on
The entry says "front end only: the page already receives `project_dir`". It does, but it does not
receive the home folder, so `~` cannot be derived correctly in the browser. Guessing from the shape
of the path (`/Users/<name>/`, `/home/<name>/`) would show `/Users/Shared/x` or another user's
project as `~/x`, and would miss `/root` and custom homes: a wrong location in the feature that
exists to show the location. So the server sends one extra display string.

Alternative, if front end only is a hard limit: show the full path with no `~`. The rest of the
plan is unchanged by that choice.

## Technical Approach
**Server (`cockpit_api.py`).** `now_payload()` gains `project_dir_display`: `project_dir` with the
home folder replaced by `~`, through a small helper. The comparison is by path component
(`Path.relative_to(Path.home())`), so `/Users/jackson` is not inside `/Users/jack`. The home folder
itself is `~`. A project outside home, or a home that cannot be determined, gives the full path.
`project_dir` is unchanged. The new field is not added to `read_api.STABLE`: it is presentation for
this page, not a promise to other dashboards, so `API_VERSION` and the digest do not change.

**Markup and CSS.** `.brand` becomes two lines: the existing name and version, then
`<button id="now-path">` holding two spans, head and tail. The cut is done by CSS, so it follows the
window width with no resize code: the head shrinks with `text-overflow: ellipsis` down to a minimum
of 8 characters; the tail does not shrink. The script puts the last 24 characters in the tail, or
the whole path when it has 36 characters or fewer. Both limits are widths in Latin characters,
measured in the page: a CJK character or an emoji takes about the room of two (impl review, round 1). With enough room the two spans read as one
unbroken path. The button looks like quiet monospace text, with a hover and a visible focus style.
The name keeps its tooltip, and the path has one with the full path.

**Script.** A banner-delimited "Phase 88" slice in `cockpit.js`: `splitPath()`, `renderPath(n)`
(called from `renderNow`, before `fitLanes()` measures the header; writes only when the path
changed, text nodes only) and `copyPath()`. `copyPath()` waits for the clipboard promise and
handles both a rejected promise and a missing `navigator.clipboard`.

The header becomes one text line taller. `fitLanes()` already sizes the lanes from their measured
position, so they give up that height.

## Files
- `tagteam/cockpit_api.py`
- `tagteam/data/web/cockpit.html`, `cockpit.css`, `cockpit.js`
- `tests/test_cockpit_location.py` (new)

## Success Criteria
1. Payload (pytest): a project under home gives `~/…`; home itself gives `~`; a sibling folder that
   shares home's prefix, a project outside home and an undeterminable home each give the full path;
   `project_dir` stays the full path in all of them. The read API contract tests pass unchanged.
2. Short path (real Chromium, shipped markup, CSS and script): the path is visible below the name,
   whole, with no ellipsis and no gap between the two spans.
3. Long path (real Chromium): the head is cut, the tail is fully visible, and the path stays inside
   the header.
4. Narrow window (real Chromium, a 360 px wide viewport made with an iframe, so the browser's
   minimum window size cannot change the result): both ends are readable and the page has no
   horizontal overflow caused by the path.
5. Copy (real Chromium, clipboard stubbed): the full path is what is written, not the `~` form;
   success is reported only after the promise resolves; a rejection and a missing clipboard each
   report an error containing the full path.
6. A path containing HTML characters is shown as text.
7. Live look before submission: the real cockpit in a browser at a wide and a narrow width, with
   one real click-to-copy. What was not exercised is stated in the submission.
