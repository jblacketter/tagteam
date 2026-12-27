# Phase 95: README and docs refresh

## Status
- [x] Planning: approved round 1 (2026-12-26)
- [x] Implementation: the arbiter accepted the banner on 2026-12-26
- [x] Implementation Review: approved round 2 (2026-12-26)
- [x] Complete: merged (PR #85, 2026-12-26)

## Summary
Asked for by the arbiter on 2026-12-26: many phases shipped in recent weeks and the README did not keep up.
Four things:

1. The README gets a clear **Get started** section near the top, and loses the release-note detail.
2. The cockpit is described as **experimental and in progress**, wherever a new user meets it.
3. Claims in the user-facing docs that the code contradicts are corrected.
4. The banner, the social card and the five screenshots are replaced.

No product behaviour changes.

## What is wrong today
- `README.md` is 391 lines. Between `tagteam quickstart` and the sentence that says what quickstart does are
  five paragraphs on plugin internals, manifests and retired files. The need for two installed, signed-in
  agent CLIs is never stated as a prerequisite.
- The cockpit reads as finished. Nothing says otherwise.
- The cockpit section describes two UIs at once: today's tabs (Now, Roadmap, Rules, History, Usage) and,
  further down, the earlier ones (Rounds, Diff, Usage, Notes), with the "Two lanes (3.8)" description.
- The screenshots were captured on 2026-09-17. `cockpit-cycle.png` shows 3.13.0, before the turn bar, terminal
  blocks, checks strip and review cards. `cockpit-lead.png` shows the Start card that Phase 69 replaced.
- `docs/assets/banner.svg` is from 2026-04-27 and shares neither palette nor type with `docs/media/`.

### Audit findings
A read-only audit of the docs against the code (2026-12-26). The lead checked the cited code for the items
marked *; the rest are checked while fixing. No setup command it checked was broken.

| # | Where | Wrong claim | The code |
|---|---|---|---|
| 1* | `how-tagteam-works.md:407` | wait for Phase 52 before migrating projects; diagnostics are still to come | both shipped (3.13, `tagteam doctor`) |
| 2* | `how-tagteam-works.md:296-310` | a Start card in Needs you, and a "Launch terminals" button | the card went in Phase 69; Start is on the Roadmap tab |
| 3* | `README.md:176` | the cockpit starts "any of" manual, watched and headless | it starts a headless or notify watcher only (`cockpit.js:314`) |
| 4 | `README.md:283-289`, `docs/media/README.md` | screenshots, alt text and captions show 3.13.0 | retake and rewrite |
| 5* | `README.md:287,291`; `how-tagteam-works.md:308-331` | tabs Rounds / Diff / Usage / Notes; pre-checks in the reviewer lane | Now / Roadmap / Rules / History / Usage; the checks strip |
| 6* | `cli.py:421` (`tagteam --help`) | `serve` defaults to the Saloon | the cockpit (`server.py:1586`) |
| 7* | `how-tagteam-works.md:386` | setup creates and refreshes `templates/` and `docs/checklists/` | retired in 3.14 |
| 8* | `how-tagteam-works.md:318` | a bare `tagteam watch` writes nothing new; its two files are missing from the table | event log and heartbeat since Phase 67, in an existing `.tagteam/` |
| 9* | `cli.py:53,57` (printed by `init` and `quickstart`) | the arbiter approves phases; escalation after 10 rounds | the reviewer approves; 10 consecutive stale rounds |
| 10* | `server.py:1609` (`serve --help`), the hub's Start tooltip (`hub.js:72`) | "Start card" | the Roadmap tab |
| 11* | README and `tagteam-modes.svg` diagram, `showcase.md:30,38`, `marketplace.json` | `/handoff` | `/tagteam:handoff` with the plugin |
| 12 | `README.md:265` | `roadmap worktrees --remove` | `--remove` belongs to `roadmap worktree` |

Also missing from the README: prerequisites, `roadmap board` in the reference, and that Enter sends in the
composer. The audit did **not** trace the prose on the gate, panels, roadmap graph and migration line by line,
or check the numbers in `showcase.md` or the Windows notes. Implementation covers those before the text is
moved or kept.

## Scope
**In:** `README.md`; `docs/how-tagteam-works.md`, `docs/showcase.md`, `docs/media/README.md` and the other
user guides where the audit found a wrong claim; the banner, social card and screenshots; the seed script if
the current UI needs more data to look real; the tests that pin these files.

**Out:** product behaviour, historical records (`docs/phases/`, `docs/handoffs/`, dated issue notes and
proposals), frozen files under `tagteam/data/`, a docs site, and the version number. A release is a separate
decision. Text the program prints or shows changes only for findings 6, 9, 10 and 11: strings, no logic.

## Technical approach

### 1. README structure
In this order. The target is about half of today's length, but no fact is dropped to reach it.

| Section | Holds |
|---|---|
| Banner, one-paragraph summary | what it is and who does what |
| **The loop** | the existing diagram and the three roles (a test pins this as the first section) |
| **Get started** | see below |
| **One cycle** | the state diagram, when it comes to you, how to rule |
| **Choose how much runs by itself** | manual, watched, headless; the terminal workflow is the recommended path |
| **Cockpit and hub (experimental)** | the callout, a short description, two screenshots |
| **Optional features** | gate, panel, roadmap dependencies, helper kit: a few lines and a link each |
| **Reference** | configuration and the CLI list, folded in `<details>` |
| More, License | as now |

Detail that leaves the README goes to the matching section of `docs/how-tagteam-works.md` unless it is
already there. The submission lists each moved block and where it went.

### 2. Get started
Numbered, for someone who has never seen tagteam:
1. **You need:** Python (the version in `pyproject.toml`), git, and two agent CLIs installed and signed in
   (Claude Code and Codex by default).
2. **Install** the package, and the Claude Code plugin (recommended, two lines).
3. **Run** `tagteam quickstart` in the project, with what it asks and what opens on each platform.
4. **Describe the work** in `docs/roadmap.md`.
5. **Start** a phase: exactly what to type, and in which agent.
6. **What you should see**, and the two commands to use when nothing moves (`tagteam state`,
   `tagteam watch status`).

Windows, tmux and step-by-step setup stay folded below it.

### 3. The experimental note
A GitHub `> [!WARNING]` callout at the top of the cockpit section, and the same statement at the cockpit and
hub sections of `how-tagteam-works.md`. It says: the cockpit works and is used daily on this repository, but it
is in progress, its layout changes between releases, and the terminal workflow is the stable path. It also
says what is not experimental: the read API's promised fields (`docs/read-api.md`) and the files on disk.

### 4. Images
- **Banner** (`docs/assets/banner.svg`, 1280x400): a dark terminal scene. A lead pane and a reviewer pane with
  short monospace lines, a glowing baton travelling between them, the arbiter above, the wordmark below. The
  palette is the one in `docs/media/README.md`. Motion is CSS only, slow, and off under
  `prefers-reduced-motion`; the still frame must read on its own, because some viewers show only that.
- **Social card** (`social-card.svg` and `.png`, 1280x640): the same scene, still.
- **Screenshots:** the same five file names, retaken at 1280x800 from the seeded demo projects by the recipe
  in `docs/media/README.md`, with its public-safety checklist. `cockpit-lead.png` shows the Roadmap tab in
  place of the Start card. Alt text and the manifest are rewritten to match the pixels.

The arbiter sees the banner before the implementation is submitted.

### 5. Tests
`tests/test_docs_story.py` keeps its contracts: four diagrams that match their SVGs, resolving links, every CLI
command documented, the loop first. Added:
- the banner and social card follow the SVG rules (no script, no external reference, an `aria-label`, a size
  cap), and an animated one has a reduced-motion rule;
- the README's cockpit section and the matching guide sections carry the word "experimental";
- `Get started` comes before every other how-to section and names both prerequisites.

## Success criteria
1. A new user can go from nothing to a running plan cycle using only **Get started**. Checked by following it
   literally in a scratch project with an isolated home directory.
2. Every audit finding is corrected, or listed as not a defect with the reason.
3. A second audit of the changed docs, by an agent that has not seen the first, finds no provably wrong claim.
4. No fact leaves the docs unnoticed: each removed README block is mapped to its new home or named as obsolete.
5. The README renders correctly on GitHub from the pushed branch: diagrams, callout, folds, images, in light
   and dark.
6. All five screenshots show the current version's UI and pass the public-safety checklist.
7. The arbiter has accepted the banner.

## Verification
- `tests/test_docs_story.py` and the other tests that read the README, while working.
- Criteria 1, 3 and 5 by hand, recorded in the submission.
- The gate's run is the full-suite run on record.

## Question for the reviewer
PyPI shows the same README, where relative image paths do not resolve, so the banner is probably already broken
there. Making image links absolute would fix PyPI but show `main`'s images in branch previews. The plan leaves
the paths relative. Say if you would rather have it changed here.

**Answer (plan review, round 1):** keep relative paths, and track PyPI rendering separately at packaging time,
guide links included. Not done in this phase.

## Where the README's text went

| Removed from the README | Now |
|---|---|
| Plugin paragraph (one contract, SessionStart hook, vendored copy) | guide, *Setup, plugin and upgrades* |
| Helper kit | one line in the README; the detail was already in the guide's *Arbiter controls* |
| Safe migration, retired files | guide, *Setup, plugin and upgrades*, linking to `docs/workflows.md`, which has the full rules. Corrected: `tagteam bench` prefers a project's own checklist |
| Backend list | the table in *Get started*; Terminal.app detail was already in the guide's *Modes* |
| Headless failure, pause marker, per-role options | shortened; already in the guide's *Headless mode* |
| Arbiter control command list | the README's *All commands*; already in the guide |
| `usage`, `context`, `report`, `bench` | guide, new *Measuring* section |
| Gate, panel and roadmap paragraphs | shortened; already in the guide's own sections |
| Turn bar, drawer, lanes, since-line, Roadmap tab, chat bullets | guide, *The Cockpit*, rewritten from the 3.14.22 page |
| "Two lanes (3.8)", "reads top to bottom", Start card | dropped as obsolete |
| Lead and usage screenshots, hub screenshot | guide |
