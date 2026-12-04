# Phase 81: Session log reader (tokens, context, skills)

## Status
- [x] Planning
- [x] Implementation
- [x] Implementation Review
- [ ] Complete

## Summary
tagteam records token usage only for headless turns (the `usage` table, Phase 31 and 55). The
arbiter's real workflow is interactive: a Claude tab and a Codex tab in iTerm2. Those turns record
nothing, so `tagteam usage` and the cockpit Usage tab are empty for most real work, and nothing
anywhere shows how full an agent's context is or which skills and subagents it used.

Both agents already write that information to their own session logs on this machine:

| | Claude Code | Codex |
|---|---|---|
| Where | `~/.claude/projects/<encoded project path>/<session>.jsonl` | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` |
| Tokens per request | `message.usage` on `assistant` lines | `token_count` events (`total_token_usage`, `last_token_usage`) |
| Context window size | not in the log | `model_context_window` |
| Limits | not in the log | `rate_limits.primary` / `.secondary` (`used_percent`, `resets_at`) |
| Skills available | `skill_listing` attachment (`names`, `skillCount`) | none |
| Skills and subagents used | `tool_use` blocks named `Skill` and `Agent` / `Task` | none |
| Subagent tokens | `<session>/subagents/*.jsonl` | none |
| Compactions | `system` lines, subtype `compact_boundary` | not checked |

(Field names verified on this machine on 2026-12-04, Claude Code and Codex as installed that day.
Names and counts only were read.)

This phase adds a reader for those logs and one CLI command that prints the result. It writes
nothing. Phase 82 puts the same data in the cockpit.

Phase 55 ruled transcript reading out of its own scope ("that would be its own phase"). This is
that phase.

### Where the idea came from
The RTK project (`rtk-ai/rtk`). Its hosted dashboard shows spend by project, model, agent and
session, and flags skills that are listed but never invoked. RTK gets that from a proxy that all
model traffic passes through. tagteam does not need a proxy: the agents' own logs hold the same
facts. RTK's open-source CLI also reads `~/.claude/projects/` (for shell commands, not tokens),
which is the precedent for the data source. No RTK code is used.

## Approaches considered
1. **A reader module inside tagteam (chosen by the arbiter, 2026-12-04).** Reads the logs on
   demand, writes nothing, covers both agents and interactive tabs. Kept free of other tagteam
   imports so it can be lifted into its own package if a second consumer appears.
2. **A separate package tagteam consumes.** Same reader, its own repo and release. Extra release
   overhead with one consumer today. Not ruled out later; approach 1 keeps the door open.
3. **A Claude Code status-line or hook capture.** Claude Code hands a status line exact live
   context figures, including the window size the transcript lacks. Claude-only, and it means
   installing settings into every project. Left as a possible later add-on for the Claude
   percentage.

## Scope

### 1. `tagteam/agentlogs.py` (new): the reader
Pure functions, standard library only, no other tagteam imports except `safe_read`-style guards
(see Technical approach). No writes of any kind.

- `claude_sessions(project_root, home=None)` and `codex_sessions(project_root, home=None)`:
  the session logs that belong to this project, newest first, as small records (path, session
  id, started, last activity, size).
- `read_claude(session)` and `read_codex(session)`: one summary dict per session log. They take
  a record from the functions above, not a path string, because every open is relative to a
  verified directory (see Technical approach).
- `summary(project_root, home=None, limit=1)`: what the CLI and Phase 82 call. `home` exists so
  tests never touch the real home directory.

The summary for one session, every field optional (`None` means "the log did not say"):

```
provider            claude | codex
session_id, started_at, last_activity_at
models              {model: {requests, input, output, cache_read, cache_write}}
totals              {requests, input, output, cache_read, cache_write}
context             {tokens, window, percent, as_of}
compactions         int
limits              [{name, used_percent, window_minutes, resets_at}]      (codex)
skills              {available: [names], used: {name: count}, never_used: [names]}   (claude)
subagents           {used: {type: count}, totals: {...token fields...}}              (claude)
unparsed_lines      int
partial             None | {bytes_read, bytes_total}    set when the byte ceiling cut the log off
notes               [str]    plain-language reasons a field is missing
```

Rules the reader follows:
- **Claude tokens are counted once per request.** One request is written as several `assistant`
  lines that repeat the same `usage` (348 lines for 205 requests in the sample). Group by
  `requestId`; a line without one is counted on its own.
- **Context is the last main-thread request**: `input_tokens + cache_read_input_tokens +
  cache_creation_input_tokens`. Sidechain lines and subagent files never set it.
- **Claude has no percentage.** The log does not carry the window size, and a hardcoded
  model-to-window table would be wrong the day a model or a larger-window variant ships.
  `context.window` and `context.percent` are `None` for Claude, with a note. Codex gets both
  from `model_context_window`.
- **Skills available** is the most recent `skill_listing` attachment. **Used** is every `Skill`
  tool call's `input.skill`. **Never used** is the difference, for this session only.
- **Subagents** are `Agent` / `Task` tool calls by `input.subagent_type`; their tokens come from
  the session's `subagents/*.jsonl` files and are reported separately from the main thread.
- **Codex accounting** (pinned by criterion 13; checked on the 36 rollout files here, 1,449
  `token_count` events, on 2026-12-04):
  - `info.total_token_usage` is a running total for the session. **Totals are the last event's
    snapshot. Snapshots are never added together.**
  - `input_tokens` includes `cached_input_tokens` (`total_tokens` = input + output in every
    event seen). So that a field means the same for both providers: `cache_read` =
    `cached_input_tokens`, `input` = `input_tokens - cached_input_tokens`, `cache_write` =
    `cache_write_input_tokens`, `output` = `output_tokens`. `reasoning_output_tokens` is not
    added to anything. If cached exceeds input, nothing is subtracted and a note says so.
  - **Context is `info.last_token_usage.input_tokens` of the last event** (the size of the
    latest prompt, cached part included), with `model_context_window` from the same event.
    The running total is never used for context. No window or a zero window: percent is `None`.
  - **Repeated totals**: an event whose `total_token_usage` equals the previous event's is not a
    new request (7 seen). `requests` counts the distinct snapshots.
  - **Missing usage**: an event with no `info`, or without `total_token_usage`, adds nothing to
    tokens and is counted in a note; its `rate_limits` are still read. No event with usage:
    totals and context are `None`. (None seen here; `info: null` is known from earlier Codex
    versions.)
  - **Model attribution**: each distinct snapshot's increase over the previous one goes to the
    `model` of the latest `turn_context` line before it (`unknown` if there is none yet). The
    per-model figures add up to the totals exactly. If a running total ever goes down (not
    seen), `models` is `None` with a note and the totals stay the last snapshot.
  - Limits are the last event's `rate_limits.primary` / `.secondary`.
- **Nothing else leaves the log.** No prompt text, message text, tool input, command, file path
  or thinking is ever returned. The only strings taken from a log are model names, skill names,
  subagent type names, ids and timestamps.

### 2. Which sessions belong to the project
- Claude: the directory `~/.claude/projects/<encoded>` where `<encoded>` is the project root with
  every character outside `[A-Za-z0-9]` replaced by `-`. A session is accepted only if its lines
  carry a `cwd` equal to the project root or inside it. A directory that matches by name but
  whose sessions say another `cwd` is skipped with a note.
- Codex: rollout files whose `session_meta.payload.cwd` is the project root or inside it. Only
  the first line of each file is read to decide, through the same guarded open and under the
  same per-line ceiling as a full read; a file whose first line is not a `session_meta` (7 of
  the 36 here, an older layout) or is over the ceiling does not match. The scan covers the last
  14 days of dated directories.
- "Inside the project root" compares path components, not string prefixes: with root
  `/a/proj`, a `cwd` of `/a/proj/sub` matches and `/a/proj-2` does not.
- **Membership is confirmed on the read that is summarized** (impl review, round 1). Discovery
  only proposes candidates. A Claude session counts when the lines of the log actually read
  carry a `cwd` in the project; a Codex session when the first line of the log actually read is
  a `session_meta` whose `cwd` is in the project (the probe was an earlier open, and the file
  may have been replaced since). A candidate that fails is skipped with a note and the search
  goes on, newest first, with no cutoff, until the requested number of sessions is found.
- `cwd`, start time and `entrypoint` are taken from any line, not only lines that carry usage:
  until all three are known every line of a Claude log is parsed.
- The session's subagent directory is looked for only when the log's file name is a plain id
  (never `.` or `..`). A subagent log over the byte ceiling sets `subagents.partial`, and the
  text marks the subagent tokens `at least`; the main thread's context is unaffected.
- "Current" is the most recently modified matching session per provider. Role names come from
  `tagteam.yaml` (`claude` is the lead here, `codex` the reviewer). When both roles use the same
  provider the output is labelled by provider only; the reader does not guess which tab is which.

### 3. `tagteam context` (new command)
```
$ tagteam context
claude (lead)   session 5fb46ea4, last activity 7:33 AM PST
  context   181,667 tokens (window size not in Claude's log)   1 compaction
  tokens    205 requests: 1.2k in, 31k out, 14.1M cache read, 402k cache write
  models    claude-fable-5-2 195, claude-opus-5-5 10
  skills    14 available, 2 used (tagteam:handoff 6, superpowers:brainstorming 1), 12 never used
  subagents Explore 3, tagteam:verifier 1 (410k in, 9k out)

codex (reviewer)   session 019ac3e1, last activity 7:12 AM PST
  context   35,826 of 258,400 tokens (14%)
  tokens    122k in (94k cached), 294 out
  limits    5-hour 76% used, resets 11:08 AM PST; weekly 15% used
```
- `--json`: the summary dicts.
- `--all [N]`: the newest N sessions per provider (default 5) as one line each.
- `--skills`: the full available / used / never-used lists.
- No dollar figures. Times in the machine's local zone.
- Added to `READ_ONLY_COMMANDS` and `_read_only_summary`; listed in `--help` and the README
  command list.
- No session found for a provider: one line saying so and where it looked. Exit 0.

### 4. Tests (`tests/test_agentlogs.py`)
Fixtures are real session logs reduced by a script to the fields the reader uses, with all text
content dropped (the same rule as `tests/fixtures/codex_tails/`: captured, not hand-written). The
reduction script is committed under `tests/fixtures/agentlogs/`, keeps only an allowlist of
keys, and is itself run against the marker log of criterion 6.

Cases that no captured log contains (missing usage, a falling total, a log over the ceiling,
the marker log) are small logs built in the test from numbers and field names only, and are
labelled as constructed.

## Out of scope
- Any write: no database rows, no snapshots, no files under `.tagteam/`. Claude Code deletes old
  session logs (three exist for this project today), so history is not durable. Keeping history
  is a later phase if wanted.
- Per-phase or per-round attribution of interactive tokens (matching request timestamps to cycle
  rounds). Sessions are reported whole.
- Merging with the `usage` table or changing `tagteam usage`, `report`, or the Usage tab.
- A Claude context percentage (see approach 3).
- The cockpit panel: Phase 82.
- Any change to `read_api.STABLE`.
- Listing MCP servers, hooks or plugins. `doctor` already lists configured MCP servers and hooks.
- Compressing or filtering command output (the part of RTK the arbiter chose not to adopt).
- Other agents (Gemini, Cursor).

## Technical approach
- **Guarded streaming read.** Session logs are megabytes (4.8 MB in the sample), so the bounded
  whole-file read in `safe_read` does not fit. `agentlogs` opens with `O_NOFOLLOW | O_NONBLOCK`,
  checks `fstat` for a regular file, and reads line by line with a byte ceiling (64 MB) and a
  per-line ceiling (lines over 8 MB are skipped and counted in `unparsed_lines`; `prompt_snapshot`
  and `api-request-blob` lines are large and carry nothing the reader needs).
- **The guard covers the whole path, anchored at `home`.** `O_NOFOLLOW` protects the last
  component only, so a symlinked parent would be followed. Nothing below the supplied `home` is
  trusted: `.claude`, `.claude/projects`, `.codex` and `.codex/sessions` are checked like every
  directory under them (Claude project directory, session directory, `subagents/`, Codex year /
  month / day). `home` itself is taken as given (it is the caller's argument, `Path.home()` in
  the CLI).
  - **Walk by descriptor, not by path.** Each directory is opened relative to its already
    verified parent: `os.open(name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=parent_fd)`,
    then `fstat` must say directory. Listing is `os.scandir(fd)`, entries are accepted by their
    `lstat` type, and every log is opened with `dir_fd=` its verified directory through the
    guarded open above (the Codex first-line probe included). No open after the first uses a
    path string, so replacing a parent with a symlink after it was checked cannot redirect a
    later open: the descriptor still names the directory that was verified.
  - A symlink or non-directory at any level ends that branch with a note and is never followed.
    A symlinked `.claude` or `.codex` means that provider reports no sessions, with the note.
  - Where the platform lacks `dir_fd` opens or `O_NOFOLLOW` (`anchored()` is false: Windows),
    **no log is discovered or opened**: each provider reports no sessions with a note, exit 0.
    There is no path-based fallback, because it cannot keep the parent-replacement guarantee
    (reviewer's ruling, plan round 3). Criterion 14 covers this branch.
- **A log over the byte ceiling is reported as partial, never as current.** The reader reads up
  to the ceiling (a `max_bytes` argument, 64 MB by default, so tests can lower it) and sets
  `partial`. In a partial summary every "latest" value is `None` with a note: `context`,
  `limits`, `skills.available` and `skills.never_used`. Counted values (`totals`, `models`,
  `compactions`, `skills.used`, `subagents`) are kept as lower bounds. The text output says so
  on its own line (`partial: read the first 64 MB of 91 MB; context and limits not shown, counts
  are at least`) and prefixes those counts with `at least`. Exit 0. A session still being
  written is not partial: the read stops at the size seen at open, and an unfinished last line
  is the ordinary truncated-line case.
- **Cheap rejection.** A line is JSON-parsed only if it contains one of the few markers the reader
  cares about (`"usage"`, `"tool_use"`, `"skill_listing"`, `"compact_boundary"`, `"token_count"`,
  `"session_meta"`, `"turn_context"`). Measure before adding anything cleverer.
- **Fail soft, never guess.** These formats are undocumented and change between releases. A line
  that does not parse, or parses to an unexpected shape, is counted and skipped. A field that
  cannot be read is `None` with a note. No exception from a log's content reaches the CLI.
- **No dependency on the rest of tagteam.** The CLI wrapper resolves the project root and the
  role names and passes them in.

## Files
- `tagteam/agentlogs.py` (new)
- `tagteam/cli.py`: dispatch, help, read-only allowlist
- `tests/test_agentlogs.py` (new), `tests/fixtures/agentlogs/` (new)
- `README.md`: command list
- `CLAUDE.md`: one architecture bullet
- `docs/roadmap.md`

## Success criteria
1. On this repo, `tagteam context` prints the current Claude session and the current Codex
   session, and the Claude request count and token totals equal an independent count of distinct
   `requestId`s in the same file.
2. A fixture where one request spans four lines is counted once.
3. Codex context shows tokens, window and percent from the log; Claude shows tokens and no
   percent, with the note.
4. Skills: available, used with counts, and never used match the fixture; a session with no
   `skill_listing` reports skills as unknown, not as zero.
5. Subagent calls are counted by type, and subagent tokens are reported apart from the main
   thread.
6. A test builds a log with a marker string in every text-bearing field (prompt, message text,
   tool input, command, thinking), including the free-form siblings of the fields the reader
   does take (`prompt`, `description` and `args` beside `subagent_type` and `skill` in `Agent`
   and `Skill` inputs), and asserts the marker appears nowhere in the summary, the text output
   or the JSON output. The fixture reduction script run on the same log emits no marker and no
   key outside its allowlist.
7. Truncated last line, non-JSON line, unknown line types, a renamed `usage` key and an empty
   file each produce a summary with `unparsed_lines` or a note, and exit 0.
8. A symlinked session file, a FIFO and a directory in place of a log are refused without
   blocking. So are: a symlinked directory holding a normal log, at each level (Claude project
   directory, `subagents/`, a Codex day directory), which contributes no session and produces a
   note; and a FIFO named like a rollout file met by the Codex first-line probe, which returns
   without blocking (the test fails on a timeout). A rollout whose first line is over the
   per-line ceiling does not match and is not read further.
   Symlinks at the provider and log-root levels, for both providers (`.claude`,
   `.claude/projects`, `.codex`, `.codex/sessions`, each pointing at a directory tree with a
   valid matching log): no session, a note, and the target's files are never opened. Parent
   replacement: after the reader has opened a directory, the test renames it away and puts a
   symlink to a decoy tree (a different session with different totals) in its place before the
   logs are opened (a hook between listing and opening); the summary is the original session's
   or nothing, never the decoy's.
9. A project directory that matches by name but whose sessions carry another `cwd` is skipped.
   A sibling directory that shares the root's string prefix (`proj-2` beside `proj`) does not
   match, for Claude and for Codex.
10. `TAGTEAM_READ_ONLY=1 tagteam context` works. After a run, `git status` is clean and no file
    under `.tagteam/`, `~/.claude/` or `~/.codex/` has a changed mtime (checked in a temp home).
11. `tagteam context` on the 4.8 MB sample finishes in under 2 seconds on this machine.

12. Partial log: with `max_bytes` lowered so that a later request (larger context, more tokens)
    lies beyond it, `partial` carries both byte counts; `context`, `limits`, `skills.available`
    and `skills.never_used` are `None`; the totals equal the requests inside the ceiling only;
    the text output has the `partial:` line and `at least`; the JSON has the same values. The
    same log read with the default ceiling gives the later request's context and `partial: None`.
13. Codex accounting, on a log with at least five `token_count` events that includes a repeated
    total, an event without `info`, and a model switch, with exact expected numbers: totals equal
    the last snapshot (cached input reported as `cache_read` and not also inside `input`);
    `requests` excludes the repeat; context equals the last event's `last_token_usage.input_tokens`
    and its percent of `model_context_window`; the two models' figures add up to the totals. The
    numbers are chosen so that adding snapshots together, counting cached input twice, or using
    the running total as context each gives a different answer. A falling total gives
    `models: None` and a note.

14. Without the descriptor capability (simulated), no directory and no log is opened, both
    providers report no sessions with a note, and the command exits 0.

## Risks and open questions for the reviewer
- **Format drift is the main risk.** The fields were verified on one machine on one day. The
  design answer is criterion 7 plus "unknown, never a guess". Printing the Claude Code / Codex
  version that wrote the log stays optional (reviewer, round 1) and is not in this phase.
- **Codex also writes `token_usage_record` lines** (with `model`, `turn_token_usage`,
  `thread_token_usage`). Seen on 2026-12-04, not studied. The reader does not use them;
  `token_count` plus `turn_context` is enough for criterion 13.
- **Headless sessions also write logs.** Settled in implementation: across the 76 Claude project
  directories on this machine (2026-12-04) `entrypoint` is `cli` (71,907 lines), `claude-desktop`,
  `claude-vscode` or `sdk-cli` (195 lines). Every `sdk-cli` session is in a pytest temp project
  of the launchpad test that starts `claude -p`, so `sdk-cli` is taken to mean headless.
  "Current" prefers a session that is not `sdk-cli` and falls back to a headless one, with a
  note, when nothing else exists; `--all` lists both and tags the headless ones. Not verified:
  a live `claude -p` run in a real project, and what `codex exec` writes (no such Codex log
  exists here; the newest matching Codex session is used).
- **Codex scan cost.** Reading the first line of every rollout in 14 days of directories is
  cheap at 35 files; not measured at thousands.
- **The command name.** `tagteam context` is the lead's call (it shows more than context;
  `tagteam session` is taken by terminal management).

## Closeout
Implemented as planned, with the reviewer's additions from both cycles: the walk is anchored at
`home` and goes by descriptor, with no path-based fallback where the platform cannot do it; a
log over the byte ceiling is reported as partial; Codex accounting is pinned by exact numbers;
membership is confirmed on the log actually read; no candidate cutoff.

- `tagteam/agentlogs.py` (new), `tagteam/cli.py` (`context_command`, help, read-only allowlist).
- `tests/test_agentlogs.py`: 70 tests. `tests/fixtures/agentlogs/`: `reduce.py`, one captured
  Claude session with two subagent logs, two captured Codex rollouts.
- `README.md`, `CLAUDE.md`.

Verification:
- Gate at `9cff0bc`: 2,807 passed, 7 skipped.
- On this repo's three real Claude sessions (36, 19 and 205 requests) the request count and the
  four token totals equal an independent count of distinct `requestId`s.
- `tagteam context --all 5` over those logs (the largest 4.8 MB): 0.10 s.
- Mutation check before the first submission: six rules broken one at a time, each failed tests.
  The 11 review regressions all fail against the first submission's reader.
- Not verified: Windows (the no-capability branch is simulated); Linux outside CI; a live
  `claude -p` run in a real project and what `codex exec` logs; scan time in a Claude project
  directory with many large logs (reviewer's note at approval).

### Cycle report
```
Phase report: session-log-reader - plan approved r3 · impl approved r2
  plan   3 rounds · 2 change requests · 0 bounces
  impl   2 rounds · 1 change request · 0 bounces · gate 2 runs, 12m 40s
  time   start→approve 32m 45s · implementation before first submit 12m 35s
         lead 4m 38s (3 spans, 2 unknown) · reviewer 2m 52s (5 spans) · gate 12m 41s (2 spans)  (elapsed; includes relay wait)
  usage  no usage rows stored under this phase
  turns  matched 0 of 10 · no token data 0 · unmatched 8 · unknown 2
```
