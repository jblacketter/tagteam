"""
Watcher daemon for automated handoff orchestration.

Polls handoff-state.json and triggers agents via desktop notifications
or tmux send-keys when it's their turn.
"""

import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from tagteam.tabs import TAB_BACKENDS
from tagteam.contract import handoff_command, terminal_turn_message, STANDARD_TURN_COMMAND
from tagteam.config import read_config, get_agent_names
from tagteam.state import read_state, update_state, get_state_path, normalize_phase_key


def notify_macos(title: str, message: str) -> None:
    """Desktop notification. Name kept for backward compatibility (tests
    and callers patch `tagteam.watcher.notify_macos`); since Phase 32 it
    dispatches to `tagteam.notify.notify`, which is cross-platform (macOS
    osascript, Windows toast/msg, Linux notify-send) and best-effort."""
    from tagteam.notify import notify
    notify(title, message)


def pane_exists(pane_target: str) -> bool:
    """Check if a tmux pane exists."""
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-t", pane_target, "-p", "#{pane_id}"],
            capture_output=True, text=True, timeout=5,
        )
        return result.returncode == 0 and result.stdout.strip() != ""
    except Exception:
        return False


def capture_pane(pane_target: str, last_n_lines: int = 5) -> str:
    """Capture the last N lines of a tmux pane's visible content."""
    try:
        result = subprocess.run(
            ["tmux", "capture-pane", "-t", pane_target, "-p",
             "-S", str(-last_n_lines)],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            return result.stdout
        return ""
    except Exception:
        return ""


BUSY_PATTERNS = [
    "esc to interrupt",
    "thinking",
    "Running",
    "Do you want to proceed",
    "Do you want to make this edit",
    # Phase 41: current Claude Code / Codex busy UI
    "to run in background",   # Claude Code: "(ctrl+b to run in background)" under a running shell command
    "tokens)",                # Claude Code spinner: "✶ Burrowing… (10m 30s · ↓ 12.8k tokens)"
    "· ↓",                    # same spinner, token counter
    "working (",              # Codex: "• Working (12s • Esc to interrupt)"
]

# Phase 41: lines captured for idle/busy detection. BUSY markers are checked
# over the whole capture (the spinner sits above the input box), IDLE
# markers over the last 4 lines only (the prompt / status bar).
CAPTURE_LINES = 8

IDLE_PATTERNS = [
    # Claude Code
    "? for shortcuts",
    "context left",
    "for help",
    "> ",
    "\u276f",           # ❯ — Claude Code's actual prompt character
    "accept edits",     # status bar: "⏵⏵ accept edits on (shift+tab to cycle)"
    "shift+tab",        # alternate match for the same status bar
    # Codex
    "/skills to list",
    "/model to change",
    "type a message",
    "enter a command",
    # Shell prompt (agent not yet started)
    "$ ",
    "% ",
    "\ue0b0",          # Powerline prompt separator
    "@",               # user@hostname in shell prompts
]


def _check_idle_patterns(content: str) -> bool:
    """Check terminal content for idle/busy patterns.

    Returns True if the agent appears *positively* idle (no BUSY marker
    anywhere in the capture and an IDLE marker in the last 4 lines),
    False if busy, inconclusive, or content is empty.
    """
    if not content.strip():
        return False

    lines = content.strip().splitlines()
    whole = "\n".join(lines[-CAPTURE_LINES:]).lower()
    tail = "\n".join(lines[-4:]).lower()

    for pattern in BUSY_PATTERNS:
        if pattern.lower() in whole:
            return False

    for pattern in IDLE_PATTERNS:
        if pattern.lower() in tail:
            return True

    return False


def is_agent_idle(pane_target: str) -> bool:
    """Check if an agent TUI in a tmux pane is idle (at input prompt)."""
    content = capture_pane(pane_target, last_n_lines=CAPTURE_LINES)
    return _check_idle_patterns(content)


def is_agent_idle_tab(driver, session_id: str, debug: bool = False) -> bool:
    """Check if an agent TUI in a tab-backend session (iTerm2 / Terminal.app)
    is idle. *driver* is the backend module (see tagteam.tabs.driver_for)."""
    content = driver.get_session_contents(session_id, last_n_lines=CAPTURE_LINES)
    idle = _check_idle_patterns(content)
    if debug and not idle:
        tail = content.strip().splitlines()[-2:] if content.strip() else []
        _log(f"   (not idle yet, last lines: {tail!r})")
    return idle


def is_agent_idle_iterm(session_id: str, debug: bool = False) -> bool:
    """Check if an agent TUI in an iTerm2 session is idle."""
    from tagteam import iterm
    return is_agent_idle_tab(iterm, session_id, debug=debug)


def wait_for_idle(
    pane_target: str,
    timeout: float = 300.0,
    poll_interval: float = 5.0,
) -> bool:
    """Wait until the agent in the given pane is idle, up to timeout seconds."""
    start = time.time()
    while time.time() - start < timeout:
        if is_agent_idle(pane_target):
            return True
        time.sleep(poll_interval)
    return False


def send_tmux_keys(
    pane_target: str,
    command: str,
    max_retries: int = 3,
    retry_delay: float = 2.0,
    pre_send_delay: float = 1.0,
) -> bool:
    """Send keys to a tmux pane with retry logic.

    Steps:
    1. Verify pane exists
    2. Wait for agent to be idle (at input prompt)
    3. Clear any partial input (Escape x3 + C-c)
    4. Send command as literal text + C-m
    5. Retry on failure
    """
    if not pane_exists(pane_target):
        _log(f"   ERROR: Pane '{pane_target}' does not exist", kind="error")
        return False

    for attempt in range(1, max_retries + 1):
        try:
            # Wait for agent to be idle before sending
            _log(f"   Checking if agent in {pane_target} is idle...")
            if not wait_for_idle(pane_target, timeout=15.0, poll_interval=3.0):
                _log(f"   Idle detection inconclusive for {pane_target}, proceeding after 15s")

            if pre_send_delay > 0:
                time.sleep(pre_send_delay)

            # Clear any partial input — different TUIs need different keys:
            # Escape x3 clears Claude Code, C-c clears Codex
            for _ in range(3):
                subprocess.run(
                    ["tmux", "send-keys", "-t", pane_target, "Escape"],
                    capture_output=True, timeout=5,
                )
                time.sleep(0.15)
            time.sleep(0.3)
            subprocess.run(
                ["tmux", "send-keys", "-t", pane_target, "C-c"],
                capture_output=True, timeout=5,
            )
            time.sleep(0.5)

            # Send command as literal text (-l flag prevents key name interpretation)
            subprocess.run(
                ["tmux", "send-keys", "-t", pane_target, "-l", command],
                capture_output=True, text=True, timeout=5, check=True,
            )
            time.sleep(1.0)

            # Send C-m (carriage return) to submit — more reliable
            # than "Enter" with TUI agents like Claude Code and Codex
            result = subprocess.run(
                ["tmux", "send-keys", "-t", pane_target, "C-m"],
                capture_output=True, text=True, timeout=5,
            )

            if result.returncode == 0:
                return True

            _log(f"   Attempt {attempt}/{max_retries} failed"
                 f" (rc={result.returncode})")

        except subprocess.CalledProcessError as e:
            _log(f"   Attempt {attempt}/{max_retries} error:"
                 f" {e.stderr.strip() if e.stderr else e}")
        except Exception as e:
            _log(f"   Attempt {attempt}/{max_retries} error: {e}")

        if attempt < max_retries:
            _log(f"   Retrying in {retry_delay}s...")
            time.sleep(retry_delay)

    return False


def wait_for_idle_tab(
    driver,
    session_id: str,
    timeout: float = 300.0,
    poll_interval: float = 5.0,
) -> bool:
    """Wait until the agent in the given tab-backend session is idle."""
    start = time.time()
    while time.time() - start < timeout:
        if is_agent_idle_tab(driver, session_id, debug=True):
            return True
        time.sleep(poll_interval)
    return False


def wait_for_idle_iterm(
    session_id: str,
    timeout: float = 300.0,
    poll_interval: float = 5.0,
) -> bool:
    """Wait until the agent in the given iTerm2 session is idle."""
    from tagteam import iterm
    return wait_for_idle_tab(iterm, session_id, timeout=timeout, poll_interval=poll_interval)


# Phase 74c: after a tab send, the watcher reads the tab once more, and sends
# one extra CR only when Codex's composer still holds exactly the message.
# The read is longer than CAPTURE_LINES: the footer, the blank lines above it
# and a message wrapped over 2–3 lines already fill 8, and the activity area
# (`• Working (…)`, dialogs) sits above the composer.
RECOVERY_CAPTURE_LINES = 16
RECOVERY_WAIT_S = 1.5

# Codex's status footer: `  <model> <effort> · <cwd>[ · <thread title>]`,
# optionally followed by one hint line (`⚠ 1 warning · f2 to view`, `← for
# agents · ? for shortcuts`, or both on one line).
_CODEX_FOOTER = re.compile(r"^  [^\s·]+ [^\s·]+ · [~/]")
_CODEX_FOOTER_HINT = re.compile(
    r"^\s+(?:← for agents · \? for shortcuts)?\s*(?:⚠ .+ · f2 to view)?$")
# The composer's first line. Codex draws `› ` + text; iTerm2's contents show
# a second space after `›` when the composer holds typed text (live capture,
# codex-cli 0.157.0), so one or two spaces are accepted before the text.
_CODEX_COMPOSER_FIRST = re.compile(r"^› {1,2}(?=\S)")


def _matches_displayed_lines(pieces: list[str], command: str, pos: int = 0) -> bool:
    """True if *pieces* (displayed lines, each without its prefix) spell
    *command* from *pos* to its end. Inside a piece every character must
    match; between two pieces (a wrap point) the command may have nothing or
    exactly one space — the space Codex drops when it wraps at one."""
    piece = pieces[0]
    if not command.startswith(piece, pos):
        return False
    pos += len(piece)
    if len(pieces) == 1:
        return pos == len(command)
    rest = pieces[1:]
    if _matches_displayed_lines(rest, command, pos):
        return True
    return command.startswith(" ", pos) and _matches_displayed_lines(rest, command, pos + 1)


def codex_stuck_composer(tail: str, command: str) -> bool:
    """True only if *tail* positively shows Codex's composer holding exactly
    *command*, unsubmitted, with nothing running. Everything it does not
    recognize is False (fail closed: no recovery CR).

    Busy veto first, over the whole capture. Then, from the bottom: Codex's
    footer, only blank lines, a `› ` block with two-space continuation lines
    whose text is *command* (`_matches_displayed_lines`), and at least two
    captured lines above the block (else the activity area was not read).
    A submitted prompt is never directly above the footer (output, a working
    line or a fresh composer follows it), so history does not match.
    """
    if not isinstance(tail, str) or not tail.strip() or not command:
        return False
    if command != command.strip() or "\n" in command:
        return False
    if any(p.lower() in tail.lower() for p in BUSY_PATTERNS):
        return False

    lines = [line.rstrip() for line in tail.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    i = len(lines) - 1
    if i >= 0 and not _CODEX_FOOTER.match(lines[i]) and _CODEX_FOOTER_HINT.match(lines[i]):
        i -= 1
    if i < 0 or not _CODEX_FOOTER.match(lines[i]):
        return False
    i -= 1
    while i >= 0 and not lines[i]:
        i -= 1

    continuations: list[str] = []
    while i >= 0 and not lines[i].startswith("›"):
        line = lines[i]
        if not line.startswith("  ") or len(line) == 2:
            return False
        continuations.append(line[2:])
        i -= 1
    if i < 2:
        return False
    first = _CODEX_COMPOSER_FIRST.match(lines[i])
    if not first:
        return False
    pieces = [lines[i][first.end():]] + continuations[::-1]
    return _matches_displayed_lines(pieces, command)


def _recover_stuck_codex(driver, session_id: str, command: str) -> None:
    """One recovery CR if Codex left *command* in its composer. Best effort:
    any failure leaves the tab as it is (the pre-74c behaviour)."""
    try:
        time.sleep(RECOVERY_WAIT_S)
        tail = driver.get_session_contents(session_id, last_n_lines=RECOVERY_CAPTURE_LINES)
        if not codex_stuck_composer(tail, command):
            return
        if driver.submit(session_id):
            _log("   Message left in Codex's composer; sent one more Enter", kind="sent")
        else:
            _log("   Message left in Codex's composer; the extra Enter failed",
                 kind="send-failed")
    except Exception:
        return


def send_tab_command(
    driver,
    session_id: str,
    command: str,
    max_retries: int = 3,
    retry_delay: float = 2.0,
) -> bool:
    """Send a command to a tab-backend session (iTerm2 / Terminal.app) with
    retry logic. *driver* is the backend module (tagteam.tabs.driver_for).

    Simpler than tmux: no pre-send input clearing is needed. Submission
    is handled inside the driver's write_text_to_session(); after a
    successful write, `_recover_stuck_codex` sends at most one more CR.
    """
    if not driver.session_id_is_valid(session_id):
        _log(f"   ERROR: Session '{session_id}' does not exist", kind="error")
        return False

    for attempt in range(1, max_retries + 1):
        _log(f"   Checking if agent is idle...")
        if not wait_for_idle_tab(driver, session_id, timeout=10.0, poll_interval=2.0):
            _log("   Idle detection inconclusive, proceeding after 10s")

        if driver.write_text_to_session(session_id, command):
            _recover_stuck_codex(driver, session_id, command)
            return True

        _log(f"   Attempt {attempt}/{max_retries} failed")
        if attempt < max_retries:
            _log(f"   Retrying in {retry_delay}s...")
            time.sleep(retry_delay)

    return False


def send_iterm_command(
    session_id: str,
    command: str,
    max_retries: int = 3,
    retry_delay: float = 2.0,
) -> bool:
    """Send a command to an iTerm2 session with retry logic (see send_tab_command)."""
    from tagteam import iterm
    return send_tab_command(iterm, session_id, command,
                            max_retries=max_retries, retry_delay=retry_delay)


def send_terminal_command(
    session_id: str,
    command: str,
    max_retries: int = 3,
    retry_delay: float = 2.0,
) -> bool:
    """Send a command to a Terminal.app tab (tty) with retry logic (see send_tab_command)."""
    from tagteam import terminal
    return send_tab_command(terminal, session_id, command,
                            max_retries=max_retries, retry_delay=retry_delay)


def _advance_plan_to_impl(state: dict, project_dir: str = ".") -> dict | None:
    """Plan approved → make `start <phase> impl` the lead's owed turn.

    One transition, two callers: full-roadmap mode (`_try_roadmap_advance`)
    and, since Phase 68a, a headless watcher in single-phase mode
    (`_StateProcessor._handle_done`). Returns the new state, or None when a
    staleness guard says the lead is already past this point.
    """
    # STALENESS GUARD: If the state has already moved to type=impl,
    # the lead already started the impl cycle — skip this transition.
    fresh = read_state(project_dir)
    if fresh and fresh.get("type") == "impl":
        _log("   SKIP: plan→impl advance already happened (type is impl)")
        return None
    if fresh and fresh.get("status") == "ready" and fresh.get("turn") == "reviewer":
        _log("   SKIP: lead already submitted for review")
        return None

    phase = state.get("phase", "?")
    seq = state.get("seq", 0)
    updates = {
        "turn": "lead",
        "status": "ready",
        "result": None,
        "command": f"{handoff_command(project_dir)} start {phase} impl",
    }
    new_state = update_state(updates, project_dir, expected_seq=seq)
    if new_state is None:
        _log("   SKIP: state changed since approval detected (seq mismatch)")
        return None
    _log(f"   AUTO-ADVANCE: plan approved → lead implements"
         f" (phase: {phase})", kind="advance")
    return new_state


def _try_roadmap_advance(state: dict, project_dir: str = ".") -> dict | None:
    """Attempt to auto-advance to the next phase in full-roadmap mode.

    Called when status is "done" and result is "approved".
    Returns the new state if advanced, or None if no advance needed.

    Includes a staleness guard: re-reads state before writing to ensure
    the lead hasn't already advanced past this transition.
    """
    run_mode = state.get("run_mode", "single-phase")
    if run_mode != "full-roadmap":
        return None

    roadmap = state.get("roadmap")
    if not roadmap:
        return None

    result = state.get("result")
    current_type = state.get("type")

    if result != "approved":
        return None

    queue = roadmap.get("queue", [])
    idx = roadmap.get("current_index", 0)
    completed = roadmap.get("completed", [])

    if current_type == "plan":
        return _advance_plan_to_impl(state, project_dir)

    if current_type == "impl":
        # Impl approved → advance to next phase or complete.
        current_phase = state.get("phase")

        # STALENESS GUARD: If state already shows a different phase,
        # the lead already started the next phase — skip.
        fresh = read_state(project_dir)
        if fresh:
            fresh_phase = fresh.get("phase")
            if fresh_phase and current_phase:
                # Normalize both sides to avoid false positives when formats differ
                if normalize_phase_key(fresh_phase) != normalize_phase_key(current_phase):
                    _log(f"   SKIP: impl advance already happened"
                         f" (phase moved to {fresh_phase})")
                    return None
            if (fresh.get("status") == "ready"
                    and fresh.get("turn") == "reviewer"
                    and fresh.get("type") == "plan"):
                _log("   SKIP: lead already submitted next phase for review")
                return None

        # Normalize existing completed list to clean up any corruption from previous runs
        # (state["phase"] might be full phase-N-slug format from cycle commands)
        completed_normalized = [normalize_phase_key(p) for p in completed]

        if current_phase:
            phase_slug = normalize_phase_key(current_phase)
            if phase_slug not in completed_normalized:
                completed = completed_normalized + [phase_slug]
            else:
                # Already completed, but update to normalized list anyway to fix corruption
                completed = completed_normalized

        seq = state.get("seq", 0)
        return _select_next_phase(queue, idx, completed, seq, project_dir)

    return None


def _select_next_phase(queue: list, idx: int, completed: list, seq: int,
                       project_dir: str) -> dict | None:
    """Phase 40: the dynamic five-step advance over the WHOLE selected queue.

    1. re-parse docs/roadmap.md — identity/edge problems pause the run;
    2. `remaining` = every queue entry that is not terminal in the roadmap
       and not in `completed` (`current_index` only describes the current
       selection, it never defines the remaining set — an entry that was
       blocked and jumped over earlier is reconsidered every time);
    3. select the first remaining entry (queue order = topological priority)
       whose dependencies are all satisfied (`roadmap.dep_satisfied`) and
       set `current_index` to ITS index (it may move backwards);
    4. nothing remaining → roadmap-complete;
    5. remaining but all blocked → pause (`pause_reason`), never start.
    A missing roadmap file is not an error: the queue is then treated as
    edge-free with nothing externally completed (pre-Phase-40 behaviour)."""
    from tagteam import roadmap as _rm

    roadmap_path = Path(project_dir) / "docs" / "roadmap.md"
    phases: list = []
    problems: list[str] = []
    if roadmap_path.exists():
        try:
            phases, problems = _rm.graph_problems(roadmap_path)
        except ValueError as e:  # e.g. no headings at all
            problems = [str(e)]
    by_slug = {p.slug: p for p in phases}
    completed_norm = [normalize_phase_key(c) for c in completed]

    def _pause(reason: str) -> dict | None:
        roadmap_update = {
            "queue": queue,
            "current_index": idx,
            "completed": completed,
            "pause_reason": reason,
        }
        # The watcher's pause convention (see `_handle_escalated`): status
        # `escalated` + `roadmap.pause_reason`. Nothing is dispatched; the
        # arbiter unblocks (merge / roadmap edit) and runs
        # `tagteam roadmap resume`. `turn: lead` because the lead is who
        # continues afterwards; `command` documents the way out.
        updates = {
            "turn": "lead",
            "status": "escalated",
            "result": None,
            "roadmap": roadmap_update,
            "command": "tagteam roadmap resume",
        }
        new_state = update_state(updates, project_dir, expected_seq=seq)
        if new_state is None:
            _log("   SKIP: state changed since approval detected (seq mismatch)")
            return None
        _log(f"   ROADMAP PAUSED: {reason}", kind="paused")
        _log("   Unblock (merge the dependency / fix docs/roadmap.md), then:"
             " tagteam roadmap resume")
        return new_state

    if problems:
        return _pause("roadmap invalid: " + "; ".join(problems))

    roadmap_present = roadmap_path.exists()
    remaining: list[tuple[int, str]] = []
    stale: list[str] = []
    for i, slug in enumerate(queue):
        key = normalize_phase_key(slug)
        if key in completed_norm:
            continue
        ph = by_slug.get(key)
        if ph is None:
            if roadmap_present:
                # A queued identity that the roadmap no longer has (removed
                # or renamed mid-run) is never started: it has no status
                # and no dependencies to check. Pause and let the arbiter
                # fix the roadmap or the queue.
                stale.append(slug)
            else:
                remaining.append((i, slug))
            continue
        if _rm.is_terminal_status(ph.status):
            _log(f"   skip {slug}: terminal in docs/roadmap.md")
            continue
        remaining.append((i, slug))
    if stale:
        return _pause("stale queue: " + ", ".join(stale)
                      + " not in docs/roadmap.md (removed or renamed?)")

    if not remaining:
        roadmap_update = {
            "queue": queue,
            "current_index": idx,
            "completed": completed,
            "pause_reason": None,
        }
        updates = {
            "status": "done",
            "result": "roadmap-complete",
            "roadmap": roadmap_update,
        }
        # Phase 70: the run is over — its standing-orders override ends with it.
        new_state = update_state(updates, project_dir, expected_seq=seq,
                                 clear_keys=["orders"])
        if new_state is None:
            _log("   SKIP: state changed since approval detected (seq mismatch)")
            return None
        _log("   ROADMAP COMPLETE: all phases finished!", kind="done")
        return new_state

    blocked: list[str] = []
    for i, slug in remaining:
        ph = by_slug.get(normalize_phase_key(slug))
        unmet = (_rm.unmet_dependencies(ph, by_slug, completed_norm)
                 if ph is not None else [])
        if unmet:
            blocked.append(f"{slug} depends on {', '.join(unmet)}")
            continue
        roadmap_update = {
            "queue": queue,
            "current_index": i,
            "completed": completed,
            "pause_reason": None,
        }
        updates = {
            "phase": slug,
            "type": "plan",
            "round": 1,
            "turn": "lead",
            "status": "ready",
            "result": None,
            "roadmap": roadmap_update,
            "command": f"{handoff_command(project_dir)} start {slug}",
        }
        new_state = update_state(updates, project_dir, expected_seq=seq)
        if new_state is None:
            _log("   SKIP: state changed since approval detected (seq mismatch)")
            return None
        _log(f"   AUTO-ADVANCE: impl approved → lead starts next phase"
             f" ({slug})", kind="advance")
        return new_state

    return _pause("blocked: " + "; ".join(blocked))


def roadmap_resume(project_dir: str = ".") -> int:
    """`tagteam roadmap resume` (Phase 40): re-run the dynamic advance now —
    after the arbiter merged a dependency's branch or fixed the roadmap.
    Applies only to a full-roadmap run that is paused (`pause_reason` set)
    or sitting on an approved impl (`status: done`, `result: approved`);
    otherwise a no-op that says why. Goes through the same
    `update_state(expected_seq=…)` as the watcher."""
    state = read_state(project_dir)
    if not state:
        print("No handoff-state.json — nothing to resume.")
        return 1
    if state.get("run_mode") != "full-roadmap":
        print("Not in full-roadmap mode — nothing to resume.")
        return 1
    roadmap = state.get("roadmap") or {}
    queue = roadmap.get("queue") or []
    completed = list(roadmap.get("completed") or [])
    idx = roadmap.get("current_index", 0)
    paused = bool(roadmap.get("pause_reason"))
    approved_impl = (state.get("status") == "done"
                     and state.get("result") == "approved"
                     and state.get("type") == "impl")
    if not paused and not approved_impl:
        print("Roadmap run is not paused and no impl approval is pending "
              f"(status={state.get('status')}, result={state.get('result')}).")
        return 1
    if approved_impl and state.get("phase"):
        key = normalize_phase_key(state["phase"])
        completed_norm = [normalize_phase_key(c) for c in completed]
        if key not in completed_norm:
            completed = completed_norm + [key]
    new_state = _select_next_phase(queue, idx, completed, state.get("seq", 0),
                                   project_dir)
    if new_state is None:
        print("resume: state changed underneath — re-run.")
        return 1
    rm = new_state.get("roadmap") or {}
    if new_state.get("result") == "roadmap-complete":
        print("Roadmap complete — all phases finished!")
    elif rm.get("pause_reason"):
        print(f"Still paused: {rm['pause_reason']}")
        return 2
    else:
        print(f"Resumed: next phase {new_state.get('phase')} "
              f"(index {rm.get('current_index')}) — lead runs "
              f"`{new_state.get('command')}`.")
    return 0


# Phase 67: the running watcher's `watchlog.Sink`, installed by
# `_watch_locked()` for its lifetime. None everywhere else (tests, library
# callers), where `_log` only prints, exactly as before.
_SINK = None


def _log(msg: str, kind: str = "info", **ctx) -> None:
    """Print with timestamp and flush (required for tmux pane output). With a
    sink installed the same line is recorded in the watcher's event log,
    tagged with `kind` (`watchlog.KINDS`) and any phase/round/turn/seq given."""
    try:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    except OSError:
        pass        # Phase 98: the terminal is gone (closed tab); the cleanup must still finish
    sink = _SINK
    if sink is not None:
        sink.event(msg, kind, **ctx)


def _beat(state: dict | None) -> None:
    sink = _SINK
    if sink is not None:
        sink.beat(state)


def _beat_after_tick(project_dir: str) -> None:
    """Phase 68a: a tick can block for a whole headless turn, a gate or a
    panel; without a beat on return, `watch status` reads STALE until the next
    iteration. Re-read the state (the tick may have moved it) only when a
    beat is actually due — a short tick costs nothing."""
    sink = _SINK
    if sink is not None and sink.due():
        sink.beat(read_state(project_dir))


def _state_ctx(state: dict | None) -> dict:
    st = state or {}
    return {"phase": st.get("phase"), "type": st.get("type"), "round": st.get("round"),
            "turn": st.get("turn"), "seq": st.get("seq")}


def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        if value.endswith("Z"):
            try:
                parsed = datetime.fromisoformat(value[:-1] + "+00:00")
            except ValueError:
                return None
        else:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


class _StateProcessor:
    """Encapsulates per-tick processing logic for the watcher.

    A single instance is reused across all loop iterations so it carries
    the small bit of mutable state the loop needs (last seq, idle/send
    timing). Both the polling loop and the future event-driven loop call
    the same `tick()` method, ensuring identical behavior regardless of
    what triggered the tick.
    """

    # Phase 41: the watchdog re-send is configurable (`watcher.resend_minutes`,
    # default 15, 0 = never), fires only when the agent's pane is positively
    # idle AND unchanged since the previous probe, at most WATCHDOG_MAX_RESENDS
    # times per submission (seq), then notifies the human exactly once.
    WATCHDOG_MAX_RESENDS = 2
    WATCHDOG_PROBE_S = 30.0       # min seconds between pane captures once the interval has elapsed

    def __init__(
        self,
        *,
        mode: str,
        lead_name: str,
        reviewer_name: str,
        lead_pane: str,
        reviewer_pane: str,
        lead_session_id: str | None,
        reviewer_session_id: str | None,
        confirm: bool,
        timeout_minutes: int,
        project_dir: str,
        max_retries: int,
        retry_delay: float,
        pre_send_delay: float,
        engine=None,
        briefer=None,
        gatekeeper=None,
        panel=None,
        resend_minutes: int | None = None,
    ):
        self.mode = mode
        # Tab backends (iterm2 / terminal): the driver module used for every
        # send / capture / validity check; None for the other modes.
        self.tabs = None
        if mode in TAB_BACKENDS:
            from tagteam.tabs import driver_for
            self.tabs = driver_for(mode)
        from tagteam.config import WATCHER_DEFAULT_RESEND_MINUTES
        rm = WATCHER_DEFAULT_RESEND_MINUTES if resend_minutes is None else int(resend_minutes)
        self.resend_minutes = max(0, rm)
        self.resend_s = float(self.resend_minutes * 60)
        # Phase 41: watchdog record — one per submission (seq); see _watchdog_due
        self._watchdog: dict = {"seq": None, "resends": 0, "last_tail": None,
                                "notified": False, "last_probe": 0.0, "last_busy_log": 0.0}
        # Phase 31: HeadlessEngine when mode == "headless" (else None).
        self.engine = engine
        # Phase 33: BriefSpec (enabled) or None — escalation briefer.
        self.briefer = briefer
        # Phase 38: GateSpec (enabled) or None — gatekeeper pre-checks.
        self.gatekeeper = gatekeeper
        # Phase 39: PanelSpec (enabled) or None — reviewer panel.
        self.panel = panel
        self.lead_name = lead_name
        self.reviewer_name = reviewer_name
        self.lead_pane = lead_pane
        self.reviewer_pane = reviewer_pane
        self.lead_session_id = lead_session_id
        self.reviewer_session_id = reviewer_session_id
        self.confirm = confirm
        self.timeout_minutes = timeout_minutes
        self.project_dir = project_dir
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.pre_send_delay = pre_send_delay

        self.last_processed_seq: int | None = None
        self.last_processed_at: str | None = None
        self.idle_since: float = time.time()
        self.last_ready_send_time: float | None = None
        # Phase 32: pause marker honored in every mode. `_paused_seq` is the
        # seq we declined to dispatch while paused; when the marker clears
        # and that seq is still ready, tick() re-dispatches it exactly once.
        self._paused_seq: int | None = None
        self._last_pause_log: float = 0.0
        # Phase 38: gate-owed latch — the seq whose reviewer hand-off we
        # withheld because the gate could not decide yet (turn slot busy,
        # another runner's attempt live). Identical later ticks re-enter
        # the gate in EVERY mode; the reviewer is never dispatched past an
        # undecided gate.
        self._gate_owed_seq: int | None = None
        # Phase 39: panel-owed latch — same shape as the gate's, checked
        # after it (gate → panel).
        self._panel_owed_seq: int | None = None
        # Phase 98: the seq whose hand-over waits for an agent whose runner died
        # or cannot be verified, or a completion notice that waits for a resume.
        self._orphan_owed_seq: int | None = None

    # -- pause (Phase 32) --------------------------------------------------

    def _pause_info(self) -> dict | None:
        from tagteam.headless import read_pause
        try:
            return read_pause(self.project_dir)
        except Exception:
            return None

    def _log_paused(self, info: dict, force: bool = False) -> None:
        now = time.time()
        if force or now - self._last_pause_log > 60:
            self._last_pause_log = now
            from tagteam.headless import describe_pause
            _log(f"!! {describe_pause(info)}", kind="paused")
            _log("   resume with: tagteam resume")

    def try_repair(self) -> None:
        """Opportunistic shadow-DB repair, bounded by repair's own backoff."""
        try:
            from tagteam import repair as _repair
            if _repair.should_attempt_repair(self.project_dir):
                res = _repair.attempt_repair(self.project_dir)
                if res["success"]:
                    _log("[repair] db_invalid cleared after successful "
                         "rebuild + parity check")
                else:
                    if _repair.needs_louder_signal(self.project_dir):
                        _log(f"[repair] WARN: db_invalid set for >24h "
                             f"without recovery (last reason: "
                             f"{res.get('reason')})")
        except Exception as e:
            _log(f"[repair] error during opportunistic repair: {e}")

    def tick(self, state: dict) -> None:
        """Process one state observation. No-op if seq hasn't advanced
        (unless the watchdog re-send window has elapsed)."""
        current_seq = state.get("seq", 0)
        updated_at = state.get("updated_at") or "__missing__"

        # First-poll bootstrap: if the existing state isn't actionable,
        # just record and wait. If it IS actionable (ready), pick it up.
        if self.last_processed_seq is None:
            if state.get("status") != "ready":
                self.last_processed_seq = current_seq
                self.last_processed_at = updated_at
                self.idle_since = time.time()
                _log(f"Current state: {state.get('status', '?')}"
                     f" (turn: {state.get('turn', '?')},"
                     f" phase: {state.get('phase', '?')})")
                # Phase 33: a watcher (re)started on an already-escalated
                # cycle briefs it once (claim dedupe makes this idempotent).
                # Every other non-ready first state is unchanged.
                if state.get("status") == "escalated":
                    self._maybe_brief(state)
                return
            _log("Picking up active turn from existing state")

        # Seq dedup with stuck-agent + watchdog re-send logic
        if current_seq == self.last_processed_seq:
            # Phase 38: gate-owed re-entry (every mode) — the reviewer's
            # hand-off for this very seq is still owed to an undecided
            # gate; try again, and on a decision continue into the normal
            # hand-off (PASS) or return (BOUNCE moved the turn).
            if ((self._gate_owed_seq == current_seq or self._panel_owed_seq == current_seq)
                    and state.get("status") == "ready"
                    and state.get("turn") == "reviewer"):
                if self._pause_info() is not None:
                    self._log_paused(self._pause_info() or {})
                    return
                self._dispatch(state)
                return
            # Phase 98: a hand-over held back for a leftover agent, in every mode
            if self._orphan_owed_seq == current_seq and state.get("status") in ("ready", "done"):
                self._dispatch(state)
                return
            # Phase 32: resume re-dispatch — we declined this seq while
            # paused; if the marker is now gone and the state is still
            # ready, dispatch it exactly once.
            if (self._paused_seq == current_seq
                    and state.get("status") == "ready"):
                if self._pause_info() is None:
                    self._paused_seq = None
                    _log("Resumed — dispatching the still-owed turn", kind="resumed", **_state_ctx(state))
                    self._dispatch(state)
                    return
                self._log_paused(self._pause_info() or {})
                return
            elapsed = time.time() - self.idle_since
            if (elapsed > self.timeout_minutes * 60
                    and state.get("status") == "working"):
                _log(f"Warning: no state change for {self.timeout_minutes}m"
                     " - agent may be stuck", kind="stuck", **_state_ctx(state))
                notify_macos("Tagteam",
                             f"No activity for {self.timeout_minutes}m")
                self.idle_since = time.time()

            if self.mode == "headless":
                # A headless turn is a synchronous spawn; re-sending would
                # start a duplicate agent process. If dispatch is paused
                # (failed turn), keep the operator informed instead.
                if state.get("status") == "ready":
                    info = self._pause_info()
                    if info is not None:
                        self._log_paused(info)
                    # Phase 37: the owed turn was declined because another
                    # turn (a lead conversation, the briefer) held the slot;
                    # dispatch it once the slot is free.
                    elif self.engine is not None and isinstance(getattr(self.engine, "slot_busy", None), dict):
                        from tagteam import headless as _h
                        if not _h.slot_status(self.project_dir)["held"]:
                            _log("Turn slot freed — dispatching the still-owed turn", kind="resumed", **_state_ctx(state))
                            self.engine.slot_busy = None
                            self._dispatch(state)
                return

            if state.get("status") == "ready" and self._watchdog_due(state):
                _log(f"Watchdog: state still 'ready' after {self.resend_minutes}m"
                     f" — re-sending command ({self._watchdog['resends']}/{self.WATCHDOG_MAX_RESENDS})", kind="watchdog", **_state_ctx(state))
                self.last_ready_send_time = None  # avoid rapid re-sends
                # fall through to re-process
            else:
                return

        # New state (or watchdog re-send) — record and dispatch
        if self._watchdog["seq"] != current_seq:
            # Phase 41: a new submission — fresh watchdog record (counters,
            # baseline, notification) so nothing from an older seq carries over
            self._watchdog = {"seq": current_seq, "resends": 0, "last_tail": None,
                              "notified": False, "last_probe": 0.0, "last_busy_log": 0.0}
        self.last_processed_seq = current_seq
        self.last_processed_at = updated_at
        self.idle_since = time.time()
        self._dispatch(state)

    # -- watchdog (Phase 41) ----------------------------------------------

    def _send_tab(self, session_id: str, command: str) -> bool:
        """Send via the mode's tab driver. iTerm2 keeps its historical entry
        point (`send_iterm_command`, patched by tests and callers); Terminal.app
        goes through the shared `send_tab_command`."""
        if self.mode == "iterm2":
            return send_iterm_command(
                session_id, command,
                max_retries=self.max_retries,
                retry_delay=self.retry_delay,
            )
        return send_tab_command(
            self.tabs, session_id, command,
            max_retries=self.max_retries,
            retry_delay=self.retry_delay,
        )

    def _capture_tail(self, state: dict) -> str | None:
        """Last CAPTURE_LINES lines of the current-turn agent's pane, or
        None when there is no pane for this mode or the capture failed /
        came back empty (inconclusive — never a reason to re-send)."""
        turn = state.get("turn")
        try:
            if self.mode in TAB_BACKENDS:
                sid = self.lead_session_id if turn == "lead" else self.reviewer_session_id
                if not sid or self.tabs is None:
                    return None
                content = self.tabs.get_session_contents(sid, last_n_lines=CAPTURE_LINES)
            elif self.mode == "tmux":
                pane = self.lead_pane if turn == "lead" else self.reviewer_pane
                content = capture_pane(pane, last_n_lines=CAPTURE_LINES)
            else:
                return None
        except Exception:
            return None
        return content if content and content.strip() else None

    def _watchdog_busy_log(self, msg: str) -> None:
        wd = self._watchdog
        now = time.time()
        if now - wd["last_busy_log"] >= max(self.resend_s, 60.0):
            wd["last_busy_log"] = now
            _log(f"   watchdog: {msg} — not re-sending ({wd['resends']}/{self.WATCHDOG_MAX_RESENDS} used)", kind="watchdog")

    def _watchdog_due(self, state: dict) -> bool:
        """Decide whether the still-'ready' turn for this seq may be re-sent
        now (see the class comment). Side effects: advances the record
        (baseline tail, resend counter, one-time cap notification)."""
        wd = self._watchdog
        if self.resend_s <= 0 or self.last_ready_send_time is None:
            return False
        if wd["seq"] != state.get("seq") or wd["notified"]:
            return False
        if time.time() - self.last_ready_send_time <= self.resend_s:
            return False
        if wd["resends"] >= self.WATCHDOG_MAX_RESENDS:
            agent = self.lead_name if state.get("turn") == "lead" else self.reviewer_name
            mins = int(round((time.time() - self.last_ready_send_time) / 60)) + self.resend_minutes * wd["resends"]
            _log(f"   watchdog: {agent}'s turn still 'ready' after ~{mins}m and {wd['resends']} re-sends"
                 f" — not re-sending again; check {agent}'s tab", kind="watchdog")
            notify_macos("Tagteam", f"{agent}'s turn is still waiting ({mins}m) — check {agent}'s tab")
            wd["notified"] = True
            return False
        if self.mode in TAB_BACKENDS or self.mode == "tmux":
            now = time.time()
            if now - wd["last_probe"] < self.WATCHDOG_PROBE_S:
                return False
            wd["last_probe"] = now
            tail = self._capture_tail(state)
            if tail is None:
                self._watchdog_busy_log("pane capture unavailable")
                return False
            if wd["last_tail"] is None or tail != wd["last_tail"]:
                wd["last_tail"] = tail          # (re)baseline; the agent produced output, or first look
                self._watchdog_busy_log("agent output still changing")
                return False
            if not _check_idle_patterns(tail):
                self._watchdog_busy_log("agent busy")
                return False
        wd["resends"] += 1
        return True

    def _held_for_orphan(self, state: dict) -> bool:
        """Phase 98: True when nothing may be handed over in this tick, because
        an agent whose runner died is (or may be) still working on this turn.
        Terminal watchers never claim the turn slot, so they have to ask. It
        covers `done` too: such an agent can approve a plan and go on, and
        "implement it now" would start the lead beside it."""
        from tagteam import headless as _h
        seq = state.get("seq")
        try:
            slot = _h.slot_status(self.project_dir)
        except Exception as e:
            _log(f"   turn slot unreadable ({type(e).__name__}: {e}); looking again", kind="error", **_state_ctx(state))
            self._orphan_owed_seq = seq
            return True
        if slot["orphan"]:
            if self._orphan_owed_seq != seq:
                _log(f"   hand-over withheld: {slot['reason']}", kind="refused", **_state_ctx(state))
                notify_macos("Tagteam", "A leftover agent holds the turn. See: tagteam cancel-turn")
            self._orphan_owed_seq = seq
            return True
        was_held = self._orphan_owed_seq == seq
        # Stopping that agent paused dispatch, and by then the state may carry
        # another seq and the record may be gone. So a pause holds what `done`
        # types into a terminal whatever came before it (`_handle_ready` checks
        # the pause itself, `_handle_done` does not).
        paused = (self._pause_info() if state.get("status") == "done"
                  and (was_held or self.mode == "tmux" or self.mode in TAB_BACKENDS) else None)
        if not was_held and slot["marker"] is None and paused is None:
            return False
        # It may have recorded its entry just before it ended, after `state` was read.
        now = read_state(self.project_dir)
        if now is not None and now.get("seq") != seq:
            self._orphan_owed_seq = None
            _log("   hand-over dropped: the turn has moved on meanwhile", kind="info", **_state_ctx(state))
            return True
        if paused is not None:
            self._orphan_owed_seq = seq                 # handed over once it is resumed
            self._log_paused(paused, force=not was_held)
            return True
        self._orphan_owed_seq = None
        return False

    def _dispatch(self, state: dict) -> None:
        from tagteam.participants import check_participants, ParticipantMismatch
        from tagteam.config import get_agent_names
        try:
            config = check_participants(self.project_dir)
        except ParticipantMismatch as exc:
            _log(f"   REFUSED: {exc}", kind="refused", **_state_ctx(state))
            return
        if config is not None:
            self.lead_name, self.reviewer_name = get_agent_names(config)

        current_status = state.get("status")
        current_turn = state.get("turn")
        command = state.get("command", "")
        phase = state.get("phase", "?")
        round_num = state.get("round", "?")

        agent_name = (self.lead_name if current_turn == "lead"
                      else self.reviewer_name)
        pane = self.lead_pane if current_turn == "lead" else self.reviewer_pane
        session_id = (self.lead_session_id if current_turn == "lead"
                      else self.reviewer_session_id)

        if current_status in ("ready", "done") and self._held_for_orphan(state):
            return
        if current_status == "ready" and command:
            self._handle_ready(agent_name, pane, session_id,
                               command, phase, round_num, state=state)
        elif current_status == "working":
            _log(f"   {agent_name} is working...")
        elif current_status == "done":
            self._handle_done(state)
        elif current_status == "escalated":
            self._handle_escalated(state)
        elif current_status == "aborted":
            reason = state.get("reason", "unknown")
            _log(f"-- Cycle aborted: {reason}", kind="aborted", **_state_ctx(state))
            notify_macos("Tagteam", f"Cycle aborted: {reason}")

    def _handle_ready(self, agent_name, pane, session_id,
                      command, phase, round_num, state=None):
        command = terminal_turn_message(command)
        _log(f">> {agent_name}'s turn"
             f" (phase: {phase}, round: {round_num})", kind="turn", **_state_ctx(state))
        # Phase 32: the pause marker holds dispatch in EVERY mode. Do not
        # arm the watchdog re-send while paused; remember the seq so resume
        # can re-dispatch it once.
        info = self._pause_info()
        if info is not None:
            self._paused_seq = (state or {}).get("seq")
            self._log_paused(info, force=True)
            return
        self._paused_seq = None
        # Phase 38: the gate sits between the lead's submission and the
        # reviewer's turn, in every mode. It decides (PASS → fall through
        # to the hand-off in this same tick; BOUNCE → the turn is the
        # lead's now, return) or defers (latch this seq, return).
        if (state or {}).get("turn") == "reviewer" and not self._maybe_gate(state or {}):
            return
        # Phase 39: the panel takes the reviewer's turn when it applies (after
        # a gate PASS). merged → the entry is the turn, return; fallback /
        # not applicable → the ordinary hand-off below; deferred → latch.
        if (state or {}).get("turn") == "reviewer" and not self._maybe_panel(state or {}):
            return
        send_success = False

        if self.mode in TAB_BACKENDS:
            if self.confirm:
                try:
                    input(f"[{_ts()}]    Press Enter to send"
                          f" '{command}' to {agent_name}...")
                except EOFError:
                    return
            send_success = self._send_tab(session_id, command)
            if send_success:
                _log(f"   Sent to {agent_name}: {command}", kind="sent", **_state_ctx(state))
            else:
                _log(f"   FAILED: Could not send to"
                     f" {agent_name} after {self.max_retries} attempts", kind="send-failed", **_state_ctx(state))
                notify_macos("Tagteam", f"Failed to send to {agent_name}")

        elif self.mode == "tmux":
            if self.confirm:
                try:
                    input(f"[{_ts()}]    Press Enter to send"
                          f" '{command}' to {pane}...")
                except EOFError:
                    return
            send_success = send_tmux_keys(
                pane, command,
                max_retries=self.max_retries,
                retry_delay=self.retry_delay,
                pre_send_delay=self.pre_send_delay,
            )
            if send_success:
                _log(f"   Sent to {pane}: {command}", kind="sent", **_state_ctx(state))
            else:
                _log(f"   FAILED: Could not send to '{pane}'"
                     f" after {self.max_retries} attempts", kind="send-failed", **_state_ctx(state))
                notify_macos("Tagteam",
                             f"Failed to send to {pane} after retries")

        elif self.mode == "notify":
            send_success = True
            _log(f"   Command: {command}", kind="sent", **_state_ctx(state))
            notify_macos("Tagteam", f"{agent_name}'s turn: {command}")

        elif self.mode == "headless":
            # Phase 31: spawn a fresh agent process for this turn and block
            # until it exits. The engine verifies the expected cycle
            # transition, records usage, and pauses dispatch on failure.
            # No send-time bookkeeping: the watchdog re-send path is
            # short-circuited for headless in tick().
            if self.engine is None:
                _log("   ERROR: headless mode without an engine", kind="error", **_state_ctx(state))
                return
            _log(f"   Command: {command}", kind="sent", **_state_ctx(state))
            self.engine.run_owed_turn(state or {})
            return

        # Track send time for watchdog re-send (success OR failure;
        # failure also gets a retry window via watchdog).
        self.last_ready_send_time = time.time()

    def _handle_done(self, state: dict) -> None:
        result = state.get("result", "completed")

        advanced = _try_roadmap_advance(state, self.project_dir)
        if advanced:
            self.last_processed_at = None
            self.idle_since = time.time()
            return

        # Phase 68a: a tab watcher types "the plan is approved: implement it
        # now" into the lead's terminal (below). Headless has no terminal, so
        # the loop used to stop here until a human clicked Start. Make it the
        # lead's owed turn instead — the transition full-roadmap mode applies
        # at this point. Single-phase ONLY: a full-roadmap run that declined to
        # advance (stale state, missing roadmap metadata) must not be retried
        # through this door.
        if (self.mode == "headless" and state.get("type") == "plan" and result == "approved"
                and state.get("run_mode", "single-phase") == "single-phase"):
            _log(f"** Cycle complete: {result}", kind="done", **_state_ctx(state))
            notify_macos("Tagteam", f"Cycle complete: {result}")
            if _advance_plan_to_impl(state, self.project_dir):
                self.last_processed_at = None
                self.idle_since = time.time()
            return

        done_msg = _completion_message(state, result)
        if result == "roadmap-complete":
            _log("** Roadmap complete: all phases finished!", kind="done", **_state_ctx(state))
            notify_macos("Tagteam", "Roadmap complete!")
        else:
            _log(f"** Cycle complete: {result}", kind="done", **_state_ctx(state))
            notify_macos("Tagteam", f"Cycle complete: {result}")

        if self.mode != "headless":   # headless has no terminal to send to — say nothing it does not do
            _log(f"   Sending completion notice to {self.lead_name}...")
        if self.mode in TAB_BACKENDS:
            self._send_tab(self.lead_session_id, done_msg)
        elif self.mode == "tmux":
            send_tmux_keys(
                self.lead_pane, done_msg,
                max_retries=self.max_retries,
                retry_delay=self.retry_delay,
                pre_send_delay=self.pre_send_delay,
            )

    def _handle_escalated(self, state: dict) -> None:
        roadmap = state.get("roadmap") or {}
        pause_reason = roadmap.get("pause_reason") or state.get("reason")
        if pause_reason:
            _log(f"!! Paused: {pause_reason}", kind="paused", **_state_ctx(state))
            if str(pause_reason).startswith(("blocked:", "roadmap invalid:", "stale queue:")):
                _log("   Resume with: tagteam roadmap resume"
                     " (after unblocking)")
            else:
                _log("   Resume with: python -m tagteam state set"
                     " --status ready --turn <lead|reviewer>")
            notify_macos("Tagteam", f"Paused: {pause_reason}")
        else:
            _log("!! Escalated to human arbiter", kind="escalated", **_state_ctx(state))
            notify_macos("Tagteam", "Escalated to human arbiter!")
            self._maybe_brief(state)

    def _maybe_brief(self, state: dict) -> None:
        """Phase 33: run the escalation briefer once per escalation event.
        No-op when the briefer is not enabled (0.9.0 behavior), for
        roadmap-advance pauses, and when the canonical cycle status is not
        escalated/needs-human. Idempotent via the briefs claim."""
        if self.briefer is None or not getattr(self.briefer, "enabled", False):
            return
        roadmap = state.get("roadmap") or {}
        if roadmap.get("pause_reason") or state.get("reason"):
            return
        try:
            from tagteam import briefer as _briefer
            res = _briefer.run_briefer(self.project_dir, kind="auto", spec=self.briefer,
                                       log=_log, notify=notify_macos)
            if res.status in ("ok", "partial"):
                _log(f"   brief: {res.path}")
            elif res.status == "failed":
                _log(f"   brief failed: {res.reason} — `tagteam brief --generate` to retry", kind="error", **_state_ctx(state))
        except Exception as e:  # the loop must never die because of the briefer
            _log(f"   briefer error: {type(e).__name__}: {e}", kind="error", **_state_ctx(state))

    def _maybe_panel(self, state: dict) -> bool:
        """Phase 39: run the reviewer panel for a reviewer-ready submission.
        True → hand the ordinary reviewer off now (disabled / not applicable
        / fallback / decided fallback); False → do not (merged — the panel's
        entry moved the turn; deferred / error / not-ready → latched and
        retried on identical ticks; stale → dropped)."""
        spec = self.panel
        if spec is None or not getattr(spec, "enabled", False):
            return True
        seq = state.get("seq")
        try:
            from tagteam import panel as _panel
            res = _panel.run_panel(self.project_dir, kind="auto", spec=spec, state=state, log=_log,
                                   notify=notify_macos)
        except Exception as e:  # the loop must never die because of the panel
            _log(f"   panel error: {type(e).__name__}: {e} — will retry", kind="panel", **_state_ctx(state))
            self._panel_owed_seq = seq
            return False
        if res.status in ("deferred", "error", "not-ready", "cancelled", "superseded"):
            # undecided: slot busy / live other runner / transient / cancelled
            # (the pause marker holds; `tagteam resume` re-enters) / superseded
            # by a rounds-only AMEND (same seq still owed) — retry on identical
            # ticks; a seq change clears the latch naturally
            if self._panel_owed_seq != seq:
                _log(f"   panel: undecided ({res.reason}) — reviewer hand-off withheld until the panel decides", kind="panel", **_state_ctx(state))
            self._panel_owed_seq = seq
            return False
        self._panel_owed_seq = None
        if res.status == "stale":
            _log(f"   panel: {res.reason} — this observation is stale; not dispatching", kind="panel", **_state_ctx(state))
            return False
        if res.status == "merged":
            _log("   panel: merged — the panel's entry is the reviewer's response (reviewer not dispatched)", kind="panel", **_state_ctx(state))
            self._notify_panel_verdict(res, state)
            return False
        return bool(res.dispatch)

    def _notify_panel_verdict(self, res, state: dict) -> None:
        """Phase 77: the moment the arbiter would otherwise nudge the silent
        reviewer pane. Only for a verdict this run produced or recovered (a
        decision is known); best-effort — it never changes the hand-off."""
        decision = getattr(res, "decision", None)
        if not decision:
            return
        try:
            where = f"{state.get('phase')} {state.get('type')} r{state.get('round')}"
            after = ("Cycle approved." if decision == "APPROVE"
                     else "Waiting on the arbiter." if decision in ("ESCALATE", "NEED_HUMAN")
                     else f"Turn is {self.lead_name}'s.")
            notify_macos("Tagteam", f"Panel: {decision} on {where}. {after}")
        except Exception as e:
            _log(f"   panel: notify failed: {type(e).__name__}: {e}", kind="panel", **_state_ctx(state))

    def _maybe_gate(self, state: dict) -> bool:
        """Phase 38: run the gatekeeper for a reviewer-ready submission.
        Returns True when the reviewer may be handed off now (gate
        disabled / not applicable / PASS / already decided PASS for this
        very submission), False when the hand-off must not happen in this
        tick (BOUNCE — the turn moved to the lead; deferred — the latch
        retries on identical ticks; error — fail closed for this tick).
        Byte-identical behaviour when the gate is not enabled."""
        spec = self.gatekeeper
        if spec is None or not getattr(spec, "enabled", False):
            return True
        seq = state.get("seq")
        try:
            from tagteam import gatekeeper as _gk
            res = _gk.run_gate(self.project_dir, kind="auto", spec=spec, state=state, log=_log)
        except Exception as e:  # the loop must never die because of the gate
            _log(f"   gate error: {type(e).__name__}: {e} — will retry", kind="gate", **_state_ctx(state))
            self._gate_owed_seq = seq
            return False
        if res.status in ("deferred", "error", "not-ready", "superseded"):
            # undecided (slot busy / live other runner / transient / superseded
            # by a rounds-only AMEND on the same seq) — retry on identical
            # ticks; the reviewer waits for a decision
            if self._gate_owed_seq != seq:
                _log(f"   gate: undecided ({res.reason}) — reviewer hand-off withheld until the gate decides", kind="gate", **_state_ctx(state))
            self._gate_owed_seq = seq
            return False
        self._gate_owed_seq = None
        if res.status == "stale":
            _log(f"   gate: {res.reason} — this observation is stale; not dispatching", kind="gate", **_state_ctx(state))
            return False
        if res.status == "bounce":
            _log("   gate: bounced — turn is the lead's (reviewer not dispatched)", kind="gate", **_state_ctx(state))
            return False
        if not res.dispatch:
            _log(f"   gate: {res.reason} — no hand-off", kind="gate", **_state_ctx(state))
            return False
        return True


def _build_processor(
    *,
    mode: str,
    lead_pane: str,
    reviewer_pane: str,
    confirm: bool,
    timeout_minutes: int,
    project_dir: str,
    max_retries: int,
    retry_delay: float,
    pre_send_delay: float,
    turn_timeout_minutes: int | None = None,
    tail_rounds: int | None = None,
    turn_retries: int = 0,
) -> _StateProcessor | None:
    """Resolve config + iTerm session IDs into a ready processor.

    Returns None if iterm2 mode is requested but session IDs are missing,
    or if headless mode fails startup validation (caller should bail out
    — error already logged here).
    """
    config_path = Path(project_dir) / "tagteam.yaml"
    config = read_config(config_path)
    if config:
        lead_name, reviewer_name = get_agent_names(config)
        lead_name = lead_name or "lead"
        reviewer_name = reviewer_name or "reviewer"
    else:
        lead_name = "lead"
        reviewer_name = "reviewer"

    lead_session_id = None
    reviewer_session_id = None
    if mode in TAB_BACKENDS:
        from tagteam.tabs import get_session_id, session_backend
        file_backend = session_backend(project_dir)
        if file_backend is not None and file_backend != mode:
            _log(f"ERROR: .handoff-session.json was written by the {file_backend!r}"
                 f" backend, but --mode {mode} was requested.", kind="error")
            _log(f"  Run 'tagteam watch --mode {file_backend}' (or just 'tagteam watch'"
                 " to auto-detect), or recreate the session with"
                 f" 'tagteam session start --backend {mode}'.")
            return None
        lead_session_id = get_session_id("lead", project_dir)
        reviewer_session_id = get_session_id("reviewer", project_dir)
        if not lead_session_id or not reviewer_session_id:
            _log("ERROR: Could not find session IDs in .handoff-session.json", kind="error")
            _log("  Run 'python -m tagteam session start' first.")
            return None

    # Phase 33: escalation briefer — opt-in; problems warn and disable, never block.
    briefer_spec = None
    try:
        from tagteam.briefer import resolve_briefer
        bs = resolve_briefer(config or {}, project_dir)
        if bs.enabled:
            briefer_spec = bs
        elif bs.problems:
            _log("WARNING: escalation briefer disabled for this run:")
            for pr in bs.problems:
                _log(f"  - {pr}")
    except Exception as e:
        _log(f"WARNING: escalation briefer disabled for this run: {e}")

    # Phase 38: gatekeeper pre-checks — opt-in; problems warn and disable.
    gate_spec = None
    try:
        from tagteam.gatekeeper import resolve_gatekeeper
        gs = resolve_gatekeeper(config or {})
        if gs.enabled:
            gate_spec = gs
        elif gs.problems:
            _log("WARNING: gatekeeper disabled for this run:")
            for pr in gs.problems:
                _log(f"  - {pr}")
    except Exception as e:
        _log(f"WARNING: gatekeeper disabled for this run: {e}")

    # Phase 39: reviewer panel — opt-in; problems warn and disable.
    panel_spec = None
    try:
        from tagteam.panel import resolve_panel
        from tagteam.headless import DEFAULT_TAIL_ROUNDS as _DTR
        ps = resolve_panel(config or {}, project_dir,
                           tail_n=(tail_rounds if tail_rounds is not None else _DTR))
        if ps.enabled:
            panel_spec = ps
        elif ps.problems:
            _log("WARNING: reviewer panel disabled for this run:")
            for pr in ps.problems:
                _log(f"  - {pr}")
    except Exception as e:
        _log(f"WARNING: reviewer panel disabled for this run: {e}")

    # Phase 41: watchdog re-send interval — problems warn and use the default.
    # Phase 71: one resolution, shared with the cockpit's Rules tab.
    from tagteam.config import resolve_watcher, WATCHER_DEFAULT_RESEND_MINUTES
    resend_minutes, wproblems = resolve_watcher(config or {})
    if wproblems:
        _log(f"WARNING: watcher config ignored (default resend {WATCHER_DEFAULT_RESEND_MINUTES}m):")
        for pr in wproblems:
            _log(f"  - {pr}")

    engine = None
    if mode == "headless":
        from tagteam.headless import (HeadlessEngine,
                                      DEFAULT_TURN_TIMEOUT_MINUTES,
                                      DEFAULT_TAIL_ROUNDS)
        engine = HeadlessEngine(
            project_dir, config,
            lead_name=lead_name, reviewer_name=reviewer_name,
            timeout_minutes=(turn_timeout_minutes
                             if turn_timeout_minutes is not None
                             else DEFAULT_TURN_TIMEOUT_MINUTES),
            tail_rounds=(tail_rounds if tail_rounds is not None
                         else DEFAULT_TAIL_ROUNDS),
            confirm=confirm, log=_log, notify=notify_macos,
            retries=turn_retries,
        )
        errors = engine.validate()
        if errors:
            _log("ERROR: headless mode cannot start:", kind="error")
            for e in errors:
                _log(f"  - {e}")
            return None

    return _StateProcessor(
        mode=mode,
        lead_name=lead_name,
        reviewer_name=reviewer_name,
        lead_pane=lead_pane,
        reviewer_pane=reviewer_pane,
        lead_session_id=lead_session_id,
        reviewer_session_id=reviewer_session_id,
        confirm=confirm,
        timeout_minutes=timeout_minutes,
        project_dir=project_dir,
        max_retries=max_retries,
        retry_delay=retry_delay,
        pre_send_delay=pre_send_delay,
        engine=engine,
        briefer=briefer_spec,
        gatekeeper=gate_spec,
        panel=panel_spec,
        resend_minutes=resend_minutes,
    )


def _log_startup_banner(processor: _StateProcessor, interval: int) -> None:
    _log(f"Watching handoff-state.json"
         f" (interval: {interval}s, mode: {processor.mode})", kind="start")
    _log(f"Lead: {processor.lead_name} | Reviewer: {processor.reviewer_name}")
    rm = getattr(processor, "resend_minutes", None)
    if rm is not None:
        _log(f"Watchdog re-send: {'off' if rm == 0 else f'every {rm}m when the agent is idle, max {processor.WATCHDOG_MAX_RESENDS}'}")
    gk = getattr(processor, "gatekeeper", None)
    if gk is not None and getattr(gk, "enabled", False):
        _log(f"Gatekeeper: on ({', '.join(gk.on)} cycles"
             f"{'; tests: ' + (gk.tests_command if isinstance(gk.tests_command, str) else ' '.join(map(str, gk.tests_command))) if gk.tests_command else ''})")
    pn = getattr(processor, "panel", None)
    if pn is not None and getattr(pn, "enabled", False):
        _log(f"Panel: on ({', '.join(pn.on)} cycles; lenses: {', '.join(pn.lens_names)}; "
             f"reviewer via {pn.provider})")
        if processor.mode in TAB_BACKENDS or processor.mode == "tmux":
            _log(f"Panel: on {'/'.join(pn.on)} turns the reviewer pane is not sent the turn; the lenses run here.")
    if processor.mode == "tmux":
        _log(f"Panes: lead={processor.lead_pane},"
             f" reviewer={processor.reviewer_pane}")
        for name, pane in [("lead", processor.lead_pane),
                           ("reviewer", processor.reviewer_pane)]:
            if pane_exists(pane):
                _log(f"  {name} pane OK: {pane}")
            else:
                _log(f"  WARNING: {name} pane '{pane}' not found")
    elif processor.mode in TAB_BACKENDS:
        app = "iTerm2" if processor.mode == "iterm2" else "Terminal.app"
        for name, sid in [("lead", processor.lead_session_id),
                          ("reviewer", processor.reviewer_session_id)]:
            if processor.tabs.session_id_is_valid(sid):
                _log(f"  {name} session OK: {sid}")
            else:
                _log(f"  WARNING: {name} session '{sid}'"
                     f" not found in {app}")
    elif processor.mode == "headless" and processor.engine is not None:
        eng = processor.engine
        for role in ("lead", "reviewer"):
            spec = eng.roles.get(role)
            if spec:
                _log(f"  {role}: {spec.provider} via {spec.executable}")
        _log(f"  turn timeout: {eng.timeout_s / 60:.0f} min |"
             f" round tail: {eng.tail_n} | retries: {eng.retries} |"
             f" logs: {eng.project_root}/.tagteam/turns/")
    if processor.briefer is not None:
        _log(f"  escalation briefer: on ({processor.briefer.provider}, "
             f"timeout {processor.briefer.timeout_s / 60:.0f} min)")
    info = processor._pause_info()
    if info is not None:
        processor._log_paused(info, force=True)
    if processor.confirm:
        _log("Confirm mode: will pause before sending commands")
    print(flush=True)


# ---------------------------------------------------------------------------
# Watcher pidfile (Phase 34): a project-bound liveness record. Tagteam's own
# launch shape (`python -m tagteam watch --mode X` from the project cwd) puts
# no project path on argv, so argv-matching cannot bind a watcher to a
# project; the pidfile (pid + creation identity + mode) can. Written at
# start, removed on clean exit; a stale file (dead pid / identity mismatch)
# is reported, never trusted.
#
# OPT-IN (3.0 arc §2: flag-off behavior is identical to the previous
# release): the file is written only when the project has opted into the
# cockpit (`serve: {theme: cockpit}` in tagteam.yaml) or the watcher was
# started with `--pidfile`. Otherwise `tagteam watch` writes no pidfile;
# the cockpit then falls back to the cwd-bound process scan / in-flight
# identity (see `cockpit_api.watcher_status`).
#
# Phase 67 is the one exception to "a bare watch writes nothing new": every
# watcher records its event log and heartbeat (`tagteam/watchlog.py`) into an
# EXISTING `.tagteam/` — never creating it. The pidfile stays opt-in.
# ---------------------------------------------------------------------------

WATCHER_PIDFILE = "watcher.json"


def pidfile_enabled(project_root: str | Path, explicit: bool | None = None) -> bool:
    """True when the watcher should keep a pidfile: `--pidfile` given, or
    the project's tagteam.yaml has `serve.theme: cockpit`. Never raises."""
    if explicit is not None:
        return bool(explicit)
    try:
        cfg = read_config(Path(project_root) / "tagteam.yaml") or {}
        serve = cfg.get("serve") if isinstance(cfg, dict) else None
        theme = serve.get("theme") if isinstance(serve, dict) else None
        return isinstance(theme, str) and theme.strip().lower() == "cockpit"
    except Exception:
        return False


def _one_line(value) -> str:
    """A free-form state value made safe to type into a terminal: line breaks
    and control characters become spaces, so it cannot submit the text early."""
    text = "".join(c if c.isprintable() else " " for c in str(value))
    return " ".join(text.split()) or "?"


def _completion_message(state: dict, result: str) -> str:
    """What a terminal watcher types to the lead when a cycle is done. Only an
    approved plan leaves the lead something owed under the contract; every
    other ending says so (Phase 87: "act on your turn" was sent for all of
    them, and cost the lead a turn spent finding out that none was due)."""
    phase = _one_line(state.get("phase", "?"))
    if result == "roadmap-complete":
        return ("The roadmap run is complete: all its phases are finished. No handoff turn is due. "
                "Finish any close-out your project instructions call for.")
    if state.get("type") == "plan" and result == "approved":
        return (f"{STANDARD_TURN_COMMAND}. The plan for {phase} is approved: "
                "implement it now, then submit the implementation for review "
                "using the contract's start impl workflow.")
    if state.get("type") == "impl" and result == "approved":
        return (f"The implementation of {phase} is approved and its review cycle is closed. "
                "No handoff turn is due. Finish any close-out your project instructions call for; "
                "do not start another phase unless the arbiter asked for it.")
    return (f"The {_one_line(state.get('type', '?'))} review of {phase} is closed ({_one_line(result)}). "
            "No handoff turn is due.")


def pidfile_path(project_root: str | Path) -> Path:
    return Path(project_root) / ".tagteam" / WATCHER_PIDFILE


def write_pidfile(project_root: str | Path, mode: str) -> Path | None:
    """Record this process as the project's watcher. Best-effort. Published
    atomically (Phase 86): readers take no lock, so they see the whole previous
    record or the whole new one, and a write that fails or is interrupted
    leaves the previous one in place."""
    import os
    from tagteam import procs
    from tagteam.headless import _write_marker
    p = pidfile_path(project_root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {"pid": os.getpid(), "ident": procs.identity(os.getpid()), "mode": mode,
                   "started_at": datetime.now(timezone.utc).isoformat(),
                   "argv": list(sys.argv), "project_dir": str(Path(project_root).resolve())}
        _write_marker(p, payload)
        return p
    except OSError:
        return None


def read_pidfile(project_root: str | Path) -> dict | None:
    import json
    p = pidfile_path(project_root)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def remove_pidfile(project_root: str | Path, pid: int | None = None) -> bool:
    """Remove the pidfile if it names `pid` (default: this process)."""
    import os
    pid = os.getpid() if pid is None else pid
    cur = read_pidfile(project_root)
    if cur is None or cur.get("pid") != pid:
        return False
    try:
        pidfile_path(project_root).unlink()
        return True
    except OSError:
        return False


def _discard_own_pidfile(project_root: str | Path) -> None:
    """Startup/exit cleanup for the watcher that holds the project's exclusive
    lock (Phase 79). Removes our pidfile; and also a pidfile that exists but
    does not parse, which `remove_pidfile` cannot recognise: `write_pidfile`
    can no longer leave one (Phase 86), but a watcher killed while running an
    earlier version could. A readable record naming another pid is left alone.
    Best-effort; call it nowhere else."""
    if remove_pidfile(project_root):
        return
    p = pidfile_path(project_root)
    try:
        if p.is_file() and not p.is_symlink() and read_pidfile(project_root) is None:
            p.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Phase 58: one watcher per project

WATCHER_LOCK_DIR_ENV = "TAGTEAM_WATCHER_LOCK_DIR"
REVIEW_MODE = "review"       # Phase 99: `tagteam review` holds the lock, not a watcher


class WatcherLock:
    """An exclusive, non-blocking OS lock held for the watcher's lifetime, on a
    per-user file keyed by the resolved project path
    (`~/.tagteam/watchers/<hash>.lock`, like the port leases). It lives outside
    the project because a bare `tagteam watch` must write no new file there
    (3.0-arc constraint; since Phase 67 the watcher's event log and heartbeat
    in an existing `.tagteam/` are the one approved exception). The OS releases it when the process dies; the fd is
    non-inheritable, so an agent turn the watcher spawns never keeps it. The
    file's JSON content only names the holder for refusal messages."""

    def __init__(self, fd: int, path: Path):
        self.fd = fd
        self.path = path

    def release(self) -> None:
        import os
        if self.fd is None:
            return
        try:
            if sys.platform == "win32":  # pragma: no cover - Windows CI
                import msvcrt
                os.lseek(self.fd, 1 << 30, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = None


def watcher_lock_path(project_root: str | Path) -> Path:
    import hashlib
    import os
    override = os.environ.get(WATCHER_LOCK_DIR_ENV)
    base = Path(override) if override else Path.home() / ".tagteam" / "watchers"
    key = hashlib.sha256(str(Path(project_root).resolve()).encode("utf-8")).hexdigest()[:20]
    return base / f"{key}.lock"


def acquire_watcher_lock(project_root: str | Path, mode: str) -> WatcherLock | None:
    """The lock, or None when another process holds it."""
    import json
    import os
    from tagteam import procs
    p = watcher_lock_path(project_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if sys.platform == "win32":  # pragma: no cover - Windows CI
            import msvcrt
            os.lseek(fd, 1 << 30, os.SEEK_SET)   # same far offset as dualwrite: content stays writable
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    try:
        payload = json.dumps({"pid": os.getpid(), "ident": procs.identity(os.getpid()), "mode": mode,
                              "started_at": datetime.now(timezone.utc).isoformat()}).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, payload)
    except OSError:
        pass
    return WatcherLock(fd, p)


def read_watcher_lock(project_root: str | Path) -> dict | None:
    import json
    try:
        data = json.loads(watcher_lock_path(project_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _ancestor_pids(limit: int = 16) -> set[int]:
    import os
    from tagteam import procs
    out, pid = set(), os.getpid()
    for _ in range(limit):
        ppid = procs.parent_pid(pid)
        if not ppid or ppid in out or ppid <= 1:
            break
        out.add(ppid)
        pid = ppid
    return out


def other_live_watcher(project_root: str | Path) -> dict | None:
    """Another live watcher for this project found by the identity-checked
    pidfile or the process scan (covers releases without the lock), or None.
    This process and its ancestors (a launcher shim) never count."""
    import os
    from tagteam import procs
    from tagteam.cockpit_api import WATCH_ARGV_RE, watcher_status
    snapshot = procs.list_processes(WATCH_ARGV_RE.pattern)
    if any(pid != os.getpid() and WATCH_ARGV_RE.search(argv) for pid, argv in snapshot):
        ancestors = _ancestor_pids()
        snapshot = [(pid, argv) for pid, argv in snapshot if pid not in ancestors]
    ws = watcher_status(project_root, procs_snapshot=snapshot)
    if ws.get("running") and ws.get("source") in ("pidfile", "process-scan") and ws.get("pid") != os.getpid():
        return ws
    return None


def _refusal(holder: dict | None) -> str:
    if holder and holder.get("pid"):
        started = ""
        if holder.get("started_at"):
            try:
                started = ", started " + datetime.fromisoformat(holder["started_at"]).astimezone().strftime("%H:%M")
            except ValueError:
                started = ""
        pid = holder["pid"]
        if holder.get("mode") == REVIEW_MODE:
            return (f"[tagteam] refused: a review is running for this project (`tagteam review`, pid {pid}{started}).\n"
                    f"  Wait for it to finish, or end it: tagteam cancel-turn")
        return (f"[tagteam] refused: another watcher is already running for this project "
                f"(pid {pid}, {holder.get('mode') or '?'}{started}).\n"
                f"  Stop it first: kill {pid}   (or the cockpit's watcher Stop)")
    return ("[tagteam] refused: another watcher holds this project's watcher lock.\n"
            "  Stop the other watcher first.")


class _StopSignal(KeyboardInterrupt):
    """What the SIGTERM handler raises: caught wherever Ctrl-C is. A subclass because CPython
    up to 3.13 remembers a plain KeyboardInterrupt that left `exec(<str>)` (importing any
    dataclass runs one, watchdog's included) and then exits by SIGINT, `-2` to a parent, even
    though it was caught and cleaned up. The check is for that exact type."""


def _install_sigterm_as_interrupt() -> None:
    """SIGTERM (`kill <pid>`, the cockpit's Stop, `serve` shutdown) runs the
    same cleanup as Ctrl-C: pidfile removed, lock released, an in-flight
    headless turn killed by `run_process`. Main thread only; never raises.
    Phase 98: SIGHUP (the terminal tab was closed) does the same, unless it is
    ignored already (`nohup`). It can arrive twice, from the shell and from the
    terminal; the second must not interrupt the cleanup."""
    import signal as _signal

    def _raise(*_a):
        raise _StopSignal

    def _raise_hup(*_a):
        _signal.signal(_signal.SIGHUP, _signal.SIG_IGN)
        raise _StopSignal

    try:
        _signal.signal(_signal.SIGTERM, _raise)
        if hasattr(_signal, "SIGHUP") and _signal.getsignal(_signal.SIGHUP) != _signal.SIG_IGN:
            _signal.signal(_signal.SIGHUP, _raise_hup)
    except (ValueError, OSError, AttributeError):
        pass


def _pidfile_root(project_dir: str) -> str:
    if project_dir == ".":
        try:
            from tagteam.state import _resolve_project_root
            return _resolve_project_root()
        except Exception:
            return "."
    return project_dir


def watch(
    interval: int = 10,
    mode: str = "notify",
    lead_pane: str = "tagteam:0.0",
    reviewer_pane: str = "tagteam:0.2",
    confirm: bool = False,
    timeout_minutes: int = 30,
    project_dir: str = ".",
    max_retries: int = 3,
    retry_delay: float = 2.0,
    pre_send_delay: float = 1.0,
    force_poll: bool = False,
    turn_timeout_minutes: int | None = None,
    tail_rounds: int | None = None,
    turn_retries: int = 0,
    pidfile: bool | None = None,
) -> bool:
    """Main watch loop. Blocks until interrupted with Ctrl-C.

    `pidfile`: True/False forces the Phase 34 liveness record on/off; None
    (default) follows the project's cockpit opt-in (`serve.theme: cockpit`).

    Returns False if the watcher could not start (missing iTerm session
    IDs, headless startup validation failed); True otherwise.

    Delegates per-tick work to _StateProcessor. Trigger source is either
    polling (default fallback when ``watchdog`` isn't installed, or when
    ``force_poll=True``) or watchdog filesystem events (when available).

    Phase 58: refuses (returns False, before anything is built) when another
    watcher runs for this project; holds `.tagteam/watcher.lock` until exit.
    """
    lock_root = _pidfile_root(project_dir)
    other = other_live_watcher(lock_root)
    if other is not None:
        print(_refusal(other), file=sys.stderr, flush=True)
        return False
    watcher_lock = acquire_watcher_lock(lock_root, mode)
    if watcher_lock is None:
        print(_refusal(read_watcher_lock(lock_root)), file=sys.stderr, flush=True)
        return False
    try:
        return _watch_locked(interval=interval, mode=mode, lead_pane=lead_pane, reviewer_pane=reviewer_pane,
                             confirm=confirm, timeout_minutes=timeout_minutes, project_dir=project_dir,
                             max_retries=max_retries, retry_delay=retry_delay, pre_send_delay=pre_send_delay,
                             force_poll=force_poll, turn_timeout_minutes=turn_timeout_minutes,
                             tail_rounds=tail_rounds, turn_retries=turn_retries, pidfile=pidfile)
    finally:
        watcher_lock.release()


def _watch_locked(*, interval, mode, lead_pane, reviewer_pane, confirm, timeout_minutes, project_dir,
                  max_retries, retry_delay, pre_send_delay, force_poll, turn_timeout_minutes,
                  tail_rounds, turn_retries, pidfile) -> bool:
    # Phase 67: every watcher records its narration and a heartbeat into an
    # existing `.tagteam/` (the pidfile below stays opt-in). Tied to this
    # call, not to `keep_pidfile`.
    global _SINK
    from tagteam import watchlog
    _SINK = watchlog.Sink(_pidfile_root(project_dir), mode, every_s=interval)
    try:
        return _watch_sinked(interval=interval, mode=mode, lead_pane=lead_pane, reviewer_pane=reviewer_pane,
                             confirm=confirm, timeout_minutes=timeout_minutes, project_dir=project_dir,
                             max_retries=max_retries, retry_delay=retry_delay, pre_send_delay=pre_send_delay,
                             force_poll=force_poll, turn_timeout_minutes=turn_timeout_minutes,
                             tail_rounds=tail_rounds, turn_retries=turn_retries, pidfile=pidfile)
    finally:
        sink, _SINK = _SINK, None
        if sink is not None:
            sink.close()


def _watch_sinked(*, interval, mode, lead_pane, reviewer_pane, confirm, timeout_minutes, project_dir,
                  max_retries, retry_delay, pre_send_delay, force_poll, turn_timeout_minutes,
                  tail_rounds, turn_retries, pidfile) -> bool:
    """Phase 79: SIGTERM is turned into KeyboardInterrupt before `watch()` is
    called, but only the loops caught it. A stop during startup (widest right
    after the pidfile is written, which is what every stopper waits for) died
    with an uncaught interrupt: exit -2, a traceback, no `stop` event. One
    catch around the whole run; the loops still consume their own, so the log
    carries exactly one `stop` either way."""
    try:
        return _watch_started(interval=interval, mode=mode, lead_pane=lead_pane, reviewer_pane=reviewer_pane,
                              confirm=confirm, timeout_minutes=timeout_minutes, project_dir=project_dir,
                              max_retries=max_retries, retry_delay=retry_delay, pre_send_delay=pre_send_delay,
                              force_poll=force_poll, turn_timeout_minutes=turn_timeout_minutes,
                              tail_rounds=tail_rounds, turn_retries=turn_retries, pidfile=pidfile)
    except KeyboardInterrupt:
        _log("Watcher stopped.", kind="stop")
        return True


def _watch_started(*, interval, mode, lead_pane, reviewer_pane, confirm, timeout_minutes, project_dir,
                  max_retries, retry_delay, pre_send_delay, force_poll, turn_timeout_minutes,
                  tail_rounds, turn_retries, pidfile) -> bool:
    processor = _build_processor(
        mode=mode,
        lead_pane=lead_pane,
        reviewer_pane=reviewer_pane,
        confirm=confirm,
        timeout_minutes=timeout_minutes,
        project_dir=project_dir,
        max_retries=max_retries,
        retry_delay=retry_delay,
        pre_send_delay=pre_send_delay,
        turn_timeout_minutes=turn_timeout_minutes,
        tail_rounds=tail_rounds,
        turn_retries=turn_retries,
    )
    if processor is None:
        return False

    _log_startup_banner(processor, interval)

    if mode == "headless" and not force_poll:
        # A headless tick blocks for the length of a turn; running that
        # inside a watchdog callback is the wrong shape. Poll instead.
        force_poll = True
        _log("[trigger] headless mode uses poll trigger")

    pidfile_root = _pidfile_root(project_dir)
    keep_pidfile = pidfile_enabled(pidfile_root, pidfile)
    try:
        # Phase 79: the write is inside its own cleanup, so a stop that lands
        # during it (or right after) cannot leave the pidfile behind.
        if keep_pidfile:
            write_pidfile(pidfile_root, mode)
        if not force_poll:
            from tagteam import watcher_events
            if watcher_events.is_available():
                _log("[trigger] event-driven (watchdog) with 30s heartbeat")
                if _SINK is not None:
                    _SINK.every_s = 30.0
                if _run_event_loop(processor, project_dir):
                    return True
                if _SINK is not None:
                    _SINK.every_s = float(interval)
                # Event loop failed at startup — fall through to poll mode.
                _log(f"[trigger] falling back to poll mode"
                     f" (interval={interval}s)")
            else:
                _log("[trigger] poll mode (install `tagteam[event]`"
                     " to enable event-driven mode)")
        else:
            _log(f"[trigger] poll mode (forced via --poll, interval={interval}s)")

        _run_poll_loop(processor, project_dir, interval)
        return True
    finally:
        if keep_pidfile:
            _discard_own_pidfile(pidfile_root)


def _run_poll_loop(processor: "_StateProcessor",
                   project_dir: str, interval: int) -> None:
    try:
        while True:
            processor.try_repair()
            state = read_state(project_dir)
            _beat(state)
            if state is not None:
                processor.tick(state)
                _beat_after_tick(project_dir)
            time.sleep(interval)
    except KeyboardInterrupt:
        _log("Watcher stopped.", kind="stop")


def _run_event_loop(processor: "_StateProcessor", project_dir: str) -> bool:
    """Run the event-driven loop. Returns True on clean exit (Ctrl-C),
    False if the watchdog observer failed to start (caller should fall
    back to poll mode).

    Filesystem-event backends can fail at runtime even when watchdog
    imports cleanly — for example macOS FSEvents can raise
    ``SystemError: Cannot start fsevents stream`` on certain volumes,
    and inotify can hit ``OSError(ENOSPC)`` when the user's
    inotify-watch quota is exhausted. In those cases we log the reason
    and let watch() drop back to polling so the watcher keeps running.
    """
    from tagteam import watcher_events

    state_path = get_state_path(project_dir)

    def on_change():
        processor.try_repair()
        state = read_state(project_dir)
        _beat(state)
        if state is not None:
            processor.tick(state)
            _beat_after_tick(project_dir)

    try:
        watcher_events.watch_with_events(state_path, on_change)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        _log(f"[trigger] event mode failed:"
             f" {type(e).__name__}: {e}", kind="error")
        return False
    # Phase 67: `watch_with_events` swallows the interrupt itself (Ctrl-C and
    # the SIGTERM handler both arrive as KeyboardInterrupt inside its sleep)
    # and returns normally, so the clean-exit line belongs here — one `stop`
    # whichever way the loop ended, as in poll mode.
    _log("Watcher stopped.", kind="stop")
    return True


# --- CLI entry point ---

def _auto_detect_mode(project_dir: str = ".") -> tuple[str, str | None]:
    """Pick the best send-keys mode based on what's actually set up.

    Returns (mode, reason). `reason` is a human-readable one-liner the
    caller can log so the operator knows why this mode was chosen
    (or why we fell back to notify).

    Priority:
      1. iterm2 / terminal — if `.handoff-session.json` has session IDs for
         BOTH lead and reviewer roles; the file's `backend` field picks
         which (a pre-3.6 file without one is iTerm2). Means `tagteam
         session start --backend iterm2|terminal --launch` ran successfully.
      2. tmux — if the default tmux session exists. Means
         `tagteam session start --backend tmux --launch` ran.
      3. notify — fallback. The watcher will pop macOS notifications
         but won't auto-type into either agent's terminal.
    """
    try:
        from tagteam.tabs import get_session_id, session_backend
        lead_sid = get_session_id("lead", project_dir)
        reviewer_sid = get_session_id("reviewer", project_dir)
        if lead_sid and reviewer_sid:
            backend = session_backend(project_dir) or "iterm2"
            if backend in TAB_BACKENDS:
                return backend, f"{backend} session IDs found"
    except Exception:
        pass

    try:
        from tagteam.session import session_exists
        if session_exists():
            return "tmux", "tmux session 'tagteam' found"
    except Exception:
        pass

    return "notify", (
        "no iterm2/terminal session file or tmux session detected — "
        "watcher will only post notifications. Run "
        "`tagteam session start --launch` to enable auto-send."
    )


def watch_command(args: list[str]) -> int:
    """Parse CLI args and start the watcher. `status` / `log` (Phase 67) are
    reads of the watcher's heartbeat and event log and start nothing."""
    if args and args[0] in ("status", "log"):
        from tagteam import watchlog
        return watchlog.command(args, _pidfile_root("."))
    interval = 10
    mode = None  # None = auto-detect; explicit --mode overrides.
    lead_pane = "tagteam:0.0"
    reviewer_pane = "tagteam:0.2"
    confirm = False
    timeout_minutes = 30
    max_retries = 3
    retry_delay = 2.0
    pre_send_delay = 1.0
    force_poll = False
    turn_timeout_minutes = None
    tail_rounds = None
    turn_retries = 0
    pidfile = None

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--pidfile":
            pidfile = True
            i += 1
        elif arg == "--interval" and i + 1 < len(args):
            interval = int(args[i + 1])
            i += 2
        elif arg == "--mode" and i + 1 < len(args):
            mode = args[i + 1]
            if mode not in ("notify", "tmux", "iterm2", "terminal", "headless"):
                print(f"Invalid mode: {mode}. Use 'notify', 'tmux', 'iterm2',"
                      " 'terminal', or 'headless'.")
                return 1
            i += 2
        elif arg == "--lead-pane" and i + 1 < len(args):
            lead_pane = args[i + 1]
            i += 2
        elif arg == "--reviewer-pane" and i + 1 < len(args):
            reviewer_pane = args[i + 1]
            i += 2
        elif arg == "--confirm":
            confirm = True
            i += 1
        elif arg == "--timeout" and i + 1 < len(args):
            timeout_minutes = int(args[i + 1])
            i += 2
        elif arg == "--retries" and i + 1 < len(args):
            max_retries = int(args[i + 1])
            i += 2
        elif arg == "--retry-delay" and i + 1 < len(args):
            retry_delay = float(args[i + 1])
            i += 2
        elif arg == "--send-delay" and i + 1 < len(args):
            pre_send_delay = float(args[i + 1])
            i += 2
        elif arg == "--poll":
            force_poll = True
            i += 1
        elif arg == "--turn-timeout" and i + 1 < len(args):
            turn_timeout_minutes = int(args[i + 1])
            i += 2
        elif arg == "--tail-rounds" and i + 1 < len(args):
            tail_rounds = int(args[i + 1])
            i += 2
        elif arg == "--turn-retries" and i + 1 < len(args):
            turn_retries = int(args[i + 1])
            if turn_retries < 0:
                print("--turn-retries must be >= 0")
                return 1
            i += 2
        elif arg in ("-h", "--help"):
            print("Usage: python -m tagteam watch [options]")
            print()
            print("Options:")
            print("  --interval N       Poll interval in seconds (default: 10)")
            print("  --mode MODE        'notify', 'tmux', 'iterm2', 'terminal', or 'headless'")
            print("                     (default: auto-detect from session state;")
            print("                      'headless' is never auto-detected)")
            print("  --lead-pane TARGET tmux pane target for lead (default: tagteam:0.0)")
            print("  --reviewer-pane T  tmux pane target for reviewer (default: tagteam:0.2)")
            print("  --confirm          Pause for confirmation before sending commands")
            print("  --timeout N        Alert after N minutes of inactivity (default: 30)")
            print("  --retries N        Max send retries on failure (default: 3)")
            print("  --retry-delay N    Seconds between retries (default: 2.0)")
            print("  --send-delay N     Seconds to wait before sending (default: 1.0)")
            print("  --poll             Force polling mode (skip watchdog event detection)")
            print("  --pidfile          Keep .tagteam/watcher.json (pid + identity) for the cockpit's")
            print("                     liveness strip; implied by `serve: {theme: cockpit}` in tagteam.yaml")
            print()
            print("Headless mode (opt-in, --mode headless):")
            print("  --turn-timeout N   Kill a spawned turn after N minutes (default: 60)")
            print("  --tail-rounds N    Rounds of history in each turn's context (default: 3)")
            print("  --turn-retries N   Retry a failed turn up to N times, only when the")
            print("                     repo and handoff fingerprints are unchanged (default: 0)")
            print("  Follow the in-flight turn with: tagteam tail")
            print("  Controls (any mode): tagteam pause / resume / cancel-turn / interject")
            return 0
        else:
            print(f"Unknown argument: {arg}")
            return 1

    if mode is None:
        mode, reason = _auto_detect_mode(".")
        _log(f"[mode] auto-detected: {mode} ({reason})")

    try:
        # Phase 79: a stop before the watcher's log exists (handler install,
        # other-watcher check, lock) has nothing to record: exit 0, no traceback.
        _install_sigterm_as_interrupt()
        started = watch(
            interval=interval,
            mode=mode,
            lead_pane=lead_pane,
            reviewer_pane=reviewer_pane,
            confirm=confirm,
            timeout_minutes=timeout_minutes,
            max_retries=max_retries,
            retry_delay=retry_delay,
            pre_send_delay=pre_send_delay,
            force_poll=force_poll,
            turn_timeout_minutes=turn_timeout_minutes,
            tail_rounds=tail_rounds,
            turn_retries=turn_retries,
            pidfile=pidfile,
        )
    except KeyboardInterrupt:
        return 0
    return 0 if started else 1
