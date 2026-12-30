"""
Small process helpers (Phase 32): liveness, parent pid, stable creation
identity, and process-tree kill — used by `tagteam cancel-turn` to bind a
recorded PID to the turn that spawned it before signalling anything.

`identity(pid)` returns "<pid>:<creation-time-string>" taken verbatim from
the platform tool (POSIX `ps -o lstart=`; Linux additionally
`/proc/<pid>/stat` starttime ticks; Windows `Win32_Process.CreationDate`).
The engine records it at spawn with this same function, so a later
comparison is plain string equality — a reused PID has a different
creation string. Any lookup failure returns None (callers treat that as
"unverifiable" and refuse to kill).
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_TIMEOUT = 5


def _run(argv: list[str], env: dict | None = None) -> str | None:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=_TIMEOUT, env=env)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return r.stdout


def _ps_field(pid: int, field: str) -> str | None:
    out = _run(["ps", "-o", f"{field}=", "-p", str(pid)])
    if out is None:
        return None
    out = out.strip()
    return out or None


def _win_query(pid: int, prop: str) -> str | None:  # pragma: no cover - Windows CI
    ps = None
    for cand in ("powershell", "pwsh"):
        import shutil
        ps = shutil.which(cand)
        if ps:
            break
    if not ps:
        return None
    out = _run([ps, "-NoProfile", "-NonInteractive", "-Command",
                f"(Get-CimInstance Win32_Process -Filter \"ProcessId={int(pid)}\").{prop}"])
    if out is None:
        return None
    out = out.strip()
    return out or None


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":  # pragma: no cover - Windows CI
        out = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
        return bool(out) and str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); ps state 'Z' means it's dead for our purposes.
    state = _ps_field(pid, "stat")
    if state and state.startswith("Z"):
        return False
    return True


def parent_pid(pid: int) -> int | None:
    if sys.platform == "win32":  # pragma: no cover - Windows CI
        out = _win_query(pid, "ParentProcessId")
    else:
        out = _ps_field(pid, "ppid")
    if not out:
        return None
    try:
        return int(out.strip())
    except ValueError:
        return None


def identity(pid: int) -> str | None:
    """Stable creation identity string, or None if unverifiable."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if sys.platform == "win32":  # pragma: no cover - Windows CI
        created = _win_query(pid, "CreationDate")
        return f"{pid}:{created}" if created else None
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            # field 22 is starttime; the comm field may contain spaces/parens,
            # so split after the last ')'.
            rest = stat.rsplit(")", 1)[1].split()
            starttime = rest[19]  # fields 3.. → index 0 is field 3 → field 22 is index 19
            return f"{pid}:{starttime}"
        except Exception:
            pass
    lstart = _ps_field(pid, "lstart")
    return f"{pid}:{lstart}" if lstart else None


# ---------------------------------------------------------------------------
# Phase 98: three-valued answers for the turn slot. `pid_alive` and `identity`
# above turn a failed lookup into an answer ("dead", another string); whoever
# decides that a process is GONE on their word can start a second agent beside
# a living one. Only positive evidence counts here.

ALIVE, DEAD, UNKNOWN = "alive", "dead", "unknown"


def probe(pid: int) -> str:
    """ALIVE, DEAD or UNKNOWN. A lookup that fails is UNKNOWN, never DEAD."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return UNKNOWN
    if sys.platform == "win32":
        out = _run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"])
        if not out or not out.strip():
            return UNKNOWN
        return ALIVE if re.search(rf'^"[^"]*","{pid}"', out, re.M) else DEAD
    for last in (False, True):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return DEAD
        except PermissionError:
            return ALIVE
        except OSError:
            return UNKNOWN
        state = _ps_field(pid, "stat")
        if state:
            return DEAD if state.startswith("Z") else ALIVE
        # `ps` had no answer: the process ended in between (ask once more), or `ps` failed
    return UNKNOWN


_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_START_ID = re.compile(
    r"(?P<utc>utc):(?P<up>[1-9]\d*):(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (?P<mon>" + "|".join(_MONTHS) + r") (?P<day>\d{1,2}) "
    r"(?P<h>\d\d):(?P<m>\d\d):(?P<s>\d\d) (?P<y>\d{4})"
    r"|(?P<ticks>ticks):[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}:(?P<tp>[1-9]\d*):\d+"
    r"|(?P<win>win):(?P<wp>[1-9]\d*):\d+", re.ASCII)


def _parse_start(value) -> tuple[str, str] | None:
    """(tag, pid) of a complete `start_id`, or None. A damaged one proves
    nothing: read as "another start" it would declare a living process dead."""
    m = _START_ID.fullmatch(value) if isinstance(value, str) else None
    if m is None:
        return None
    if m["utc"]:
        try:
            datetime(int(m["y"]), _MONTHS.index(m["mon"]) + 1, int(m["day"]), int(m["h"]), int(m["m"]), int(m["s"]))
        except ValueError:
            return None
    return (m["utc"] or m["ticks"] or m["win"]), (m["up"] or m["tp"] or m["wp"])


def start_id(pid: int) -> str | None:
    """When `pid` started, in ONE tagged form per platform, or None. No
    fallback from one source to another, and nothing that depends on the
    reader's time zone or language (`identity()` does: the same live process
    reads differently under another TZ or LC_ALL)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if sys.platform == "win32":
        out = _win_query(pid, "CreationDate.ToUniversalTime().Ticks")
        got = f"win:{pid}:{out}" if out else None
    elif sys.platform.startswith("linux"):
        try:
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            stat = Path(f"/proc/{pid}/stat").read_text()
            got = f"ticks:{boot}:{pid}:{stat.rsplit(')', 1)[1].split()[19]}"
        except (OSError, IndexError, ValueError):
            got = None
    else:
        out = _run(["ps", "-o", "lstart=", "-p", str(pid)], env={**os.environ, "TZ": "UTC0", "LC_ALL": "C"})
        got = f"utc:{pid}:{' '.join(out.split())}" if out and out.strip() else None
    return got if _parse_start(got) else None


def same_process(recorded, now) -> bool | None:
    """True when both are the same `start_id`, False when both are well-formed,
    name the same pid in the same form and differ, None for anything else. Two
    missing values are None, not a match."""
    a, b = _parse_start(recorded), _parse_start(now)
    if a is None or a != b:
        return None
    return recorded == now


def cwd(pid: int) -> str | None:
    """Current working directory of `pid`, or None if unavailable
    (Linux: /proc; macOS/BSD: `lsof -a -p PID -d cwd -Fn`; Windows: None)."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if sys.platform == "win32":  # pragma: no cover - Windows CI
        return None
    if sys.platform.startswith("linux"):
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return None
    out = _run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
    if not out:
        return None
    for line in out.splitlines():
        if line.startswith("n") and len(line) > 1:
            return line[1:]
    return None


def list_processes(pattern: str | None = None) -> list[tuple[int, str]]:
    """[(pid, command line)] for visible processes — /proc on Linux (no
    subprocess), `ps -axo pid=,command=` elsewhere; empty on Windows.
    `pattern` (regex) filters command lines. Never raises."""
    import re
    rx = re.compile(pattern) if pattern else None
    out: list[tuple[int, str]] = []
    if sys.platform == "win32":  # pragma: no cover - Windows CI
        return out
    if sys.platform.startswith("linux"):
        try:
            entries = os.listdir("/proc")
        except OSError:
            entries = []
        for name in entries:
            if not name.isdigit():
                continue
            try:
                raw = Path(f"/proc/{name}/cmdline").read_bytes()
            except OSError:
                continue
            argv = raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
            if not argv or (rx and not rx.search(argv)):
                continue
            out.append((int(name), argv))
        return out
    text = _run(["ps", "-axo", "pid=,command="]) or ""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        pid_s, _, argv = line.partition(" ")
        if not pid_s.isdigit():
            continue
        argv = argv.strip()
        if rx and not rx.search(argv):
            continue
        out.append((int(pid_s), argv))
    return out


def kill_tree(pid: int) -> bool:
    """Kill `pid` and everything it spawned. Best-effort; returns True if a
    signal was sent."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    sent = False
    if sys.platform == "win32":  # pragma: no cover - Windows CI
        try:
            r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=15)
            sent = r.returncode == 0
        except Exception:
            sent = False
        return sent
    # The engine spawns children with start_new_session=True, so the child
    # is a process-group leader; kill the whole group, then the pid itself.
    try:
        os.killpg(pid, signal.SIGKILL)
        sent = True
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        os.kill(pid, signal.SIGKILL)
        sent = True
    except (ProcessLookupError, PermissionError, OSError):
        pass
    return sent
