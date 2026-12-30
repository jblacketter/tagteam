"""Phase 99: what a reviewer asked the arbiter, and how long an answer counts.

A question is either RECORDED (the cycle is `needs-human` or `escalated`) or UNRECORDED: the
reviewer said it in its last message and ended without a verdict. Tagteam never judges what such
a message means. An unrecorded one is kept in `.tagteam/review-question.json`, not in the pause
marker, so a pause or a resume cannot lose it.

An answer is an ordinary interjection for the reviewer whose `observed_state` carries `answer`:
what it belongs to. `is_live()` is the ONE rule for how long it counts, decided from the round
file: the same cycle incarnation (`born`, the first entry's time, because `cycle init` starts a
file over), the same round, and no reviewer entry since it was stored."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

QUESTION_RELPATH = Path(".tagteam") / "review-question.json"


class NotesUnavailable(RuntimeError):
    """The arbiter's notes could not be read, or an owed answer is not among them."""


def _hash(*parts) -> str:
    return hashlib.sha256("\0".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def entries(root: str | Path, phase: str, ctype: str) -> list[dict]:
    from tagteam.cycle import read_rounds_file
    return read_rounds_file(phase, ctype, str(root)) or []


def born(rounds: list[dict]) -> str:
    return str(rounds[0].get("ts") or "") if rounds else ""


def round_of(rounds: list[dict]) -> int:
    return max((int(e.get("round") or 0) for e in rounds), default=0)


def event_of(phase: str, ctype: str, entry: dict) -> str:
    """What a recorded question is known by."""
    return f"{phase}|{ctype}|{int(entry.get('round') or 0)}|{entry.get('role')}|{entry.get('action')}|{entry.get('ts')}"


def answered_after(rounds: list[dict], n: int) -> dict | None:
    """The first reviewer entry at or after position `n`."""
    return next((e for e in rounds[n:] if e.get("role") == "reviewer"), None)


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

def answer_of(row: dict) -> dict | None:
    """The `answer` record of an interjection, or None for an ordinary one."""
    raw = row.get("observed_state")
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    a = data.get("answer") if isinstance(data, dict) else None
    return a if isinstance(a, dict) else None


def is_live(answer: dict, rounds: list[dict]) -> bool:
    n = answer.get("entries")
    return (bool(rounds) and isinstance(n, int) and answer.get("born") == born(rounds) and len(rounds) >= n
            and answer.get("round") == round_of(rounds) and answered_after(rounds, n) is None)


def live_notes(rows: list[dict], root: str | Path, phase: str | None, ctype: str | None) -> list[dict]:
    """`rows` without answers that have ended. Ordinary notes pass untouched. A live answer to an
    unrecorded question also gets `asked`, because the new process does not know that it asked."""
    out, rounds = [], None
    for r in rows:
        a = answer_of(r)
        if a is None:
            out.append(r)
            continue
        if rounds is None:
            rounds = entries(root, phase, ctype) if phase and ctype else []
        if is_live(a, rounds):
            out.append({**r, "asked": a.get("asked")})
    return out


def answers(conn, phase: str, ctype: str) -> list[dict]:
    """Every answer row of the cycle's name, any incarnation, oldest first, with its `answer`."""
    from tagteam import db
    return [{**r, "answer": a} for r in db.get_interjections(conn, phase=phase, cycle_type=ctype)
            if (a := answer_of(r)) is not None]


def owed(rows: list[dict], rounds: list[dict]) -> dict | None:
    """The newest stored answer that still counts and no reviewer has received."""
    return next((r for r in reversed(rows) if r["delivered_ts"] is None and r["retired_ts"] is None
                 and is_live(r["answer"], rounds)), None)


def retire_ended(conn, root: str | Path, phase: str, ctype: str, ts: str) -> None:
    """Bookkeeping only: `is_live()` already keeps an ended answer out."""
    from tagteam import db
    rounds = entries(root, phase, ctype)
    for r in answers(conn, phase, ctype):
        if r["delivered_ts"] is None and r["retired_ts"] is None and not is_live(r["answer"], rounds):
            db.retire_interjection(conn, r["id"], by="tagteam (the reviewer has answered since)", ts=ts)


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------

@dataclass
class Question:
    event: str            # what was asked: the recorded entry's key, or the turn's stem
    recorded: bool
    phase: str
    type: str
    round: int
    born: str
    entries: int          # round entries now: an AMEND after the question changes the id
    text: str
    action: str = ""      # NEED_HUMAN | ESCALATE | REQUEST_CHANGES (stale rounds) | ""
    ts: str = ""
    agent: str = ""
    pause_id: str | None = None
    log_path: str | None = None
    amended: bool = False

    @property
    def id(self) -> str:
        return "q-" + _hash(self.event, self.born, self.entries)[:8]


def question_path(root: str | Path) -> Path:
    return Path(root) / QUESTION_RELPATH


def keep(root: str | Path, record: dict) -> None:
    """Store an unrecorded question. Caller holds the writer lock."""
    from tagteam.headless import _refuse_if_read_only, _write_marker
    _refuse_if_read_only()
    p = question_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    _write_marker(p, record)


def current(root: str | Path) -> Question | None:
    """What the reviewer asked and has not followed with an entry, answered or not. Reads files
    only and creates nothing."""
    from tagteam.cycle import FILES_ONLY, read_status
    from tagteam.state import read_state
    root = str(root)
    st = read_state(root) or {}
    phase, ctype = st.get("phase"), st.get("type")
    if not phase or not ctype:
        return None
    rounds = entries(root, phase, ctype)
    if not rounds:
        return None
    status = read_status(phase, ctype, root, conn=FILES_ONLY) or {}
    base = dict(phase=phase, type=ctype, round=round_of(rounds), born=born(rounds), entries=len(rounds))
    if status.get("state") in ("needs-human", "escalated"):
        e = rounds[-1]
        return Question(event=event_of(phase, ctype, e),
                        recorded=True, text=str(e.get("content") or ""), action=str(e.get("action") or ""),
                        ts=str(e.get("ts") or ""), agent=str(e.get("updated_by") or ""), **base)
    try:
        q = json.loads(question_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(q, dict) or not isinstance(q.get("entries"), int):
        return None
    if (q.get("phase"), q.get("type"), q.get("round"), q.get("born")) != (phase, ctype, base["round"], base["born"]):
        return None
    if status.get("state") != "in-progress" or status.get("ready_for") != "reviewer" \
            or len(rounds) < q["entries"] or answered_after(rounds, q["entries"]) is not None:
        return None
    return Question(event=str(q.get("stem")), recorded=False, text=str(q.get("text") or ""), ts=str(q.get("ts") or ""),
                    agent=str(q.get("agent") or ""), pause_id=q.get("pause_id"), log_path=q.get("log_path"),
                    amended=len(rounds) > q["entries"], **base)


def final_message(provider: str, events_path: str | Path) -> str:
    """The agent's last message, whole (the readable log cuts it). "" when there is none."""
    text = ""
    try:
        lines = Path(events_path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if provider == "codex" and ev.get("type") == "item.completed":
            item = ev.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                text = item["text"]
        elif provider == "claude" and ev.get("type") == "result" and isinstance(ev.get("result"), str):
            text = ev["result"]
    return text.strip()
