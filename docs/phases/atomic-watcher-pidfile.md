# Phase 86: The watcher pidfile is replaced atomically

## Status
- [x] Planning (arbiter's request, 2026-12-23; no plan cycle, a small change noted in the backlog during Phase 80)
- [x] Implementation
- [x] Implementation Review: approved round 1 (2026-12-23); gate: 2,813 passed, 7 skipped at `81a75b6`
- [x] Complete: merged 2026-12-23 (PR #75), released in 3.14.18

## Summary
`write_pidfile()` wrote `.tagteam/watcher.json` with `Path.write_text`, which empties the file and
then fills it, while its readers (cockpit, hub, `launch`) take no lock. This is the shape Phase 80
fixed for the turn slot marker.

Impact is small, and it was never seen failing. At a normal start there is no previous pidfile, so
an empty file and a missing one read the same: no watcher recorded. What the old write could do:
- leave a file that does not parse if the process was killed half way;
- lose the previous record when the write failed (a full disk) or was stopped;
- show a reader no record, where there was a stale one, for an instant.

## Scope
1. `write_pidfile()` publishes through `headless._write_marker()` (Phase 80): a temporary file in
   `.tagteam/`, then `os.replace`. It stays best-effort: an `OSError` returns `None`.
2. `_discard_own_pidfile()` keeps removing a pidfile that does not parse. A watcher killed while
   running an earlier version can still have left one. Only its comment changes.

A process killed with SIGKILL between the two steps can leave `.watcher.json.<pid>.<hex>.tmp` in
`.tagteam/`. Nothing reads or prunes it; it is harmless and rare.

If `watcher.json` is a symlink, the link itself is now replaced; before, the write went through it.

Not in scope: readers (`read_pidfile()` still returns `None` for a file it cannot parse); Windows
behaviour of the replace retry, which has only simulated tests from Phase 80.

## Files
- `tagteam/watcher.py`, `tagteam/headless.py` (docstring only)
- `tests/test_watcher_lock.py`

## Success Criteria
- Just before the new record is in place, a reader still gets the complete previous one (test).
- A failed or interrupted write keeps the previous record and leaves no temporary file (tests).
- The Phase 79 startup-stop tests still pass.
