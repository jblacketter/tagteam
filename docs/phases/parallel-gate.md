# Phase 85: The gate runs the suite in parallel

## Status
- [x] Planning (arbiter approved the approach, 2026-12-23: add pytest-xdist, switch the gate to 6 workers; no plan cycle)
- [x] Implementation
- [x] Implementation Review: approved round 1 (2026-12-23); gate: 2,810 passed, 7 skipped in 1m18s at `5b4898e`
- [x] Complete: merged 2026-12-23 (PR #74), released in 3.14.17

## Summary
Every submission waits for one full-suite run, about 6 min 20 s in one process. The time is spread
out: no test takes more than about 12 s, and the 68 tests of 1 s or more account for half of it, so
running tests side by side gains more than tuning single tests. With 6 `pytest-xdist` workers the
same 2,810 tests take about 75 to 80 s on the arbiter's 8-core Mac.

## Scope
1. A `dev` dependency group (`pytest`, `pytest-xdist`) in `pyproject.toml`, locked in `uv.lock`.
   Dependency groups are not written to the built package's metadata, so users never install it.
2. This repo's gate command in `tagteam.yaml` gains `-n 6 --dist worksteal`. Six workers leave
   two cores for the agents and the watcher.
3. `tests/test_bench.py`: the "no replay folder left behind" check looked in the machine's shared
   temp directory, so a folder in use by another test process failed it (and its fallback called a
   function that does not exist). The bench tests now use a temp directory of their own.
4. `scripts/project-helper.sh install-dev` installs the new group; it named an extra that never existed.

Not in scope: CI, which keeps running the suite in one process as an independent check; any
change to the gatekeeper itself or to the default for other projects.

## Files
- `pyproject.toml`, `uv.lock`, `tagteam.yaml`, `tests/test_bench.py`, `scripts/project-helper.sh`, `CLAUDE.md`

## Stability evidence (2026-12-23)
Each run is the full suite with 6 workers: 2,810 tests, 7 skipped.

| Runs | Condition | Result | Time |
|---|---|---|---|
| 1 + 4, before the bench fix | alone | all passed | 73 to 80 s |
| 6, before the bench fix | two suites at once | 4 passed, 2 failed (the bench test in scope item 3) | 115 to 120 s |
| 8, after the fix | two suites at once | all passed | 111 to 116 s |
| 2, after the fix | alone | all passed | 75 s |

The bench failure is reproducible on demand by planting a `tagteam-bench-*` folder in the temp
directory: the old test fails every time, the fixed one passes.

## Success Criteria
- The gate reports the same passed and skipped counts as the one-process run.
- Ten repeated runs pass, most of them with two suites running at once.
- The built wheel's metadata lists no development dependency.
