"""
iTerm2 AppleScript integration for handoff orchestration.

Creates iTerm2 tabs (one per agent role) and sends commands via
AppleScript's `write text`. Each tab is an independent terminal session --
no pane sharing, no nesting, no corruption.
"""

import os
import shlex
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from tagteam.tabs import (  # noqa: F401  (re-exported: patch points + callers)
    SESSION_FILE,
    SUBMIT_DELAY_S,
    _find_session_file,
    _read_session_file,
    _session_file_path,
    _write_session_file,
)
_ITERM_LAUNCH_TIMEOUT_S = 10.0
_ITERM_POLL_INTERVAL_S = 0.2
_ITERM_READY_PROBE = 'tell application "iTerm2" to count windows'
_ITERM_BUNDLE_ID = "com.googlecode.iterm2"
# Phase 76: how long a new tab gets to reach the project directory (per try).
_TAB_DIR_TIMEOUT_S = 5.0
_TAB_DIR_POLL_S = 0.25


def _osascript(script: str) -> str:
    """Execute AppleScript and return stdout."""
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode != 0:
        raise RuntimeError(f"osascript failed: {result.stderr.strip()}")
    return result.stdout.strip()


def iterm_is_running() -> bool:
    """Check if iTerm2 is currently running."""
    try:
        out = _osascript(
            'tell application "System Events" to '
            '(name of processes) contains "iTerm2"'
        )
        return out == "true"
    except Exception:
        return False


def _launch_iterm_via_launchservices() -> None:
    """Launch iTerm2 via macOS LaunchServices (`open -b <bundle-id>`).

    AppleScript's `launch` verb can fail with -1728 (errAENoSuchObject) when
    iTerm2 isn't registered in the osascript process's terminology cache —
    typically after a full quit. `open -b` goes through LaunchServices, which
    uses a system-wide bundle index and works regardless of whether the app
    bundle on disk is named `iTerm.app` or `iTerm2.app`. Errors are swallowed:
    the probe in `_ensure_iterm_ready` is the authoritative readiness signal.
    """
    try:
        subprocess.run(
            ["open", "-b", _ITERM_BUNDLE_ID],
            capture_output=True, timeout=10, check=False,
        )
    except (subprocess.SubprocessError, OSError):
        pass


def _ensure_iterm_ready() -> None:
    """Ensure iTerm2 is running AND its scripting dictionary is loaded.

    Checking process existence is not enough on cold launch: iTerm2 registers
    its AppleScript dictionary with macOS after the process appears, and
    compiling a script against iTerm2's terms will fail until the dictionary
    is registered. We poll with a trivial scripted command that exercises
    the dictionary; once it compiles and runs, the main script will too.
    """
    if not iterm_is_running():
        _launch_iterm_via_launchservices()

    deadline = time.monotonic() + _ITERM_LAUNCH_TIMEOUT_S
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            _osascript(_ITERM_READY_PROBE)
            return
        except RuntimeError as e:
            last_error = e
            time.sleep(_ITERM_POLL_INTERVAL_S)
    raise RuntimeError(
        f"iTerm2 scripting did not become ready within "
        f"{_ITERM_LAUNCH_TIMEOUT_S:.0f}s: {last_error}"
    )


WATCHER_TAB_TITLE = "The Watcher"
# `set name` alone does not survive the launch: a shell that titles the tab
# after the command it runs (oh-my-zsh does) renames it to the line's first
# word, "cd". The launch line therefore sets the title itself (OSC 1), after
# the shell's own retitle and for as long as the watcher runs.
_WATCHER_TITLE_CMD = f"printf '\\033]1;{WATCHER_TAB_TITLE}\\007' && "


def create_session(project_dir: str, launch: bool = False) -> bool:
    """Create an iTerm2 window with 3 named tabs: Lead, The Watcher, Reviewer
    (the lead's alone with `reviewer_runs: inline`).

    Each tab cd's to project_dir. Session IDs are saved to
    .handoff-session.json for the watcher to discover.

    If launch=True, auto-starts agents and watcher using commands from
    tagteam.yaml (falls back to agent name lowercase).
    """
    existing = _read_session_file(project_dir)
    if existing:
        if _any_session_alive(existing):
            print(f"Session file already exists: {_find_session_file(project_dir) or _session_file_path(project_dir)}")
            from tagteam.session import close_advice
            print(close_advice(project_dir, "iterm2"))
            return False
        stale_path = _find_session_file(project_dir) or _session_file_path(project_dir)
        print(f"Stale session file found (no live iTerm2 tabs): {stale_path}")
        print("  Removing and creating a fresh session.")
        try:
            stale_path.unlink()
        except OSError:
            pass

    # Cold-launched iTerm2 opens its own default window, so we need to reuse
    # it. When iTerm2 is already running, we must NOT reuse the current
    # window — it may contain the user's unrelated work.
    was_running = iterm_is_running()
    try:
        _ensure_iterm_ready()
    except RuntimeError as e:
        print(f"iTerm2 failed to launch: {e}")
        print("  Is iTerm2 installed? Alternatives:")
        print("    tagteam session start --backend tmux")
        print("    tagteam session start --backend manual")
        return False

    # Resolve launch commands if requested
    lead_cmd = reviewer_cmd = None
    if launch:
        from tagteam.session import _read_launch_commands
        cmds = _read_launch_commands(project_dir)
        if cmds:
            lead_cmd, reviewer_cmd = cmds
        else:
            launch = False  # Config missing — fall back to no-launch

    abs_dir = str(Path(project_dir).resolve())

    if was_running:
        # Always create a fresh window so we don't clobber the user's other work
        window_clause = '    create window with default profile\n'
    else:
        # Cold launch: iTerm2 created a default window; reuse it if present
        window_clause = (
            '    if (count of windows) = 0 then\n'
            '        create window with default profile\n'
            '    end if\n'
        )

    from tagteam.session import ONE_WINDOW_NOTE, session_roles
    roles = session_roles(project_dir)
    titles = {"watcher": WATCHER_TAB_TITLE, "reviewer": "Reviewer"}
    other_tabs = "".join(
        f'        set {role}Tab to (create tab with default profile)\n'
        f'        tell current session of {role}Tab\n'
        f'            set name to "{titles[role]}"\n'
        f'            write text "cd {abs_dir}"\n'
        f'        end tell\n'
        f'        set {role}Id to unique ID of current session of {role}Tab\n'
        for role in roles[1:]
    )

    # AppleScript: activate iTerm2, get a window, and set up the tabs.
    # Launch commands are sent AFTER session file is written to avoid the
    # watcher starting before .handoff-session.json exists.
    script = (
        'tell application "iTerm2"\n'
        '    activate\n'
        + window_clause +
        '    tell current window\n'
        '        tell current session of current tab\n'
        '            set name to "Lead"\n'
        '            write text "cd ' + abs_dir + '"\n'
        '        end tell\n'
        '        set leadId to unique ID of current session of current tab\n'
        + other_tabs +
        '        select first tab\n'
        '    end tell\n'
        '    return ' + ' & "," & '.join(f"{role}Id" for role in roles) + '\n'
        'end tell'
    )

    try:
        result = _osascript(script)
    except RuntimeError as e:
        print(f"Error creating iTerm2 session: {e}")
        return False

    ids = [s.strip() for s in result.split(",")]
    if len(ids) != len(roles):
        print(f"Unexpected response from iTerm2: {result}")
        return False

    session_data = {
        "backend": "iterm2",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "project_dir": abs_dir,
        "tabs": {role: {"session_id": sid} for role, sid in zip(roles, ids)},
    }
    _write_session_file(project_dir, session_data)

    # Send launch commands AFTER session file exists so the watcher
    # can find .handoff-session.json on startup.
    # Pass raw commands — write_text_to_session() handles escaping internally.
    if launch:
        from tagteam.session import (
            AGENT_READY_TAIL_LINES,
            PRIME_MESSAGE,
            _watcher_command,
            wait_for_agent_ready,
        )

        # Phase 76: shell startup can eat the typed `cd` (oh-my-zsh's [Y/n]
        # update read took its `c`), leaving a tab in ~. Nothing launches
        # until every tab we can check is in the project, and each launch
        # line carries its own `cd` so a mangled line fails visibly instead.
        tabs = dict(zip(roles, ids))
        if not _wait_for_tab_dirs(tabs, abs_dir):
            return False
        cd_prefix = f"cd {shlex.quote(abs_dir)} && "
        write_text_to_session(tabs["lead"], cd_prefix + lead_cmd)
        if "reviewer" in tabs:
            write_text_to_session(tabs["reviewer"], cd_prefix + reviewer_cmd)
        if "watcher" in tabs:
            # Start watcher last — agents need a moment to initialize
            watcher_cmd = _watcher_command(project_dir, "iterm2")
            write_text_to_session(tabs["watcher"], cd_prefix + _WATCHER_TITLE_CMD + watcher_cmd)
        # Auto-prime each agent once ITS prompt is visible. A fixed sleep
        # raced Claude Code's startup (MCP init etc.) and the prime was
        # silently discarded while the reviewer, which boots faster, got it.
        print("  Waiting for agents to start before priming...")
        for sid, label in [(tabs[r], r) for r in ("lead", "reviewer") if r in tabs]:
            wait_for_agent_ready(
                lambda sid=sid: get_session_contents(sid, last_n_lines=AGENT_READY_TAIL_LINES),
                label=label,
            )
            write_text_to_session(sid, PRIME_MESSAGE)

    launched = " (launched)" if launch else ""
    print(f"Created iTerm2 session with {len(roles)} tab{'s' if len(roles) > 1 else ''}{launched}:")
    print()
    if len(roles) == 1:
        print(f"  Lead - {lead_cmd if launch else 'start your lead agent here'}")
        print(ONE_WINDOW_NOTE)
    elif launch:
        print(f"  Tab 1: Lead     - {lead_cmd}")
        print("  Tab 2: Watcher  - running")
        print(f"  Tab 3: Reviewer - {reviewer_cmd}")
    else:
        print("  Tab 1: Lead     - start your lead agent here")
        print("  Tab 2: Watcher  - start the watcher here")
        print("  Tab 3: Reviewer - start your reviewer agent here")
    print()
    print(f"  Session file: {_session_file_path(project_dir)}")
    return True


def _session_path(session_id: str) -> str:
    """A session's working directory as iTerm2 reports it (`session.path`;
    no shell integration needed). "" while unknown — a new tab says
    `missing value` until its shell has started — or on any failure."""
    script = f'''
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if unique ID of s is "{session_id}" then
                        return (variable named "session.path") of s
                    end if
                end repeat
            end repeat
        end repeat
        return ""
    end tell
    '''
    try:
        path = _osascript(script).strip()
    except Exception:
        return ""
    return "" if path == "missing value" else path


def _same_dir(path: str, abs_dir: str) -> bool:
    # iTerm2 reports the path as the shell sees it (`/tmp`, not `/private/tmp`).
    return os.path.realpath(path) == os.path.realpath(abs_dir)


def _wait_for_tab_dirs(
    roles: dict[str, str],
    abs_dir: str,
    timeout: float = _TAB_DIR_TIMEOUT_S,
    poll: float = _TAB_DIR_POLL_S,
) -> bool:
    """Wait until every tab in ``roles`` ({role: session id}) is in ``abs_dir``.

    A tab still elsewhere at the deadline gets its `cd` re-sent once (the
    startup read that ate it has finished by then) and a second deadline.
    False — after printing the role, its path and its last lines — when a
    tab is still elsewhere after that. A tab whose path never becomes
    readable cannot be checked: one note, and it does not block the launch.
    A tab once seen elsewhere keeps that path through unreadable polls and
    clears only on a positive match.
    """
    pending = dict(roles)
    last: dict[str, str] = {}       # each tab's last READABLE path: one bad read never clears it
    resent: set[str] = set()
    deadline = time.monotonic() + timeout
    while True:
        for role, sid in list(pending.items()):
            path = _session_path(sid)
            if path and _same_dir(path, abs_dir):
                del pending[role]    # only a positive match clears a tab
            elif path:
                last[role] = path
        if not pending:
            return True
        if time.monotonic() >= deadline:
            for role in [r for r in pending if r not in last]:
                print(f"  note: could not read the {role} tab's directory from iTerm2;"
                      " not verified (its launch line still starts with `cd`).")
                del pending[role]
            retry = [r for r in pending if r not in resent]
            if retry:
                for role in retry:
                    write_text_to_session(pending[role], f"cd {shlex.quote(abs_dir)}")
                    resent.add(role)
                deadline = time.monotonic() + timeout
            elif pending:
                for role, sid in pending.items():
                    print(f"Error: the {role} tab is in {last[role]}, not {abs_dir}"
                          " (its `cd` was re-sent once). Nothing was launched.")
                    tail = get_session_contents(sid, last_n_lines=6)
                    for line in tail.splitlines():
                        print(f"    | {line}")
                print("  Fix whatever reads the terminal during shell startup"
                      " (e.g. oh-my-zsh: zstyle ':omz:update' mode reminder),"
                      " close these tabs and run session start again.")
                return False
            if not pending:
                return True
        time.sleep(poll)


def write_text_to_session(session_id: str, text: str) -> bool:
    """Send a command to a specific iTerm2 session.

    We send text with `newline NO` and then explicitly send ASCII 13
    (carriage return). This is more reliable for TUIs like Codex, which
    may not always treat iTerm2's implicit newline as a submit keypress.
    The CR waits SUBMIT_DELAY_S: sooner, Codex takes it as a newline.
    """
    # Escape backslashes and double quotes for AppleScript string
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    script = f'''
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if unique ID of s is "{session_id}" then
                        tell s to write text "{escaped}" newline NO
                        delay {SUBMIT_DELAY_S}
                        tell s to write text (ASCII character 13) newline NO
                        return "ok"
                    end if
                end repeat
            end repeat
        end repeat
        return "not_found"
    end tell
    '''
    try:
        result = _osascript(script)
        return result == "ok"
    except Exception:
        return False


def submit(session_id: str) -> bool:
    """Send one lone CR to an iTerm2 session (the watcher's recovery for a
    message Codex left in its composer; see watcher.codex_stuck_composer)."""
    script = f'''
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if unique ID of s is "{session_id}" then
                        tell s to write text (ASCII character 13) newline NO
                        return "ok"
                    end if
                end repeat
            end repeat
        end repeat
        return "not_found"
    end tell
    '''
    try:
        result = _osascript(script)
        return result == "ok"
    except Exception:
        return False


def get_session_contents(session_id: str, last_n_lines: int = 5) -> str:
    """Get the visible text from an iTerm2 session (last N lines)."""
    script = f'''
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if unique ID of s is "{session_id}" then
                        return contents of s
                    end if
                end repeat
            end repeat
        end repeat
        return ""
    end tell
    '''
    try:
        content = _osascript(script)
        if not content:
            return ""
        lines = content.splitlines()
        return "\n".join(lines[-last_n_lines:])
    except Exception:
        return ""


def _any_session_alive(session_data: dict) -> bool:
    """Return True if at least one tab's session ID is still a live iTerm2 tab.

    Used to distinguish a real live session from a stale .handoff-session.json
    (e.g. one restored by `git checkout` or left behind after iTerm2 quit).
    If iTerm2 itself isn't running, the session is definitely not alive.
    """
    if not iterm_is_running():
        return False
    tabs = (session_data or {}).get("tabs", {})
    for info in tabs.values():
        sid = info.get("session_id") if isinstance(info, dict) else None
        if sid and session_id_is_valid(sid):
            return True
    return False


def session_id_is_valid(session_id: str) -> bool:
    """Check if a session ID still corresponds to a live iTerm2 tab."""
    script = f'''
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if unique ID of s is "{session_id}" then
                        return "found"
                    end if
                end repeat
            end repeat
        end repeat
        return "not_found"
    end tell
    '''
    try:
        return _osascript(script) == "found"
    except Exception:
        return False


def list_iterm_sessions() -> list[dict]:
    """Return a list of currently-open iTerm2 sessions.

    Each entry: ``{"unique_id": ..., "tab_title": ..., "window_id": ...}``.
    The ``unique_id`` values are exactly what ``session_id_is_valid`` and
    ``session adopt`` accept — the same scripting term ``unique ID``.
    """
    script = '''
    tell application "iTerm2"
      set out to ""
      repeat with w in windows
        repeat with t in tabs of w
          repeat with s in sessions of t
            set out to out & (unique ID of s) & "|" & (name of t) & "|" & (id of w) & linefeed
          end repeat
        end repeat
      end repeat
      return out
    end tell
    '''
    try:
        raw = _osascript(script)
    except Exception:
        return []

    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            continue
        out.append({
            "unique_id": parts[0],
            "tab_title": parts[1],
            "window_id": parts[2],
        })
    return out


def get_session_id(role: str, project_dir: str) -> str | None:
    """Read a session ID for a role from .handoff-session.json."""
    data = _read_session_file(project_dir)
    if not data:
        return None
    tabs = data.get("tabs", {})
    tab = tabs.get(role, {})
    return tab.get("session_id")


def kill_session(project_dir: str) -> bool:
    """Close all iTerm2 tabs from this session and delete the session file."""
    data = _read_session_file(project_dir)
    if not data:
        print("No session file found.")
        return False

    tabs = data.get("tabs", {})
    for role, info in tabs.items():
        sid = info.get("session_id")
        if sid:
            try:
                _osascript(f'''
                tell application "iTerm2"
                    repeat with w in windows
                        repeat with t in tabs of w
                            repeat with s in sessions of t
                                if unique ID of s is "{sid}" then
                                    tell s to close
                                end if
                            end repeat
                        end repeat
                    end repeat
                end tell
                ''')
            except Exception:
                pass  # Tab may already be closed

    # Remove session file
    path = _session_file_path(project_dir)
    try:
        path.unlink()
    except OSError:
        pass

    print("iTerm2 session killed.")
    return True


# Common tab-driver surface name (see tagteam.tabs).
list_sessions = list_iterm_sessions
