# Phase 84: Tests start with no remembered project root

## Status
- [x] Planning (arbiter: "let's continue, your choice", 2026-12-23; no plan cycle, a small test-only change)
- [x] Implementation
- [x] Implementation Review: approved round 1 (2026-12-23); gate: 2,810 passed, 7 skipped at `b7d302b`
- [x] Complete: merged 2026-12-23 (PR #73), released in 3.14.16

## Summary
`state._resolve_project_root()` remembers its first answer for the life of the process. That is
right for a CLI run and wrong for a test suite: a test that writes state without naming a
directory writes into whichever project an earlier test resolved. The full suite passes only
because of its file order; a focused selection can fail.

Evidence (2026-12-23): `pytest tests/test_roadmap_board.py tests/test_roadmap.py` failed three
`TestStateCLIFlags` tests, on 3.14.14 and 3.14.15 alike. The root was left behind by
`test_roadmap_board.py::TestBoardAndCli::test_cli_and_json_match_board`. Resetting it before each
test made the same selection pass.

## Scope
1. An autouse fixture in `tests/conftest.py` clears `state._cached_project_root` for every test.
2. `tests/test_conftest_isolation.py`: two identical tests that check for a clean start and then
   leave a root behind; whichever runs second fails without the fixture.

Not in scope: the resolver itself (no product defect); removing the resets that individual test
files already do (now redundant, harmless).

## Files
- `tests/conftest.py`, `tests/test_conftest_isolation.py`

## Success Criteria
- The failing selection above passes.
- The new test fails without the fixture and passes with it.
- No test writes handoff state into the checkout as a result of the reset.
