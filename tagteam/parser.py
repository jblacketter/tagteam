"""Shared cycle document parser — extracts structured data from handoff cycles.

Used by both the TUI (handoff_reader.py) and the web dashboard (server.py)
to parse cycle documents into structured round data.

Supports two formats:
  - JSONL + JSON status (new): docs/handoffs/{phase}_{type}_rounds.jsonl
  - Markdown (legacy): docs/handoffs/{phase}_{type}_cycle.md
"""

from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path


def extract_all_rounds(cycle_path: Path) -> list[dict] | None:
    """Extract all rounds from a handoff cycle document.

    Returns a list of dicts, one per round, each with keys:
        round, lead_text, reviewer_text, lead_summary, reviewer_summary,
        action (reviewer), lead_action
    Returns None if parsing fails.
    """
    try:
        content = cycle_path.read_text(encoding="utf-8")
    except OSError:
        return None

    round_matches = list(re.finditer(r"^## Round (\d+)", content, re.MULTILINE))
    if not round_matches:
        return None

    rounds = []
    for i, match in enumerate(round_matches):
        round_num = int(match.group(1))
        start = match.start()
        end = round_matches[i + 1].start() if i + 1 < len(round_matches) else len(content)
        round_content = content[start:end]

        lead_text = _extract_section(round_content, "### Lead")
        reviewer_text = _extract_section(round_content, "### Reviewer")

        lead_action = None
        if lead_text:
            m = re.search(r"\*\*Action:(?:\*\*)?\s*(\w+)", lead_text)
            if m:
                lead_action = m.group(1)

        action = None
        if reviewer_text:
            m = re.search(r"\*\*Action:(?:\*\*)?\s*(\w+)", reviewer_text)
            if m:
                action = m.group(1)

        lead_summary = _extract_summary(lead_text) if lead_text else None
        reviewer_summary = _extract_summary(reviewer_text) if reviewer_text else None

        rounds.append({
            "round": round_num,
            "lead_text": lead_text,
            "reviewer_text": reviewer_text,
            "lead_summary": lead_summary,
            "reviewer_summary": reviewer_summary,
            "lead_action": lead_action,
            "action": action,
        })

    return rounds


def format_rounds_html(rounds: list[dict]) -> str:
    """Format parsed rounds as HTML for the web dashboard.

    Returns an HTML string with structured round display including
    headers, actions, and content for each round.
    """
    if not rounds:
        return '<p class="no-data">No rounds found.</p>'

    parts = []
    for r in rounds:
        round_num = r["round"]
        parts.append(f'<div class="round-block">')
        parts.append(f'<h3 class="round-header">Round {round_num}</h3>')

        # Lead section
        lead_action = r.get("lead_action") or ""
        lead_summary = escape(r.get("lead_summary") or "No submission yet.")
        parts.append(f'<div class="round-agent lead-section">')
        parts.append(f'<span class="agent-label">Lead</span>')
        if lead_action:
            parts.append(f'<span class="action-badge">{escape(lead_action)}</span>')
        parts.append(f'<p>{lead_summary}</p>')
        parts.append('</div>')

        # Reviewer section
        action = r.get("action") or ""
        reviewer_summary = escape(r.get("reviewer_summary") or "Awaiting response.")
        parts.append(f'<div class="round-agent reviewer-section">')
        parts.append(f'<span class="agent-label">Reviewer</span>')
        if action:
            action_class = "approved" if action == "APPROVE" else "changes" if action == "REQUEST_CHANGES" else ""
            parts.append(f'<span class="action-badge {action_class}">{escape(action)}</span>')
        parts.append(f'<p>{reviewer_summary}</p>')
        parts.append('</div>')

        parts.append('</div>')

    return "\n".join(parts)


def _extract_section(content: str, heading: str) -> str | None:
    """Extract text between a heading and the next heading or end."""
    pattern = re.escape(heading) + r"\s*\n(.*?)(?=\n### |\n## |\n---|\n<!-- CYCLE_STATUS|$)"
    match = re.search(pattern, content, re.DOTALL)
    if match:
        return match.group(1).strip()
    return None


def _extract_summary(text: str) -> str | None:
    """Extract the first substantive line after the Action declaration."""
    lines = text.split("\n")
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("**Action:"):
            continue
        if stripped.startswith("#"):
            continue
        if stripped.startswith("**Non-blocking"):
            continue
        if stripped.startswith("**Blocking"):
            continue
        if stripped == "_awaiting response_":
            continue
        return stripped
    return None


def _content_summary(content: str) -> str | None:
    """Extract a summary from JSONL round content (first substantive line)."""
    if not content:
        return None
    for line in content.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("**"):
            continue
        if stripped.startswith("#"):
            continue
        if stripped.startswith("-"):
            continue
        return stripped
    # Fall back to first non-empty line
    for line in content.split("\n"):
        stripped = line.strip()
        if stripped:
            return stripped
    return None


# Phase 33: arbiter rulings are reviewer-role entries whose content starts
# with this prefix (see cycle.add_ruling).
RULING_PREFIX = "[ARBITER RULING by "


def parse_jsonl_rounds(jsonl_path: Path, skipped: list[int] | None = None) -> list[dict] | None:
    """Parse JSONL round entries into the same structure as extract_all_rounds().

    Returns a list of dicts with keys: round, lead_text, reviewer_text,
    lead_summary, reviewer_summary, action, lead_action, lead_amendments.

    `lead_amendments` is a list of `{"content": str, "ts": str}` dicts for
    AMEND entries attached to that round (always present, possibly empty).

    A line that is not a JSON object is left out. Phase 92: pass `skipped` to
    learn which (1-based line numbers are appended to it).
    """
    if not jsonl_path.exists():
        return None
    return parse_jsonl_text(jsonl_path.read_text(encoding="utf-8"), skipped)


def parse_jsonl_text(text: str, skipped: list[int] | None = None) -> list[dict] | None:
    """`parse_jsonl_rounds` for text that is already read (Phase 94: one
    snapshot of the file for the rounds and for their line numbers)."""
    entries = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if line:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                entry = None
            if isinstance(entry, dict):
                entries.append(entry)
            elif skipped is not None:
                skipped.append(number)

    if not entries:
        return None

    # Group by round number; keep the canonical lead SUBMIT_FOR_REVIEW and
    # the reviewer's response separately, and accumulate AMENDs per round.
    by_round: dict[int, dict] = {}
    amendments_by_round: dict[int, list[dict]] = {}
    entries_by_round: dict[int, list[dict]] = {}
    rulings_by_round: dict[int, list[dict]] = {}
    for e in entries:
        r = e.get("round", 0)
        if r not in by_round:
            by_round[r] = {"lead": None, "reviewer": None}
        # Phase 33: additive full history per round — nothing hidden by the
        # last-entry-per-role grouping below.
        raw = {"role": e.get("role"), "action": e.get("action"), "ts": e.get("ts", ""),
               "updated_by": e.get("updated_by"), "content": e.get("content", "")}
        entries_by_round.setdefault(r, []).append(raw)
        if str(e.get("content", "")).startswith(RULING_PREFIX):
            rulings_by_round.setdefault(r, []).append(raw)
        if e.get("action") == "AMEND" and e.get("role") == "lead":
            amendments_by_round.setdefault(r, []).append({
                "content": e.get("content", ""),
                "ts": e.get("ts", ""),
            })
        else:
            by_round[r][e.get("role", "lead")] = e

    rounds = []
    for round_num in sorted(by_round.keys()):
        pair = by_round[round_num]
        lead_entry = pair.get("lead")
        reviewer_entry = pair.get("reviewer")

        lead_text = lead_entry["content"] if lead_entry else None
        reviewer_text = reviewer_entry["content"] if reviewer_entry else None
        lead_action = lead_entry["action"] if lead_entry else None
        action = reviewer_entry["action"] if reviewer_entry else None

        rounds.append({
            "round": round_num,
            "lead_text": lead_text,
            "reviewer_text": reviewer_text,
            "lead_summary": _content_summary(lead_text) if lead_text else None,
            "reviewer_summary": _content_summary(reviewer_text) if reviewer_text else None,
            "lead_action": lead_action,
            "action": action,
            "lead_amendments": amendments_by_round.get(round_num, []),
            "entries": entries_by_round.get(round_num, []),
            "rulings": rulings_by_round.get(round_num, []),
        })

    return rounds if rounds else None


def read_cycle_rounds(phase: str, cycle_type: str,
                      project_dir: str = ".",
                      skipped: list[int] | None = None) -> list[dict] | None:
    """Dispatcher: reads rounds from JSONL first, falls back to markdown.

    Single entry point for all round reading. Returns the same structure
    regardless of underlying format.

    When `project_dir == "."`, the project root is resolved via
    `tagteam.state._resolve_project_root()` so the read path matches the
    write path (init/add) and works from subdirectories. Explicit paths
    are honored verbatim. `skipped`: see `parse_jsonl_rounds`.
    """
    if project_dir == ".":
        from tagteam.state import _resolve_project_root
        project_dir = _resolve_project_root()
    project_path = Path(project_dir)
    handoffs = project_path / "docs" / "handoffs"
    legacy = project_path / ".tagteam" / "legacy"

    # Check JSONL first — look in docs/handoffs/, then .tagteam/legacy/
    # (post-Step-B-activation location). Preserves AMEND grouping which
    # the DB-flat read in cycle.read_rounds doesn't reconstruct.
    for d in (handoffs, legacy):
        jsonl_path = d / f"{phase}_{cycle_type}_rounds.jsonl"
        if jsonl_path.exists():
            rounds = parse_jsonl_rounds(jsonl_path, skipped)
            if rounds:
                for r in rounds:
                    r.setdefault("lead_amendments", [])
                    r.setdefault("entries", [])
                    r.setdefault("rulings", [])
            return rounds

    # Fall back to legacy markdown. Markdown predates the AMEND action
    # and cannot represent amendments — backfill an empty list per round
    # so consumers can rely on the schema regardless of source format.
    md_path = handoffs / f"{phase}_{cycle_type}_cycle.md"
    if md_path.exists():
        rounds = extract_all_rounds(md_path)
        if rounds:
            for r in rounds:
                r["lead_amendments"] = []
                r.setdefault("entries", [])
                r.setdefault("rulings", [])
        return rounds

    return None
