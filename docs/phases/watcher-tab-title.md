# Phase 83: The watcher tab is titled "The Watcher"

## Status
- [x] Planning (arbiter's request, 2026-12-14; no plan cycle, a small already-made change)
- [x] Implementation
- [x] Implementation Review: approved round 1 (2026-12-14); gate: 2,808 passed, 7 skipped at `057f3cd`
- [x] Complete: merged 2026-12-14 (PR #72), released in 3.14.15

## Summary
In an iTerm2 session started with `tagteam session start --launch`, the watcher tab reads
`cd (python)`. `create_session` does `set name to "Watcher"`, but a shell that titles a tab
after the command it runs (oh-my-zsh does) renames it to the first word of the launch line, and
since Phase 76 every launch line starts with `cd <dir> && `. The arbiter asked for the tab to be
called "The Watcher".

Evidence (throwaway iTerm2 window, 2026-12-14, session `name` read over AppleScript):
`Watcher (-zsh)` after `set name`; `cd (sleep)` while `cd /tmp && sleep 6` ran;
`The Watcher (sleep)` while `cd /tmp && printf '\033]1;The Watcher\007' && sleep 6` ran.

## Scope
1. iTerm2: the tab is named `The Watcher` (`iterm.WATCHER_TAB_TITLE`), and the watcher's launch
   line sets the title itself with OSC 1 after the `cd` (`_WATCHER_TITLE_CMD`), so it holds for
   as long as the watcher runs.
2. Terminal.app: the watcher window's custom title becomes `The Watcher` (`_ROLE_TITLES`).

Not in scope: the `(python)` job suffix (iTerm2's profile title setting, the user's choice);
the Lead and Reviewer tabs (the agents title their own); tmux pane titles; printed prose
(`Tab 2: Watcher`).

## Files
- `tagteam/iterm.py`, `tagteam/terminal.py`
- `tests/test_iterm.py`, `tests/test_terminal.py`

## Success Criteria
- The iTerm2 watcher launch line is `cd <dir> && printf '\033]1;The Watcher\007' && <watch command>`
  and the creating AppleScript sets the name `The Watcher` (test).
- Terminal.app titles the watcher window `The Watcher` (test).
- Live: a real iTerm2 session running the real launch line through `write_text_to_session`
  reports the name `The Watcher (python3)`.
