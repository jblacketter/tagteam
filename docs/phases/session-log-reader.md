# Phase 81: Session log reader (tokens, context, skills)

## Status
- [ ] Planning
- [ ] Implementation
- [ ] Implementation Review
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
- `read_claude(path)` and `read_codex(path)`: one summary dict per session log.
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
- **Nothing else leaves the log.** No prompt text, message text, tool input, command, file path
  or thinking is ever returned. The only strings taken from a log are model names, skill names,
  subagent type names, ids and timestamps.

### 2. Which sessions belong to the project
- Claude: the directory `~/.claude/projects/<encoded>` where `<encoded>` is the project root with
  every character outside `[A-Za-z0-9]` replaced by `-`. A session is accepted only if its lines
  carry a `cwd` equal to the project root or inside it. A directory that matches by name but
  whose sessions say another `cwd` is skipped with a note.
- Codex: rollout files whose `session_meta.payload.cwd` is the project root or inside it. Only
  the first line of each file is read to decide. The scan covers the last 14 days of dated
  directories.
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
reduction script is committed under `tests/fixtures/agentlogs/`.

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
   tool input, command, thinking) and asserts the marker appears nowhere in the summary, the
   text output or the JSON output.
7. Truncated last line, non-JSON line, unknown line types, a renamed `usage` key and an empty
   file each produce a summary with `unparsed_lines` or a note, and exit 0.
8. A symlinked session file, a FIFO and a directory in place of a log are refused without
   blocking.
9. A project directory that matches by name but whose sessions carry another `cwd` is skipped.
10. `TAGTEAM_READ_ONLY=1 tagteam context` works. After a run, `git status` is clean and no file
    under `.tagteam/`, `~/.claude/` or `~/.codex/` has a changed mtime (checked in a temp home).
11. `tagteam context` on the 4.8 MB sample finishes in under 2 seconds on this machine.

## Risks and open questions for the reviewer
- **Format drift is the main risk.** The fields were verified on one machine on one day. The
  design answer is criterion 7 plus "unknown, never a guess". Is that enough, or should the
  output also print the Claude Code / Codex version the log was written by?
- **Headless sessions also write logs.** A panel lens or briefer run in this project may be the
  most recently modified Claude session. Claude lines carry an `entrypoint` field; the values
  seen for headless versus interactive runs are not yet verified. If they differ reliably,
  "current" should prefer the interactive session. To settle in implementation, with evidence.
- **Codex scan cost.** Reading the first line of every rollout in 14 days of directories is
  cheap at 35 files; not measured at thousands.
- **The command name.** `tagteam context` is the lead's call (it shows more than context;
  `tagteam session` is taken by terminal management).
