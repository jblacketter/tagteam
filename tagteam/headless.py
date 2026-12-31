"""
Headless turn engine (Phase 31, 3.0 arc).

In ``tagteam watch --mode headless`` each turn is a fresh process instead
of keystrokes typed into a long-lived terminal: the orchestrator composes
a bounded context (handoff skill contract + current state + round-log
tail + the state's command), spawns the owed agent through its signed-in
CLI (``claude -p`` / ``codex exec``) with that prompt on stdin, streams
the structured stdout events and stderr to per-turn files, waits (with a
timeout), verifies that the *expected cycle transition* happened, and
records per-turn token usage in the ``usage`` table.

The spawned agent still writes its own round via ``tagteam cycle add`` /
``cycle init`` exactly as an interactive agent would — this module never
parses agent prose into a round. Failure (timeout, nonzero exit, exit 0
without the expected transition) pauses dispatch via a marker file and
notifies; there are no automatic retries.

Design reference: docs/phases/headless-turn-engine-30-arc.md.
"""

from __future__ import annotations

import codecs
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Callable

from tagteam.config import HEADLESS_PROVIDERS, get_headless_spec, validate_config
from tagteam import procs

# ---------------------------------------------------------------------------
# Constants / paths
# ---------------------------------------------------------------------------

TURNS_RELDIR = Path(".tagteam") / "turns"
INFLIGHT_NAME = "inflight.json"
CANCEL_NAME = "cancel-requested.json"
PAUSE_RELPATH = Path(".tagteam") / "headless-paused.json"
PREVIOUS_PAUSE_KEYS = ("reason", "outcome", "log_path", "ts")   # what a pause keeps of the one before it
# Phase 48: the packaged contract — what `setup` vendors and what a headless
# prompt falls back to when the project carries no local copy (the plugin
# serves it to Claude; tagteam composes its own prompts from this file).
from tagteam.contract import (SKILL_RELPATH, PACKAGED_SKILL_PATH,   # noqa: E402,F401
                              STANDARD_TURN_COMMAND)


def resolve_skill_path(project_root: str | Path,
                       explicit: Path | None = None) -> tuple[Path, str]:
    """Where the contract for a tagteam-composed prompt comes from.

    Order: an explicit path (``--skill-path``) → the project-local copy when
    it exists → the packaged copy. Returns ``(path, source)`` with source one
    of ``explicit`` / ``project`` / ``packaged``; the path may not exist
    (``validate`` reports that). Claude's plugin cache is never consulted.
    """
    if explicit is not None:
        return Path(explicit), "explicit"
    local = Path(project_root) / SKILL_RELPATH
    if local.is_file():
        return local, "project"
    return PACKAGED_SKILL_PATH, "packaged"

DEFAULT_TURN_TIMEOUT_MINUTES = 60
DEFAULT_TAIL_ROUNDS = 3
KEEP_TURN_LOGS = 50


OUTCOME_OK = "ok"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_NONZERO = "nonzero_exit"
OUTCOME_NO_ROUND = "no_round"
OUTCOME_SPAWN_FAILED = "spawn_failed"   # OSError from Popen (bad exe, perms, ...)
OUTCOME_CANCELLED = "cancelled"         # `tagteam cancel-turn` (Phase 32)

VARIADIC = -1  # option arity: one or more values until the next flag

_LEAD_ACTIONS = {"SUBMIT_FOR_REVIEW"}
_REVIEWER_ACTIONS = {"APPROVE", "REQUEST_CHANGES", "ESCALATE", "NEED_HUMAN"}


class HeadlessConfigError(ValueError):
    """Raised at startup for unresolvable executables or invalid args."""


class SpawnError(RuntimeError):
    """Raised by run_process when the child could not be started at all
    (OSError from Popen: missing/non-executable file, permissions, ...)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Adapter:
    """Per-provider invocation + event-parsing spec.

    ``canonical_head``/``canonical_tail`` are the flags tagteam owns
    (mode, structured output, cwd, prompt source). ``defaults`` are
    permission/sandbox flags grouped by *family*; a family's default is
    dropped when the user's ``headless.args`` sets an option of that
    family (``overridable``). ``options`` is the allowlist of user options
    with their arity; anything else in ``headless.args`` is rejected.
    ``reserved`` names are rejected in every spelling.
    """
    provider: str
    canonical_head: tuple[str, ...]
    canonical_tail: tuple[str, ...]
    defaults: dict[str, tuple[str, ...]]
    options: dict[str, int]
    reserved: frozenset[str]
    overridable: dict[str, str]
    short_with_value: frozenset[str] = frozenset()

    def family_of(self, name: str, values: list[str]) -> str | None:
        fam = self.overridable.get(name)
        if fam is not None:
            return fam
        return None


class ClaudeAdapter(Adapter):
    def family_of(self, name, values):  # noqa: D401 - see Adapter
        return super().family_of(name, values)


class CodexAdapter(Adapter):
    def family_of(self, name, values):
        fam = super().family_of(name, values)
        if fam is not None:
            return fam
        # `-c approval_policy=...` / `--config approval_policy=...`
        if name in ("-c", "--config") and values and \
                values[0].split("=", 1)[0].strip() == "approval_policy":
            return "approval"
        return None


CLAUDE = ClaudeAdapter(
    provider="claude",
    canonical_head=("-p", "--output-format", "stream-json", "--verbose"),
    canonical_tail=(),
    defaults={
        "permission": ("--permission-mode", "acceptEdits"),
        "tools": ("--allowedTools", "Bash", "Read", "Edit", "Write",
                  "Glob", "Grep"),
    },
    options={
        "--model": 1,
        "--fallback-model": 1,
        "--effort": 1,
        "--permission-mode": 1,
        "--dangerously-skip-permissions": 0,
        "--allowedTools": VARIADIC,
        "--allowed-tools": VARIADIC,
        "--disallowedTools": VARIADIC,
        "--disallowed-tools": VARIADIC,
        "--tools": VARIADIC,
        "--add-dir": VARIADIC,
        "--max-turns": 1,
        "--max-budget-usd": 1,
        "--append-system-prompt": 1,
        "--append-system-prompt-file": 1,
        "--system-prompt": 1,
        "--system-prompt-file": 1,
        "--settings": 1,
        "--setting-sources": 1,
        "--mcp-config": VARIADIC,
        "--strict-mcp-config": 0,
        "--plugin-dir": 1,
        "--betas": VARIADIC,
        "--no-session-persistence": 0,
        "--disable-slash-commands": 0,
        "--forward-subagent-text": 0,
    },
    reserved=frozenset({
        "-p", "--print", "--output-format", "--input-format", "--verbose",
        "-r", "--resume", "-c", "--continue", "--session-id",
        "--include-partial-messages", "--replay-user-messages",
        "--include-hook-events", "--from-pr", "--fork-session",
        "-h", "--help", "-v", "--version", "--ide", "--worktree", "-w",
    }),
    overridable={
        "--permission-mode": "permission",
        "--dangerously-skip-permissions": "permission",
        "--allowedTools": "tools",
        "--allowed-tools": "tools",
        "--tools": "tools",
    },
    short_with_value=frozenset(),
)

CODEX = CodexAdapter(
    provider="codex",
    # `-C <root>` is inserted at build time (see build_argv).
    canonical_head=("exec", "--json"),
    canonical_tail=("--skip-git-repo-check", "-"),
    defaults={
        "sandbox": ("--sandbox", "workspace-write"),
        "approval": ("-c", "approval_policy=never"),
    },
    options={
        "-m": 1, "--model": 1,
        "-s": 1, "--sandbox": 1,
        "-c": 1, "--config": 1,
        "-a": 1, "--ask-for-approval": 1,
        "--approve-for-me": 0,
        "--dangerously-bypass-approvals-and-sandbox": 0,
        "--dangerously-bypass-hook-trust": 0,
        "--add-dir": 1,
        "-p": 1, "--profile": 1,
        "--oss": 0,
        "--local-provider": 1,
        "--ignore-user-config": 0,
        "--ignore-rules": 0,
        "--color": 1,
        "--enable": 1, "--disable": 1,
    },
    reserved=frozenset({
        "exec", "--json", "-C", "--cd", "-o", "--output-last-message",
        "--output-schema", "--ephemeral", "--skip-git-repo-check",
        "-i", "--image", "-h", "--help", "-V", "--version",
    }),
    overridable={
        "-s": "sandbox", "--sandbox": "sandbox",
        "-a": "approval", "--ask-for-approval": "approval",
        "--approve-for-me": "approval",
        "--dangerously-bypass-approvals-and-sandbox": "approval",
    },
    short_with_value=frozenset({"-C", "-m", "-s", "-c", "-o", "-p", "-a", "-i"}),
)

ADAPTERS: dict[str, Adapter] = {"claude": CLAUDE, "codex": CODEX}


def _normalize_token(adapter: Adapter, tok: str) -> tuple[str, str | None]:
    """Split a flag token into (option_name, attached_value | None).

    ``--flag=value`` → ("--flag", "value"); ``-Cdir`` → ("-C", "dir") for
    short options that accept attached values; otherwise (tok, None).
    """
    if tok.startswith("--"):
        if "=" in tok:
            name, val = tok.split("=", 1)
            return name, val
        return tok, None
    # short option
    if len(tok) > 2 and tok[:2] in adapter.short_with_value:
        return tok[:2], tok[2:]
    return tok, None


def _looks_like_flag_or_marker(tok: str) -> bool:
    return tok == "-" or tok == "--" or tok.startswith("-")


def validate_user_args(adapter: Adapter, user_args: list[str]) -> tuple[list[str], set[str]]:
    """Structurally validate ``headless.args`` against the adapter's option
    table. Returns (normalized_tokens, overridden_families) or raises
    ``HeadlessConfigError`` naming the offending token.

    Every token must be consumed as a known option plus its arity of
    values. Positionals (bare text), ``-``, ``--``, unknown flags,
    reserved flags in any spelling, and dangling/flag-shaped values are
    all errors — so no user token can become the CLI's prompt or an
    option terminator, and the composed stdin prompt keeps ownership.
    """
    if not isinstance(user_args, list) or not all(isinstance(a, str) for a in user_args):
        raise HeadlessConfigError(
            "headless.args must be a list of strings (never a shell string)")
    out: list[str] = []
    families: set[str] = set()
    i = 0
    n = len(user_args)
    while i < n:
        tok = user_args[i]
        if tok in ("-", "--"):
            raise HeadlessConfigError(
                f"headless.args token {tok!r} is not allowed (prompt marker / "
                f"option terminator would displace the stdin prompt)")
        if not tok.startswith("-") or tok.strip() == "":
            raise HeadlessConfigError(
                f"headless.args token {tok!r} is positional text; only known "
                f"options are allowed (a positional would become the prompt)")
        name, attached = _normalize_token(adapter, tok)
        if name in adapter.reserved:
            raise HeadlessConfigError(
                f"headless.args token {tok!r} uses reserved option {name!r} "
                f"(owned by tagteam for provider {adapter.provider})")
        if name not in adapter.options:
            raise HeadlessConfigError(
                f"headless.args token {tok!r} is not a known {adapter.provider} "
                f"option; allowed: {', '.join(sorted(adapter.options))}")
        arity = adapter.options[name]
        values: list[str] = []
        i += 1
        if attached is not None:
            if arity == 0:
                raise HeadlessConfigError(
                    f"headless.args option {name!r} takes no value (got {tok!r})")
            values.append(attached)
            if arity == VARIADIC:
                while i < n and not _looks_like_flag_or_marker(user_args[i]):
                    values.append(user_args[i]); i += 1
        elif arity == 1:
            if i >= n or _looks_like_flag_or_marker(user_args[i]):
                got = user_args[i] if i < n else "<end>"
                raise HeadlessConfigError(
                    f"headless.args option {name!r} requires a value; got {got!r}")
            values.append(user_args[i]); i += 1
        elif arity == VARIADIC:
            while i < n and not _looks_like_flag_or_marker(user_args[i]):
                values.append(user_args[i]); i += 1
            if not values:
                raise HeadlessConfigError(
                    f"headless.args option {name!r} requires at least one value")
        # arity 0: nothing to consume
        fam = adapter.family_of(name, values)
        if fam:
            families.add(fam)
        out.append(name)
        out.extend(values)
    return out, families


def resolve_executable(provider: str, configured: str | None) -> str:
    """argv[0]: ``headless.executable`` if set (resolved with which when it
    isn't a path), else ``shutil.which(provider)``. Raises when unresolvable."""
    if configured is not None and not isinstance(configured, str):
        raise HeadlessConfigError(
            f"headless.executable must be a string (got {type(configured).__name__})")
    if configured:
        cand = configured
        p = Path(cand)
        if p.is_absolute() or os.sep in cand or (os.altsep and os.altsep in cand):
            if not p.exists():
                raise HeadlessConfigError(
                    f"headless.executable {configured!r} does not exist")
            if not p.is_file():
                raise HeadlessConfigError(
                    f"headless.executable {configured!r} is not a file")
            if not os.access(str(p), os.X_OK):
                raise HeadlessConfigError(
                    f"headless.executable {configured!r} is not executable")
            return str(p)
        found = shutil.which(cand)
        if not found:
            raise HeadlessConfigError(
                f"headless.executable {configured!r} not found on PATH")
        return found
    found = shutil.which(provider)
    if not found:
        raise HeadlessConfigError(
            f"{provider!r} CLI not found on PATH; install it or set "
            f"agents.<role>.headless.executable")
    return found


def build_argv(adapter: Adapter, executable: str, user_args: list[str],
               project_root: str | Path) -> list[str]:
    """Deterministic argv: ``[exe] + canonical_head (+ -C root for codex)
    + effective defaults + validated user args + canonical_tail``.

    The prompt-source marker (codex ``-``) is always the final token and
    nothing user-supplied can follow it; claude reads the prompt from
    stdin with ``-p`` and no positional.
    """
    validated, families = validate_user_args(adapter, user_args)
    argv: list[str] = [executable]
    argv.extend(adapter.canonical_head)
    if adapter.provider == "codex":
        argv.extend(["-C", str(project_root)])
    for fam, toks in adapter.defaults.items():
        if fam not in families:
            argv.extend(toks)
    argv.extend(validated)
    argv.extend(adapter.canonical_tail)
    return argv


def build_conversation_argv(adapter: Adapter, executable: str, user_args: list[str],
                            project_root: str | Path, *, session_id: str,
                            resume: bool) -> list[str]:
    """Phase 37 (lead conversation): the same deterministic argv as
    ``build_argv`` plus the continuity tokens tagteam owns.

    * claude — first turn ``--session-id <uuid>`` (so the id is known before
      the stream), later turns ``--resume <id>``; both are reserved for
      user args, only the engine sets them.
    * codex — first turn is ``build_argv``; a resumed turn keeps every parent
      option in front of the subcommand (``--sandbox``, ``-C``, ``-c`` are
      ``exec`` options, so ``exec resume <id> --sandbox …`` fails on
      0.147.0): ``[exe, exec, --json, -C, root, <defaults + validated
      args>, --skip-git-repo-check, resume, <thread_id>, -]``.
    """
    base = build_argv(adapter, executable, user_args, project_root)
    if adapter.provider == "claude":
        return base + (["--resume", session_id] if resume else ["--session-id", session_id])
    if adapter.provider == "codex":
        if not resume:
            return base
        assert base[-1] == "-", "codex argv must end with the stdin marker"
        return base[:-1] + ["resume", session_id, "-"]
    return base


_RESUME_PROBE: dict[str, bool] = {}


def codex_resume_supported(executable: str, *, run=None) -> bool:
    """Probe once per executable whether ``codex exec resume`` exists
    (0.147.0 has it; there is no stable public contract, so we check
    before ever relying on it). ``run`` is injectable for tests."""
    if executable in _RESUME_PROBE:
        return _RESUME_PROBE[executable]
    ok = False
    try:
        runner = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True,
                                                     timeout=8, encoding="utf-8",
                                                     errors="replace"))
        r = runner([executable, "exec", "resume", "--help"])
        out = (getattr(r, "stdout", "") or "") + (getattr(r, "stderr", "") or "")
        ok = getattr(r, "returncode", 1) == 0 and "resume" in out.lower()
    except Exception:
        ok = False
    _RESUME_PROBE[executable] = ok
    return ok


# ---------------------------------------------------------------------------
# Event rendering + usage parsing
# ---------------------------------------------------------------------------

def _short(text: str, n: int = 240) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def render_event(provider: str, line: str) -> str | None:
    """Render one structured stdout line into a human log line, or None
    to skip it. Never raises."""
    line = line.strip()
    if not line:
        return None
    try:
        ev = json.loads(line)
    except ValueError:
        return f"[{provider}] {_short(line)}"
    if not isinstance(ev, dict):
        return None
    try:
        if provider == "claude":
            return _render_claude(ev)
        if provider == "codex":
            return _render_codex(ev)
    except Exception:  # rendering must never break the runner
        return None
    return None


def _render_claude(ev: dict) -> str | None:
    t = ev.get("type")
    if t == "system":
        if ev.get("subtype") == "init":
            return (f"[claude] session {ev.get('session_id')} "
                    f"model {ev.get('model')} "
                    f"permission {ev.get('permissionMode')}")
        return None
    if t == "assistant":
        msg = ev.get("message") or {}
        parts = []
        for block in msg.get("content") or []:
            bt = block.get("type")
            if bt == "text" and block.get("text"):
                parts.append(_short(block["text"], 400))
            elif bt == "tool_use":
                inp = block.get("input") or {}
                desc = inp.get("command") or inp.get("file_path") or \
                    inp.get("pattern") or json.dumps(inp)
                parts.append(f"→ {block.get('name')}: {_short(desc, 200)}")
        return "\n".join(parts) if parts else None
    if t == "user":
        msg = ev.get("message") or {}
        parts = []
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                content = block.get("content")
                if isinstance(content, list):
                    content = " ".join(
                        c.get("text", "") for c in content if isinstance(c, dict))
                flag = " (error)" if block.get("is_error") else ""
                parts.append(f"← {_short(content or '', 200)}{flag}")
        return "\n".join(parts) if parts else None
    if t == "result":
        usage = ev.get("usage") or {}
        return (f"[claude] result {ev.get('subtype')} turns={ev.get('num_turns')} "
                f"in={usage.get('input_tokens')} out={usage.get('output_tokens')} "
                f"cache_read={usage.get('cache_read_input_tokens')} "
                # no dollar figure: turns run on a subscription, and the cockpit's lanes now show this
                # line in full view (Phase 68b). Tokens, turns and time are the honest units.
                f"duration_ms={ev.get('duration_ms')}")
    return None


def _render_codex(ev: dict) -> str | None:
    t = ev.get("type")
    if t == "thread.started":
        return f"[codex] thread {ev.get('thread_id')}"
    if t in ("item.started", "item.completed"):
        item = ev.get("item") or {}
        it = item.get("type")
        if it == "agent_message" and t == "item.completed":
            return _short(item.get("text", ""), 400)
        if it == "command_execution":
            if t == "item.started":
                return f"$ {_short(item.get('command', ''), 300)}"
            return (f"  exit {item.get('exit_code')}: "
                    f"{_short(item.get('aggregated_output', ''), 300)}")
        if it == "reasoning" and t == "item.completed":
            return None
        if t == "item.completed":
            return f"[codex] {it}: {_short(json.dumps(item), 200)}"
        return None
    if t == "turn.completed":
        u = ev.get("usage") or {}
        return (f"[codex] turn completed in={u.get('input_tokens')} "
                f"cached={u.get('cached_input_tokens')} "
                f"out={u.get('output_tokens')}")
    if t == "turn.failed" or t == "error":
        return f"[codex] {t}: {_short(json.dumps(ev), 300)}"
    return None


def parse_usage(provider: str, event_lines: list[str]) -> dict | None:
    """Extract the per-turn usage record from the retained structured
    stdout. Returns a dict of usage-table fields, or None if no usage
    could be found (caller writes a null-token row + diagnostic)."""
    events: list[dict] = []
    for line in event_lines:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            events.append(ev)
    if not events:
        return None
    try:
        if provider == "claude":
            return _usage_claude(events)
        if provider == "codex":
            return _usage_codex(events)
    except Exception:
        return None
    return None


def _usage_claude(events: list[dict]) -> dict | None:
    result = None
    model = None
    session_id = None
    for ev in events:
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            model = ev.get("model") or model
            session_id = ev.get("session_id") or session_id
        elif ev.get("type") == "result":
            result = ev
    if result is None:
        return None
    usage = result.get("usage") or {}
    mu = result.get("modelUsage")
    if not isinstance(mu, dict):
        mu = {}
    if not model and mu:
        model = next(iter(mu.keys()), None)
    return {
        "model": model,
        "session_id": result.get("session_id") or session_id,
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_read_tokens": usage.get("cache_read_input_tokens"),
        "cache_write_tokens": usage.get("cache_creation_input_tokens"),
        "cost_usd": result.get("total_cost_usd"),
        "num_turns": result.get("num_turns"),
        "model_usage_json": model_usage_json(mu),
    }


# Phase 55: `modelUsage` → per-model token split. Only the four token counts
# survive (no cost, no other keys); bounded so a malformed stream cannot
# bloat the usage row.
_MODEL_USAGE_FIELDS = (("inputTokens", "input_tokens"), ("outputTokens", "output_tokens"),
                       ("cacheReadInputTokens", "cache_read_tokens"),
                       ("cacheCreationInputTokens", "cache_write_tokens"))
MODEL_USAGE_MAX_MODELS = 16
MODEL_USAGE_MAX_NAME = 128


def sanitize_model_usage(mu) -> dict | None:
    """`{model: {input_tokens, output_tokens, cache_read_tokens,
    cache_write_tokens}}` from a Claude result's `modelUsage`, or None.
    Entries with a non-string/oversized name, a non-dict value or no integer
    token field are dropped; more than MODEL_USAGE_MAX_MODELS entries → None."""
    if not isinstance(mu, dict) or not mu or len(mu) > MODEL_USAGE_MAX_MODELS:
        return None
    out: dict[str, dict] = {}
    for name, entry in mu.items():
        if not isinstance(name, str) or not name or len(name) > MODEL_USAGE_MAX_NAME:
            continue
        if not isinstance(entry, dict):
            continue
        tokens = {}
        for src, dst in _MODEL_USAGE_FIELDS:
            v = entry.get(src)
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                tokens[dst] = v
        if tokens:
            out[name] = tokens
    return out or None


def model_usage_json(mu) -> str | None:
    clean = sanitize_model_usage(mu)
    return json.dumps(clean, sort_keys=True) if clean else None


def parse_rate_limits(provider: str, event_lines: list[str]) -> list[dict]:
    """Phase 34: the LATEST `rate_limit_event` per kind in a Claude stream
    (`{"type":"rate_limit_event","rate_limit_info":{status, resetsAt,
    rateLimitType, ...}}`). Returns `[{kind, status, resets_at, payload}]`
    with `resets_at` as ISO-8601 UTC (or None). Codex emits no equivalent →
    `[]`. Never raises."""
    if provider != "claude":
        return []
    latest: dict[str, dict] = {}
    for line in event_lines:
        line = line.strip()
        if not line or "rate_limit" not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "rate_limit_event":
            continue
        info = ev.get("rate_limit_info")
        if not isinstance(info, dict):
            continue
        kind = str(info.get("rateLimitType") or "unknown")
        resets = info.get("resetsAt")
        resets_iso = None
        if isinstance(resets, (int, float)) and resets > 0:
            try:
                resets_iso = datetime.fromtimestamp(float(resets), tz=timezone.utc).isoformat()
            except (OverflowError, OSError, ValueError):
                resets_iso = None
        elif isinstance(resets, str) and resets:
            resets_iso = resets
        latest[kind] = {"kind": kind, "status": info.get("status"),
                        "resets_at": resets_iso, "payload": info}
    return list(latest.values())


def record_rate_limits(project_root: str | Path, provider: str,
                       event_lines: list[str], log=None) -> int:
    """Upsert the latest rate-limit signal(s) from a turn's event stream
    into `rate_limits`. Best-effort: never raises; returns rows written."""
    signals = parse_rate_limits(provider, event_lines)
    if not signals:
        return 0
    try:
        from tagteam import db
        conn = db.connect(project_dir=str(project_root))
    except Exception as e:
        if log:
            log(f"   headless: could not open DB for rate-limit signal: {e}")
        return 0
    n = 0
    try:
        for sig in signals:
            db.upsert_rate_limit(conn, provider=provider, kind=sig["kind"],
                                 status=sig["status"], resets_at=sig["resets_at"],
                                 payload=sig["payload"], ts=_now_iso())
            n += 1
    except Exception as e:
        if log:
            log(f"   headless: rate-limit row failed: {e}")
    finally:
        conn.close()
    return n


def _usage_codex(events: list[dict]) -> dict | None:
    thread_id = None
    last_usage = None
    turns = 0
    for ev in events:
        t = ev.get("type")
        if t == "thread.started":
            thread_id = ev.get("thread_id") or thread_id
        elif t == "turn.completed":
            turns += 1
            if isinstance(ev.get("usage"), dict):
                last_usage = ev["usage"]
    if last_usage is None:
        return None
    return {
        "model": None,
        "session_id": thread_id,
        "input_tokens": last_usage.get("input_tokens"),
        "output_tokens": last_usage.get("output_tokens"),
        "cache_read_tokens": last_usage.get("cached_input_tokens"),
        "cache_write_tokens": last_usage.get("cache_write_input_tokens"),
        "cost_usd": None,
        "num_turns": turns or None,
    }


# ---------------------------------------------------------------------------
# Start-command parsing + prompt composition
# ---------------------------------------------------------------------------

_START_RE = re.compile(r"^/(?:tagteam:)?handoff\s+start\s+([a-z0-9][a-z0-9-]*)(\s+impl)?\s*$")


def parse_start_command(command: str | None) -> tuple[str, str] | None:
    """Narrow validator for cycle-init commands.

    Accepts exactly ``/handoff start <slug>`` (or ``/tagteam:handoff start
    <slug>``) and ``/handoff start <slug>
    impl`` (slug alphabet ``[a-z0-9-]``) → ``(slug, "plan"|"impl")``.
    Anything else → None (verified as an ordinary turn).
    """
    if not isinstance(command, str):
        return None
    m = _START_RE.match(command.strip())
    if not m:
        return None
    return m.group(1), ("impl" if m.group(2) else "plan")


IMPL_BOUNDARY_CLAUSE = """
IMPORTANT — plan-approved boundary. The command above starts the
IMPLEMENTATION review cycle for phase "{phase}". Before you run
`tagteam cycle init --type impl`, you must:
  1. Read the approved plan at docs/phases/{phase}.md and the plan cycle
     history (`tagteam cycle rounds --phase {phase} --type plan`).
  2. Implement the plan in full and run the project's verification
     (tests) until it passes.
  3. Only then initialize the impl cycle EXACTLY ONCE with a submission
     summarizing what was implemented. If an impl cycle for this phase
     already exists, do not create another — act on it instead.
""".strip()


INTERJECTIONS_HEADER = "=== ARBITER INTERJECTIONS (unconsumed) ==="


def render_interjections(notes: list[dict]) -> str:
    """Render the arbiter-note block for the prompt (empty string if none)."""
    if not notes:
        return ""
    lines = [INTERJECTIONS_HEADER,
             "The human arbiter left these instructions for this cycle. Treat",
             "them as authoritative. Some may already have been addressed in",
             "earlier rounds — verify before acting.", ""]
    for n in notes:
        target = n.get("target_role") or "next turn"
        lines.append(f"[{n.get('ts')}] {n.get('by') or 'arbiter'} (→ {target}): "
                     f"{n.get('note')}")
        if n.get("asked"):
            lines += ["  It answers what you said at the end of an earlier run of this turn, without recording it:",
                      *("  > " + ln for ln in str(n["asked"]).splitlines())]
    return "\n".join(lines) + "\n\n"


# --- Phase 47: reviewer context parity -------------------------------------
# A headless turn used to carry the process contract, the state and the round
# tail — and nothing about the project under review. The lead usually got away
# with it (its own CLI auto-loads the project context file); the reviewer
# often did not. These two blocks close that asymmetry.

PROJECT_CONTEXT_HEADER = "=== PROJECT CONTEXT"
CHANGE_SURFACE_HEADER = "=== CHANGE SURFACE"

#: Context file each provider's CLI already loads by itself from the project
#: root. Injecting that same file again would only duplicate tokens.
PROVIDER_AUTOLOADS = {"claude": "CLAUDE.md", "codex": "AGENTS.md"}

#: Preference order when choosing a context file to inject.
CONTEXT_FILENAMES = ("AGENTS.md", "CLAUDE.md")

#: Hard ceiling on injected project context. Real files reach 849 lines in the
#: wild; a headless turn should not pay that on every round.
PROJECT_CONTEXT_MAX_CHARS = 12000

#: Ceiling on listed change-surface paths before the list is summarised.
CHANGE_SURFACE_MAX_PATHS = 60

#: `git diff <baseline> -- <path>` prints nothing for such a file (Phase 103).
UNTRACKED_MARK = "  (new, not tracked: open it)"

# --- Phase 103: the review guide -------------------------------------------
# The checklist and the plan's text in the reviewer's prompt, as measured in
# Phase 102 (docs/research/2026-12-30-review-guide-measured/).

REVIEW_GUIDE_HEADER = "=== REVIEW GUIDE"

#: Limits in bytes, applied while reading. The prompt says when one cut a file.
REVIEW_PLAN_MAX_BYTES = 48_000
REVIEW_CHECKLIST_MAX_BYTES = 16_000


def select_context_file(project_root: str | Path, provider: str) -> Path | None:
    """Pick the project context file worth injecting for ``provider``.

    Prefers ``AGENTS.md``, falls back to ``CLAUDE.md``, and skips the file the
    provider's own CLI already auto-loads. Returns None when the only context
    present is one the provider reads for itself.
    """
    autoloaded = PROVIDER_AUTOLOADS.get(provider)
    root = Path(project_root)
    for name in CONTEXT_FILENAMES:
        if name == autoloaded:
            continue
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None


def read_project_context(project_root: str | Path,
                         provider: str) -> tuple[str, str] | None:
    """Read the injectable context file as ``(source_name, text)``.

    Returns None when there is nothing to inject or the file cannot be read —
    absent project context degrades a review, it must never fail the turn.
    """
    path = select_context_file(project_root, provider)
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        # Unreadable or not valid UTF-8: skip the block, never fail the turn.
        return None
    if not text:
        return None
    if len(text) > PROJECT_CONTEXT_MAX_CHARS:
        text = (text[:PROJECT_CONTEXT_MAX_CHARS].rstrip()
                + f"\n\n[truncated at {PROJECT_CONTEXT_MAX_CHARS} chars — read "
                  f"{path.name} in the repo for the rest]")
    return path.name, text


def render_project_context(context: tuple[str, str] | None) -> str:
    """Render the project-context block (empty string when there is none)."""
    if not context:
        return ""
    source, text = context
    return (f"{PROJECT_CONTEXT_HEADER} ({source}) ===\n"
            f"How this project works. Follow its conventions; it does not\n"
            f"override the handoff contract below.\n\n{text}\n\n")


def collect_change_surface(phase: str, cycle_type: str,
                           project_root: str | Path, *,
                           for_review: bool = False) -> dict | None:
    """Scope-diff for an impl cycle, or None when it does not apply.

    Reuses ``cycle.compute_scope_diff`` so the reviewer sees exactly the paths
    an impl-review audit attributes to this phase — pre-existing drift and
    tagteam's own bookkeeping artifacts already filtered out.

    Phase 103: ``for_review`` (the reviewer's turn only) also answers for a plan
    cycle, when something changed, and adds ``untracked``: the listed paths for
    which ``git diff`` prints nothing.
    """
    if for_review and phase:
        return _review_surface(phase, cycle_type, project_root)
    if cycle_type != "impl" or not phase:
        return None
    try:
        from tagteam.cycle import compute_scope_diff, ScopeDiffError
    except ImportError:
        return None
    try:
        return compute_scope_diff(phase, cycle_type, str(project_root))
    except ScopeDiffError:
        return None
    except Exception:
        # Scope-diff is an aid, never a precondition for taking a turn.
        return None


_GIT_ESCAPE = re.compile(rb"\\([0-7]{3}|.)", re.S)
_GIT_CHARS = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f", b"r": b"\r"}


def _git_z(root: str | Path, *args: str) -> list[bytes]:
    """The NUL-separated fields of a git command: real names, never quoted."""
    r = subprocess.run(["git", "-C", str(root), *args, "-z"], capture_output=True, timeout=5, check=True)
    return [x for x in r.stdout.split(b"\0") if x]


def _git_name(spelling: str) -> bytes:
    """The real name behind a path from `compute_scope_diff`. Git quotes a name
    with a backslash, a quote or (by default) a non-ASCII byte in it, and scope-diff
    keeps the escapes, with or without the quotes. An unquoted name never has a
    backslash, so undoing them is unambiguous."""
    if len(spelling) >= 2 and spelling[0] == spelling[-1] == '"':
        spelling = spelling[1:-1]
    return _GIT_ESCAPE.sub(lambda m: bytes([int(m[1], 8) & 255]) if len(m[1]) == 3 else _GIT_CHARS.get(m[1], m[1]),
                           spelling.encode("utf-8", "surrogateescape"))


def _shown_name(raw: bytes, spelling: str) -> str:
    """The real name, or git's own spelling when the real one would break the
    prompt: bytes that are not UTF-8, a line break or another control character."""
    try:
        name = raw.decode("utf-8")
    except UnicodeDecodeError:
        return spelling
    return name if name.isprintable() else spelling


def _review_surface(phase: str, cycle_type: str, project_root: str | Path) -> dict | None:
    plan = cycle_type == "plan"
    if plan:
        if not _plain_component(phase):
            return None
        try:
            from tagteam.cycle import compute_scope_diff
            scope = compute_scope_diff(phase, cycle_type, str(project_root))
        except Exception:
            return None
    else:
        scope = collect_change_surface(phase, cycle_type, project_root)
    if not scope:
        return None
    try:
        from tagteam.cycle import _is_tagteam_artifact
        new = {x[3:] for x in _git_z(project_root, "status", "--porcelain") if x.startswith(b"?? ")}
        # A commit undone in the working tree is still "committed since the
        # baseline", but its diff is empty: a plan lists only what really differs.
        differs = set(_git_z(project_root, "diff", "--name-only", scope["diff_base"])) if plan else set()
        names: dict[str, bool] = {}              # as shown -> untracked
        for p in scope.get("paths") or []:
            raw = _git_name(p)
            if plan and raw not in new and raw not in differs:
                continue
            shown = _shown_name(raw, p)
            if not _is_tagteam_artifact(shown):
                names[shown] = raw in new
        scope = {**scope, "paths": sorted(names), "untracked": sorted(n for n in names if names[n])}
    except Exception:
        return None if plan else scope
    # An empty list means "something is missing" for an implementation only.
    return scope if scope.get("paths") or not plan else None


def render_change_surface(scope: dict | None) -> str:
    """Render the change-surface block (empty string when unavailable)."""
    if not scope:
        return ""
    paths = scope.get("paths") or []
    base = scope.get("diff_base") or "(unknown)"
    if not paths:
        body = ("No files are attributable to this phase yet. If you expected\n"
                "changes, say so rather than reviewing an empty diff.")
    else:
        shown = paths[:CHANGE_SURFACE_MAX_PATHS]
        new = set(scope.get("untracked") or [])
        listing = "\n".join(f"  {p}{UNTRACKED_MARK if p in new else ''}" for p in shown)
        if len(paths) > len(shown):
            listing += f"\n  … and {len(paths) - len(shown)} more"
        body = (f"{len(paths)} file(s) changed since the baseline:\n{listing}\n\n"
                f"Read the diff yourself — do not rely on the lead's summary:\n"
                f"  git diff {base} -- <path>")
    return f"{CHANGE_SURFACE_HEADER} (baseline {base}) ===\n{body}\n\n"


def _plain_component(name: object) -> bool:
    """One ordinary path component, on any platform: safe to join to a folder."""
    return (isinstance(name, str) and name not in ("", ".", "..") and "\0" not in name
            and PureWindowsPath(name).name == name)


def _guide_text(root: Path, rel: str, limit: int) -> tuple[str | None, str]:
    """(text, "") or (None, why). "absent" is the one `why` that is no fault.
    Bounded, and never through a link (`safe_read`)."""
    from tagteam.safe_read import read_bounded
    try:
        r = read_bounded(root, rel, limit, truncate=True)
    except Exception as e:
        return None, f"{rel} unreadable ({e.__class__.__name__})"
    if r.state != "file":
        return None, r.state if r.state == "absent" else (r.detail or r.state)
    # final=False drops a character that the cut split.
    text = (codecs.getincrementaldecoder("utf-8")("replace").decode(r.data or b"", final=not r.truncated)
            .replace("\r\n", "\n").strip())
    if not text:
        return None, f"{rel} is blank"
    if r.truncated:
        text += (f"\n\n[cut: this shows the first {limit} of {r.size} bytes. Open {rel} and read the rest "
                 f"before you decide]")
    return text, ""


def collect_review_guide(phase: str, cycle_type: str, project_root: str | Path) -> dict:
    """Phase 103: what the reviewer is handed besides the diff.

    ``{"checklist": (source, text) | None, "plan": (source, text) | None,
    "notes": [why something was not used]}``. The project's own checklist wins;
    the package's stands in when it is absent or unusable. A failure costs its
    own block, never the turn.
    """
    guide: dict = {"checklist": None, "plan": None, "notes": []}
    if cycle_type not in ("plan", "impl"):
        return guide
    root = Path(project_root)
    name = "code_review.md" if cycle_type == "impl" else "plan_review.md"
    rel = f"docs/checklists/{name}"
    text, why = _guide_text(root, rel, REVIEW_CHECKLIST_MAX_BYTES)
    if text is None:
        if why != "absent":
            guide["notes"].append(f"{why}; using the package's checklist")
        rel = f"tagteam package: checklists/{name}"
        text, why = _guide_text(Path(__file__).parent / "data", f"checklists/{name}", REVIEW_CHECKLIST_MAX_BYTES)
        if text is None:
            guide["notes"].append(f"no checklist: the package's {name}: {why}")
    if text is not None:
        guide["checklist"] = (rel, text)
    if not _plain_component(phase):
        guide["notes"].append("no plan: the phase name is not a plain file name")
        return guide
    rel = f"docs/phases/{phase}.md"
    text, why = _guide_text(root, rel, REVIEW_PLAN_MAX_BYTES)
    if text is None:
        guide["notes"].append(f"no plan: {rel} is absent" if why == "absent" else f"no plan: {why}")
    else:
        guide["plan"] = (rel, text)
    return guide


def render_review_guide(guide: dict | None) -> str:
    """Render the guide's blocks (empty string when there is nothing)."""
    out = ""
    for key, title in (("checklist", "CHECKLIST"), ("plan", "PLAN")):
        part = (guide or {}).get(key)
        if part:
            out += f"{REVIEW_GUIDE_HEADER}: {title} ({part[0]}) ===\n{part[1]}\n\n"
    return out


def _standing_orders_block(state: dict, project_root: str | Path) -> str:
    """Phase 70: the STANDING ORDERS block ('' without explicit orders).
    A failure to read orders must never cost the turn."""
    try:
        from tagteam import orders as _orders
        return _orders.render_block(_orders.effective(state, project_root))
    except Exception:
        return ""


# Phase 99: a question that is only said reaches nobody; `tagteam review` can still show it.
ASK_CLAUSE = (
    "If you need a decision from the human, record it with NEED_HUMAN and put the\n"
    "whole question in it, with the options you see. A question that is only in\n"
    "your last message is not a recorded verdict.\n")


def compose_prompt(*, role: str, agent_name: str, project_root: str | Path,
                   state: dict, skill_text: str, tail_entries: list[dict],
                   tail_n: int, interjections: list[dict] | None = None,
                   project_context: tuple[str, str] | None = None,
                   change_surface: dict | None = None,
                   skill_source: str = "project",
                   orders_block: str = "",
                   review_guide: dict | None = None) -> str:
    """Build the bounded turn context sent on stdin."""
    command = state.get("command") or STANDARD_TURN_COMMAND
    start = parse_start_command(command)
    boundary = ""
    if start and start[1] == "impl":
        boundary = "\n" + IMPL_BOUNDARY_CLAUSE.format(phase=start[0]) + "\n"
    tail_text = "\n".join(json.dumps(e) for e in tail_entries) or "(no rounds yet)"
    inter = render_interjections(interjections or [])
    ctx = render_project_context(project_context)
    surface = render_change_surface(change_surface)
    return (
        f"You are the {role} ({agent_name}) in a tagteam handoff cycle for the\n"
        f"project at {project_root}. This is a headless turn: no human is\n"
        f"watching this terminal. Read the contract below, then act on your\n"
        f"turn exactly as it says, using --updated-by \"{agent_name}\". Make\n"
        f"exactly one cycle-writing call (tagteam cycle add / tagteam cycle\n"
        f"init). When it succeeds, stop.\n"
        f"{ASK_CLAUSE if role == 'reviewer' else ''}"
        f"{boundary}\n"
        f"{inter}"
        f"{orders_block}"
        f"{ctx}"
        f"{surface}"
        f"{render_review_guide(review_guide)}"
        f"=== COMMAND ===\n{command}\n\n"
        f"=== HANDOFF CONTRACT ({skill_source}) ===\n"
        f"{skill_text.rstrip()}\n\n"
        f"=== CURRENT STATE (handoff-state.json) ===\n"
        f"{json.dumps(state, indent=2)}\n\n"
        f"=== ROUND TAIL (last {tail_n}) ===\n{tail_text}\n"
    )


# ---------------------------------------------------------------------------
# Pause marker / inflight pointer / log housekeeping
# ---------------------------------------------------------------------------

def pause_path(project_root: str | Path) -> Path:
    return Path(project_root) / PAUSE_RELPATH


def read_pause(project_root: str | Path) -> dict | None:
    p = pause_path(project_root)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {"reason": "unreadable pause marker", "path": str(p)}


def _refuse_if_read_only() -> None:
    """Phase 50: runtime markers (pause / cancel / turn slots) are state a
    read-only helper must never touch — they are written outside the writer
    lock, so they carry their own check."""
    from tagteam import dualwrite
    dualwrite.refuse_if_read_only("runtime marker write refused")


def is_operator_pause(info: dict | None) -> bool:
    """Set by a person (`tagteam pause`, the cockpit), not by a turn that failed."""
    return bool(info) and info.get("source") == "cli"


def write_pause(project_root: str | Path, payload: dict) -> Path:
    """Phase 99: under the writer lock, with a `pause_id`. A turn's pause never replaces an
    operator's: it is added to that one as `previous`. A caller that has to know whether its own
    pause is the one in place passes a `pause_id` and compares."""
    _refuse_if_read_only()
    from tagteam.dualwrite import writer_lock
    p = pause_path(project_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(payload)
    payload.setdefault("ts", _now_iso())
    payload.setdefault("pause_id", secrets.token_hex(8))
    with writer_lock(project_root):
        prior = read_pause(project_root)
        if is_operator_pause(prior) and not is_operator_pause(payload):
            payload = {**prior, "previous": {k: payload.get(k) for k in PREVIOUS_PAUSE_KEYS if payload.get(k)}}
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(p)
    return p


def pause_age(info: dict | None) -> str:
    """Human age of a pause marker ("4d 15h", "12m", "just now"); "?" when
    the timestamp is missing or unparseable."""
    ts = (info or {}).get("ts")
    if not ts:
        return "?"
    try:
        start = datetime.fromisoformat(ts)
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        secs = int((datetime.now(timezone.utc) - start).total_seconds())
    except (TypeError, ValueError):
        return "?"
    secs = max(secs, 0)
    if secs < 60:
        return "just now"
    m, _ = divmod(secs, 60)
    hh, m = divmod(m, 60)
    d, hh = divmod(hh, 24)
    if d:
        return f"{d}d {hh}h"
    if hh:
        return f"{hh}h {m:02d}m"
    return f"{m}m"


def describe_pause(info: dict) -> str:
    """One line for logs and CLI notices: age, author, reason, and — when the
    marker remembers the state it was set on — that cycle, so a pause that
    has outlived its run reads as stale at a glance."""
    age = pause_age(info)
    when = age if age in ("just now", "?") else f"{age} ago"
    by = info.get("by") or info.get("source") or "?"
    who = f", by {by}" if by != "?" else ""
    head = f"PAUSED ({when}{who}): {info.get('reason') or '?'}"
    on = info.get("state") or {}
    if on.get("phase"):
        head += f" [set on {on.get('phase')}/{on.get('type')} r{on.get('round')}, status {on.get('status')}]"
    return head


def handoff_pause_notice(project_root: str | Path, next_agent: str | None = None) -> str | None:
    """The note a turn-handing write (`cycle init`, `cycle add`, `state set`)
    prints when dispatch is paused, or None. The lead's write path is the
    moment the pause matters and the one place the lead will see it."""
    info = read_pause(project_root)
    if info is None:
        return None
    who = next_agent or "the next agent"
    return (f"note: watcher dispatch is {describe_pause(info)}\n"
            f"      {who} will NOT be dispatched until `tagteam resume` "
            f"(or tell the arbiter, if the pause is theirs)")


def clear_pause(project_root: str | Path, expect: str | None = None) -> bool:
    """Remove the pause; with `expect`, only the one that carries that `pause_id`."""
    _refuse_if_read_only()
    from tagteam.dualwrite import writer_lock
    p = pause_path(project_root)
    if not p.exists():
        return False
    with writer_lock(project_root):
        if expect is not None and (read_pause(project_root) or {}).get("pause_id") != expect:
            return False
        try:
            p.unlink()
        except FileNotFoundError:
            return False
        return True


def cancel_path(project_root: str | Path) -> Path:
    return turns_dir(project_root) / CANCEL_NAME


def read_cancel(project_root: str | Path) -> dict | None:
    p = cancel_path(project_root)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {"stem": None, "unreadable": True}


def write_cancel(project_root: str | Path, payload: dict) -> Path:
    _refuse_if_read_only()
    p = cancel_path(project_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(payload)
    payload.setdefault("ts", _now_iso())
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return p


def clear_cancel(project_root: str | Path) -> bool:
    _refuse_if_read_only()
    p = cancel_path(project_root)
    if p.exists():
        p.unlink()
        return True
    return False


def turns_dir(project_root: str | Path) -> Path:
    return Path(project_root) / TURNS_RELDIR


def inflight_path(project_root: str | Path) -> Path:
    return turns_dir(project_root) / INFLIGHT_NAME


def read_inflight(project_root: str | Path) -> dict | None:
    p = inflight_path(project_root)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def load_inflight(project_root: str | Path) -> dict | None:
    """The marker for whoever DECIDES something about the slot. None only when
    there certainly is none. One that is there but cannot be read comes back
    as `{"unreadable": why}`, which holds the slot like an agent that cannot be
    verified; `read_inflight` (logs, tails) calls both of these None."""
    p = inflight_path(project_root)
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(m, dict):
            return m
        why = "it is not a record"
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        why = e.strerror or type(e).__name__
    except ValueError:
        why = "its content is damaged"
    try:
        stamp = p.lstat().st_mtime_ns
    except OSError:
        stamp = "?"
    return {"unreadable": why, "owner_token": f"unreadable-{stamp}"}


# ---------------------------------------------------------------------------
# Turn slot (Phase 37): ONE atomic owner of `.tagteam/turns/inflight.json`
# ---------------------------------------------------------------------------
#
# Every spawner of an agent process for this project — the headless engine's
# cycle turns, the briefer, and lead conversation turns — claims the slot
# before spawning and releases it after. The claim is decided under the
# project's cross-process writer lock (held only for the claim itself),
# so two spawners can never overwrite each other's marker; a release only
# unlinks a marker that still carries the releaser's own owner token.
#
# Recovery FAILS CLOSED, and asks about TWO processes (Phase 98): the owner
# (the runner recorded as `watcher_pid`) and the agent it started (`pid`),
# which outlives a runner that is killed or whose terminal is closed. The slot
# is free only when the owner is definitively gone, or wrote `abandoned`, AND
# the agent is gone or was never started. Anything unverifiable is BUSY, and
# `tagteam cancel-turn` is the human's tool.

SLOT_KIND_CYCLE = "cycle"
SLOT_KIND_CONVERSATION = "conversation"
SLOT_KIND_BRIEFER = "briefer"
SLOT_KIND_GATE = "gate"          # Phase 38: gatekeeper pre-checks
SLOT_KIND_PANEL = "panel"        # Phase 39: reviewer panel (lens turns)


class SlotBusy(Exception):
    """The slot is held by a live (or unverifiable) owner."""

    def __init__(self, marker: dict, reason: str):
        super().__init__(reason)
        self.marker = marker
        self.reason = reason


@dataclass
class SlotClaim:
    token: str
    marker: dict
    path: Path
    root: Path
    recovered_from: dict | None = None   # a stale marker that was replaced
    # Phase 98: an agent was started (or may have been) and is not known to have
    # ended. Releasing such a claim keeps the marker.
    unsettled: bool = False


def _recorded_process(marker: dict, pid_key: str, ident_key: str, start_key: str) -> str:
    """dead | same | other | unknown for a process a marker names. `start_key`
    (`procs.start_id`) decides. A marker with only the older `ident_key` can
    confirm a process but never rule it out: nobody knows under which time
    zone and language that text was read."""
    pid = marker.get(pid_key)
    alive = procs.probe(pid)
    if alive == procs.DEAD:
        return "dead"
    if alive != procs.ALIVE:
        return "unknown"
    same = procs.same_process(marker.get(start_key), procs.start_id(pid))
    if same is None:
        rec = marker.get(ident_key)
        return "same" if isinstance(rec, str) and rec and procs.identity(pid) == rec else "unknown"
    return "same" if same else "other"


def slot_owner_gone(marker: dict) -> tuple[bool, str]:
    """(gone, reason). Definitive only: dead pid, or a recorded start that
    differs from the live pid's. Anything unverifiable → not gone."""
    rpid = marker.get("watcher_pid")
    if not isinstance(rpid, int) or rpid <= 0:
        return False, "legacy marker without a runner pid (fail closed)"
    got = _recorded_process(marker, "watcher_pid", "watcher_ident", "watcher_start")
    if got == "dead":
        return True, f"owner pid {rpid} is dead"
    if got == "other":
        return True, f"owner pid {rpid} identity mismatch (the pid belongs to another process now)"
    if got == "same":
        return False, f"owner pid {rpid} alive"
    old = "" if marker.get("watcher_start") else "legacy marker: "
    return False, f"{old}owner pid {rpid} could not be verified (fail closed)"


def slot_owner_confirmed(marker: dict) -> bool:
    """The recorded runner is certainly alive and has not given the turn up."""
    return (marker.get("abandoned") is not True
            and _recorded_process(marker, "watcher_pid", "watcher_ident", "watcher_start") == "same")


AGENT_NONE, AGENT_GONE, AGENT_ALIVE, AGENT_UNKNOWN = "none", "gone", "alive", "unknown"


def slot_agent_state(marker: dict) -> tuple[str, str]:
    """(none | gone | alive | unknown, reason) for the agent a marker records."""
    if marker.get("unreadable"):
        return AGENT_UNKNOWN, f"the record of the current turn cannot be read ({marker['unreadable']})"
    if marker.get("kind") == SLOT_KIND_GATE:
        return AGENT_NONE, "a pre-check starts no agent"
    pid = marker.get("pid")
    if pid is None:
        if marker.get("spawning"):
            return AGENT_UNKNOWN, "an agent was being started and its pid was never recorded"
        return AGENT_NONE, "no agent was started"
    got = _recorded_process(marker, "pid", "child_ident", "child_start")
    if got in ("dead", "other"):
        return AGENT_GONE, f"agent pid {pid} is gone"
    if got == "same":
        return AGENT_ALIVE, f"agent pid {pid} is still working"
    return AGENT_UNKNOWN, f"agent pid {pid} may still be working (it could not be verified)"


def slot_hold(marker: dict) -> tuple[bool, str, str | None]:
    """(held, reason, orphan): the ONE rule for whether a marker holds the
    slot. `orphan` is `alive` or `unknown` when an agent may hold the turn
    without a runner: the runner is gone, or cannot be verified. It is None
    under a runner that is certainly there."""
    if marker.get("unreadable"):
        return True, (f"{slot_agent_state(marker)[1]}, so an agent may still be working; "
                      "`tagteam cancel-turn` says how to clear it"), AGENT_UNKNOWN
    gone, why = slot_owner_gone(marker)
    if marker.get("abandoned") is True:
        gone, why = True, "the runner gave this turn up"
    if not gone and slot_owner_confirmed(marker):
        return True, why, None
    agent, awhy = slot_agent_state(marker)
    if agent in (AGENT_NONE, AGENT_GONE):
        return not gone, why, None
    if not gone:
        return True, f"{why}, and {awhy}; `tagteam cancel-turn` says what to do", agent
    then = ("the turn goes on when it ends; to stop it: `tagteam cancel-turn`" if agent == AGENT_ALIVE
            else "`tagteam cancel-turn` says how to clear it")
    return True, f"{why}, but {awhy}; {then}", agent


def slot_status(project_root: str | Path) -> dict:
    """{'held': bool, 'marker': dict|None, 'reason': str, 'orphan': str|None}
    A read-only view with the same recovery rule the claim uses."""
    m = load_inflight(project_root)
    if m is None:
        return {"held": False, "marker": None, "reason": "free", "orphan": None}
    held, why, orphan = slot_hold(m)
    return {"held": held, "marker": m, "reason": why, "orphan": orphan}


# Phase 80: the marker is PUBLISHED atomically. Readers (`read_inflight`) take
# no lock, and `Path.write_text` truncates before it writes, so a reader that
# landed in between saw an empty file and reported a held slot as free.
_REPLACE_ATTEMPTS = 5          # Windows only: `os.replace` over a file a reader has open
_REPLACE_RETRY_S = 0.02
_REPLACE_RETRIES_APPLY = os.name == "nt"


def _replace_marker(tmp: Path, path: Path) -> None:
    """`os.replace(tmp, path)`. On Windows a reader holding `path` open makes
    it raise PermissionError, so that one error is retried a few times over a
    short, bounded interval; exhaustion and every other error propagate."""
    attempts = _REPLACE_ATTEMPTS if _REPLACE_RETRIES_APPLY else 1
    for i in range(attempts):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(_REPLACE_RETRY_S)


def _write_marker(path: Path, marker: dict) -> None:
    """Write the whole marker beside `path`, then move it into place: a reader
    sees the complete previous marker or the complete new one. On any failure
    the previous marker is untouched and the temporary file is removed.
    Callers are serialized (the turn slot by the writer lock, the watcher's
    pidfile by the one-watcher lock); the unique name only keeps a leftover
    from a killed process from being reused."""
    import secrets
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(marker, indent=2), encoding="utf-8")
        _replace_marker(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def claim_turn_slot(project_root: str | Path, *, kind: str, role: str,
                    fields: dict) -> SlotClaim:
    """Atomically claim the slot; raise SlotBusy if held. `fields` are the
    marker fields (existing contract: stem, phase, type, round, agent,
    provider, log_path, events_path, started_at, pid, child_ident,
    watcher_pid, watcher_ident, …). Adds kind + owner_token."""
    _refuse_if_read_only()
    import secrets
    from tagteam.dualwrite import writer_lock
    root = Path(project_root)
    path = inflight_path(root)
    marker = {"child_start": None, "spawning": False, "watcher_start": procs.start_id(fields.get("watcher_pid")),
              **fields}
    with writer_lock(root):
        cur = load_inflight(root)
        recovered = None
        if cur is not None:
            held, why, _ = slot_hold(cur)
            if held:
                raise SlotBusy(cur, why)
            recovered = cur
        token = secrets.token_hex(8)
        marker["kind"] = kind
        marker["role"] = role
        marker["owner_token"] = token
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_marker(path, marker)
        return SlotClaim(token=token, marker=marker, path=path, root=root, recovered_from=recovered)


def update_turn_slot(claim: SlotClaim, **fields) -> bool:
    """Rewrite our marker with new fields (e.g. pid/child_ident after spawn).
    Returns False (and writes nothing) if the marker is no longer ours."""
    _refuse_if_read_only()
    from tagteam.dualwrite import writer_lock
    root = claim.root
    with writer_lock(root):
        cur = read_inflight(root)
        if cur is None or cur.get("owner_token") != claim.token:
            return False
        claim.marker.update(fields)
        try:
            _write_marker(claim.path, claim.marker)
        except OSError:
            return False
        return True


def agent_starting(claim: SlotClaim) -> None:
    """Record, just before a process is started, that an agent may exist from
    here on (`run_process(before_spawn=…)`). Without that record a runner
    killed before it could write the pid would leave a slot that looks free."""
    if not update_turn_slot(claim, pid=None, child_ident=None, child_start=None, spawning=True):
        raise SpawnError("the turn slot could not be updated before the start")
    claim.unsettled = True


def agent_started(claim: SlotClaim, pid: int, **fields) -> bool:
    return update_turn_slot(claim, pid=pid, child_ident=procs.identity(pid), child_start=procs.start_id(pid),
                            spawning=False, **fields)


def agent_settled(claim: SlotClaim) -> None:
    """The agent was reaped, or never started (`run_process(on_settled=…)`)."""
    claim.unsettled = False


def release_turn_slot(claim: SlotClaim) -> bool:
    """Unlink the marker only if it still carries our owner token. While the
    claim's agent is not known to have ended the marker stays, marked
    `abandoned`: a runner that lives on (`serve`) would otherwise either free
    the slot under a living agent or hold it for good."""
    _refuse_if_read_only()
    from tagteam.dualwrite import writer_lock
    root = claim.root
    with writer_lock(root):
        cur = read_inflight(root)
        if cur is None:
            return False
        if cur.get("owner_token") != claim.token:
            return False
        if claim.unsettled:
            try:
                _write_marker(claim.path, {**claim.marker, "abandoned": True})
            except OSError:
                pass
            return False
        try:
            claim.path.unlink()
        except OSError:
            return False
        return True


def prune_turn_logs(project_root: str | Path, keep: int = KEEP_TURN_LOGS) -> int:
    """Keep the newest ``keep`` turn stems; delete older .log/.events.jsonl."""
    d = turns_dir(project_root)
    if not d.exists():
        return 0
    stems: dict[str, float] = {}
    for f in d.iterdir():
        if f.name == INFLIGHT_NAME or not f.is_file():
            continue
        stem = f.name
        for suffix in (".events.jsonl", ".log"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        try:
            stems[stem] = max(stems.get(stem, 0.0), f.stat().st_mtime)
        except OSError:
            continue
    ordered = sorted(stems.items(), key=lambda kv: kv[1], reverse=True)
    removed = 0
    for stem, _ in ordered[keep:]:
        for suffix in (".events.jsonl", ".log"):
            f = d / f"{stem}{suffix}"
            if f.exists():
                try:
                    f.unlink(); removed += 1
                except OSError:
                    pass
    return removed


# ---------------------------------------------------------------------------
# Process runner
# ---------------------------------------------------------------------------

def kill_pid_tree(pid: int) -> bool:
    """Kill a spawned turn's process tree by pid (used by `cancel-turn`)."""
    return procs.kill_tree(pid)


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the child and everything it spawned."""
    try:
        procs.kill_tree(proc.pid)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


@dataclass
class RunOutput:
    exit_code: int | None
    timed_out: bool
    duration_ms: int
    interrupted: bool = False


def run_process(argv: list[str], prompt: str, cwd: str | Path, *,
                events_path: Path, log_path: Path, provider: str,
                timeout_s: float, on_line: Callable[[str], None] | None = None,
                on_spawn: Callable[[int], None] | None = None,
                env: dict | None = None,
                before_spawn: Callable[[], None] | None = None,
                on_settled: Callable[[], None] | None = None) -> RunOutput:
    """Spawn ``argv`` with ``prompt`` on stdin; stream stdout (structured)
    to ``events_path`` and rendered stdout + ``[stderr]`` lines to
    ``log_path``, both flushed per line. ``on_spawn(pid)`` is called right
    after a successful Popen. Raises ``SpawnError`` if the child cannot
    be started. Kills the process tree on timeout or KeyboardInterrupt
    (the latter is re-raised).

    Phase 98: `before_spawn()` runs just before the start, `on_settled()` once
    it is certain that no agent of this call is left (it never started, or it
    was reaped). An interrupt at ANY moment in between kills the tree; where
    that cannot be confirmed, or the interrupt hit inside `Popen` and there is
    no process to name, `on_settled` is not called."""
    events_path.parent.mkdir(parents=True, exist_ok=True)
    popen_kwargs: dict = dict(
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(cwd), env=env,
    )
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    started = time.monotonic()
    log_lock = threading.Lock()
    with open(events_path, "ab") as ev_f, open(log_path, "ab") as log_f:
        def write_log(text: str) -> None:
            data = (text.rstrip("\n") + "\n").encode("utf-8", "replace")
            with log_lock:
                log_f.write(data); log_f.flush()
            if on_line:
                try:
                    on_line(text)
                except Exception:
                    pass

        write_log(f"[tagteam] {_now_iso()} spawning: {' '.join(argv)}")

        def settled() -> None:
            if on_settled:
                on_settled()

        if before_spawn:
            before_spawn()
        proc = None
        threads: list[threading.Thread] = []
        timed_out = False
        interrupted = False
        try:
            try:
                proc = subprocess.Popen(argv, **popen_kwargs)
            except Exception as e:          # nothing was started; an interrupt here is NOT that
                settled()
                if not isinstance(e, OSError):
                    raise
                write_log(f"[tagteam] spawn failed: {type(e).__name__}: {e}")
                raise SpawnError(f"{type(e).__name__}: {e}") from e
            write_log(f"[tagteam] spawned pid {proc.pid}")
            if on_spawn:
                try:
                    on_spawn(proc.pid)
                except Exception:
                    pass

            def feed_stdin():
                try:
                    proc.stdin.write(prompt.encode("utf-8"))
                    proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass

            def read_stdout():
                for raw in iter(proc.stdout.readline, b""):
                    ev_f.write(raw if raw.endswith(b"\n") else raw + b"\n")
                    ev_f.flush()
                    text = raw.decode("utf-8", "replace")
                    rendered = render_event(provider, text)
                    if rendered:
                        write_log(rendered)

            def read_stderr():
                for raw in iter(proc.stderr.readline, b""):
                    text = raw.decode("utf-8", "replace").rstrip("\n")
                    if text.strip():
                        write_log(f"[stderr] {text}")

            threads = [threading.Thread(target=fn, daemon=True)
                       for fn in (feed_stdin, read_stdout, read_stderr)]
            for t in threads:
                t.start()
            try:
                proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                write_log(f"[tagteam] turn timeout after {timeout_s:.0f}s — killing process tree")
                _kill_tree(proc)
        except KeyboardInterrupt:
            interrupted = True
            if proc is not None:
                _kill_tree(proc)
                write_log("[tagteam] interrupted (Ctrl-C); killed process tree")
            raise
        except BaseException:
            interrupted = True
            if proc is not None:
                _kill_tree(proc)
            raise
        finally:
            if proc is not None and proc.poll() is not None:
                settled()
            for t in threads:
                if t.ident is not None:
                    t.join(timeout=5)
            duration_ms = int((time.monotonic() - started) * 1000)
            if not interrupted:
                write_log(f"[tagteam] exit code {proc.returncode} "
                          f"after {duration_ms} ms"
                          + (" (timeout)" if timed_out else ""))
        return RunOutput(exit_code=proc.returncode, timed_out=timed_out,
                         duration_ms=duration_ms)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

@dataclass
class TurnIdentity:
    phase: str
    type: str
    round: int
    role: str
    seq: int
    command: str
    target_phase: str
    target_type: str
    target_round: int
    is_start: bool
    target_existed: bool
    pre_entries: int


def _read_entries(project_root: str, phase: str, cycle_type: str) -> list[dict]:
    from tagteam.cycle import read_rounds
    try:
        return read_rounds(phase, cycle_type, str(project_root)) or []
    except Exception:
        return []


def _read_status(project_root: str, phase: str, cycle_type: str) -> dict | None:
    from tagteam.cycle import read_status
    try:
        return read_status(phase, cycle_type, str(project_root))
    except Exception:
        return None


MAX_PROMPT_BUILDS = 3


class _NotStarted(Exception):
    """The last check before the start said no. `rebuild`: only the prompt is out of date."""

    def __init__(self, why: str, rebuild: bool = False):
        super().__init__(why)
        self.rebuild = rebuild


def _entry_count(project_root: str | Path, ident: "TurnIdentity") -> int:
    return len(_read_entries(str(project_root), ident.target_phase, ident.target_type)) if ident.target_phase else 0


def snapshot_identity(project_root: str | Path, state: dict) -> TurnIdentity:
    """Capture the owed turn's identity and derive the verification target."""
    root = str(project_root)
    phase = str(state.get("phase") or "")
    ctype = str(state.get("type") or "plan")
    rnd = int(state.get("round") or 0)
    role = str(state.get("turn") or "")
    command = state.get("command") or STANDARD_TURN_COMMAND
    start = parse_start_command(command)
    if start:
        tphase, ttype = start
        status = _read_status(root, tphase, ttype)
        existed = status is not None
        pre = len(_read_entries(root, tphase, ttype)) if existed else 0
        # New cycles start at round 1; if the cycle already exists the
        # lead is expected to add the next round to it.
        tround = 1 if not existed else int((status or {}).get("round") or 0) + 1
        return TurnIdentity(phase, ctype, rnd, role, int(state.get("seq") or 0),
                            command, tphase, ttype, tround, True, existed, pre)
    pre = len(_read_entries(root, phase, ctype))
    # Round semantics (see cycle.add_round / SKILL.md): a reviewer acts on
    # the round the lead just submitted (state.round == N); a lead owed a
    # turn after REQUEST_CHANGES submits the *next* round (N+1).
    tround = rnd + 1 if role == "lead" else rnd
    return TurnIdentity(phase, ctype, rnd, role, int(state.get("seq") or 0),
                        command, phase, ctype, tround, False, True, pre)


def verify_transition(project_root: str | Path, ident: TurnIdentity,
                      agent_name: str) -> tuple[bool, str]:
    """Did the expected cycle transition happen? Returns (ok, reason)."""
    from tagteam.state import read_state
    root = str(project_root)
    entries = _read_entries(root, ident.target_phase, ident.target_type)
    new = entries[ident.pre_entries:]
    expected_role = "lead" if ident.is_start else ident.role
    allowed = _LEAD_ACTIONS if expected_role == "lead" else _REVIEWER_ACTIONS
    if ident.is_start and not ident.target_existed and _read_status(
            root, ident.target_phase, ident.target_type) is None:
        return False, (f"expected new cycle {ident.target_phase}_{ident.target_type} "
                       f"was not created")
    match = None
    for e in new:
        if (e.get("role") == expected_role
                and int(e.get("round") or -1) == ident.target_round
                and e.get("action") in allowed):
            match = e
            break
    if match is None:
        seen = [f"{e.get('role')}:{e.get('action')}@r{e.get('round')}" for e in new]
        return False, (
            f"no {expected_role} entry with action in {sorted(allowed)} at round "
            f"{ident.target_round} for {ident.target_phase}_{ident.target_type} "
            f"(new entries: {seen or 'none'})")
    # Per-cycle status must correspond to the matched action (plan
    # "Outcome verification" §2): a matching entry plus stale/corrupt
    # cycle status is NOT ok.
    status = _read_status(root, ident.target_phase, ident.target_type) or {}
    action = match.get("action")
    expected_status: set[tuple[str, str | None]]
    if action == "SUBMIT_FOR_REVIEW":
        expected_status = {("in-progress", "reviewer")}
    elif action == "APPROVE":
        expected_status = {("approved", None)}
    elif action == "REQUEST_CHANGES":
        # auto-escalation on stale rounds turns REQUEST_CHANGES into escalated
        expected_status = {("in-progress", "lead"), ("escalated", "human")}
    elif action == "ESCALATE":
        expected_status = {("escalated", "human")}
    elif action == "NEED_HUMAN":
        expected_status = {("needs-human", "human")}
    else:  # pragma: no cover - guarded by allowed sets above
        expected_status = set()
    got = (status.get("state"), status.get("ready_for"))
    if got not in expected_status:
        return False, (f"cycle entry present but cycle status is "
                       f"state={got[0]!r} ready_for={got[1]!r}; expected one of "
                       f"{sorted(expected_status)} after {action}")
    if int(status.get("round") or -1) != ident.target_round:
        return False, (f"cycle entry present but cycle status round="
                       f"{status.get('round')!r} != {ident.target_round}")

    state = read_state(root) or {}
    problems = []
    if str(state.get("phase") or "") != ident.target_phase:
        problems.append(f"state.phase={state.get('phase')!r} != {ident.target_phase!r}")
    if str(state.get("type") or "") != ident.target_type:
        problems.append(f"state.type={state.get('type')!r} != {ident.target_type!r}")
    if int(state.get("round") or -1) != ident.target_round:
        problems.append(f"state.round={state.get('round')!r} != {ident.target_round}")
    if int(state.get("seq") or 0) <= ident.seq:
        problems.append("state.seq did not advance")
    if agent_name and (state.get("updated_by") or "") != agent_name:
        problems.append(f"state.updated_by={state.get('updated_by')!r} != {agent_name!r}")
    if problems:
        return False, "cycle entry present but state mismatch: " + "; ".join(problems)
    return True, f"{expected_role} {match.get('action')} at round {ident.target_round}"


# ---------------------------------------------------------------------------
# Engine (used by the watcher)
# ---------------------------------------------------------------------------

@dataclass
class TurnResult:
    outcome: str
    reason: str
    exit_code: int | None
    duration_ms: int
    stem: str
    log_path: str
    events_path: str
    usage: dict | None = None
    usage_row_id: int | None = None
    pause_id: str | None = None      # Phase 99: of the pause this failure wrote
    entries_seen: int = 0            # Phase 99: round entries the prompt was built from


@dataclass
class RoleSpec:
    role: str
    agent_name: str
    provider: str
    executable: str
    argv: list[str]
    timeout_s: float | None = None   # per-role override (headless.timeout_minutes)


class HeadlessEngine:
    """Owns per-role adapters/argv and runs owed turns for the watcher."""

    def __init__(self, project_root: str | Path, config: dict | None, *,
                 lead_name: str, reviewer_name: str,
                 timeout_minutes: int = DEFAULT_TURN_TIMEOUT_MINUTES,
                 tail_rounds: int = DEFAULT_TAIL_ROUNDS,
                 confirm: bool = False,
                 log: Callable[[str], None] | None = None,
                 notify: Callable[[str, str], None] | None = None,
                 skill_path: Path | None = None,
                 retries: int = 0):
        self.project_root = str(Path(project_root).resolve())
        self.retries = max(0, int(retries))
        self.config = config or {}
        self.names = {"lead": lead_name, "reviewer": reviewer_name}
        self.timeout_s = float(timeout_minutes) * 60.0
        self.tail_n = int(tail_rounds)
        self.confirm = confirm
        self.slot_busy: dict | None = None   # Phase 37: last SlotBusy seen by run_owed_turn
        self._log = log or (lambda m: print(m, flush=True))
        self._notify = notify or (lambda t, m: None)
        self.skill_path, self.skill_source = resolve_skill_path(self.project_root, skill_path)
        self.roles: dict[str, RoleSpec] = {}
        self._last_pause_log = 0.0
        # Phase 99, set by `tagteam review`; a watcher leaves them alone.
        self.required_note: int | None = None   # the interjection this turn exists to deliver
        self.strict_notes = False            # do not start when the arbiter's notes cannot be read
        self.keep_question = False           # keep what a reviewer said instead of recording a verdict
        self.marker_fields: dict = {}
        self.not_started: str | None = None  # why run_owed_turn returned None

    # -- startup -----------------------------------------------------------

    def validate(self, roles: tuple[str, ...] = ("lead", "reviewer")) -> list[str]:
        """Resolve executables + build argv for `roles`. Returns errors."""
        errors: list[str] = []
        # Strict config validation first: a headless block that fails
        # `validate_config` (non-list args, unknown provider, unknown
        # keys, bad executable type) must stop startup, never be coerced.
        for e in validate_config(self.config):
            errors.append(f"tagteam.yaml: {e}")
        if errors:
            return errors  # config errors are fatal; don't build roles on top
        for role in roles:
            spec = get_headless_spec(self.config, role)
            provider = spec["provider"]
            if provider not in ADAPTERS:
                if provider is None:
                    errors.append(
                        f"agents.{role}: cannot determine headless provider "
                        f"(set agents.{role}.headless.provider to one of "
                        f"{', '.join(HEADLESS_PROVIDERS)})")
                else:
                    errors.append(
                        f"agents.{role}: unknown headless provider {provider!r} "
                        f"(must be one of {', '.join(HEADLESS_PROVIDERS)})")
                continue
            adapter = ADAPTERS[provider]
            try:
                exe = resolve_executable(provider, spec["executable"])
                argv = build_argv(adapter, exe, spec["args"], self.project_root)
            except HeadlessConfigError as e:
                errors.append(f"agents.{role}: {e}")
                continue
            tmo = spec.get("timeout_minutes")
            self.roles[role] = RoleSpec(role, self.names[role], provider, exe, argv,
                                        timeout_s=(float(tmo) * 60.0) if tmo else None)
        if not self.skill_path.exists():
            errors.append(f"handoff skill contract not found at {self.skill_path} "
                          f"({self.skill_source})")
        return errors

    # -- pause -------------------------------------------------------------

    def paused(self) -> dict | None:
        return read_pause(self.project_root)

    def log_paused(self, force: bool = False) -> None:
        info = self.paused()
        if not info:
            return
        now = time.monotonic()
        if force or now - self._last_pause_log > 60:
            self._last_pause_log = now
            self._log(f"!! headless PAUSED: {info.get('reason')}")
            self._log(f"   turn log: {info.get('log_path')}")
            self._log(f"   resume: inspect the log, fix the tree/state if needed, "
                      f"then delete {pause_path(self.project_root)}")

    # -- turn --------------------------------------------------------------

    def run_owed_turn(self, state: dict, commit: Callable[[], dict] | None = None) -> TurnResult | None:
        """Spawn the owed agent for a ``ready`` state. Returns None if the
        engine is paused, the role is unknown, or the turn slot is held by
        another live turn (``self.slot_busy`` is then set; already logged).

        With ``retries > 0`` a failed attempt is re-run only under the
        deterministic at-least-once rule (Phase 32): outcome in
        {spawn_failed, nonzero_exit, timeout} AND the repo fingerprint AND
        the handoff fingerprint are unchanged since before the attempt.
        ``no_round``/``cancelled``, any handoff transition, any tree change,
        or an UNSUPPORTED fingerprint → pause immediately.

        Phase 99: `commit` is called under the writer lock while the slot is
        held and before the prompt is built. It checks what the caller cares
        about (pause included), may change the state, and returns the state to
        run. Whatever it raises releases the slot and propagates.
        """
        self.not_started = None
        from tagteam.participants import check_participants, ParticipantMismatch
        try:
            fresh = check_participants(self.project_root)
            if fresh is not None and fresh.get("agents") != self.config.get("agents"):
                raise ParticipantMismatch("Agent configuration changed; restart the headless watcher before dispatch.")
        except ParticipantMismatch as exc:
            self._log(f"   REFUSED: {exc}")
            self.not_started = str(exc)
            return None
        if commit is None and self.paused():
            self.log_paused(force=True)
            self.not_started = "dispatch is paused"
            return None
        role = state.get("turn")
        spec = self.roles.get(role)
        if spec is None:
            self._log(f"   headless: no adapter for role {role!r}; skipping")
            return None

        from tagteam import fingerprint as fpm
        prune_turn_logs(self.project_root)
        ident = snapshot_identity(self.project_root, state)

        attempts = self.retries + 1
        result: TurnResult | None = None
        for attempt in range(attempts):
            repo_pre = fpm.repo_fingerprint(self.project_root) if self.retries else None
            handoff_pre = (fpm.handoff_fingerprint(self.project_root, ident.target_phase,
                                                   ident.target_type)
                           if self.retries else None)
            result = self._run_attempt(state, ident, spec, attempt, commit)
            if result is None:          # confirm declined
                return None
            if result.outcome == OUTCOME_OK:
                return result
            if attempt + 1 >= attempts:
                break
            # --- retry gate -------------------------------------------------
            retryable = result.outcome in (OUTCOME_SPAWN_FAILED, OUTCOME_NONZERO,
                                           OUTCOME_TIMEOUT)
            handoff_post = fpm.handoff_fingerprint(self.project_root, ident.target_phase,
                                                   ident.target_type)
            repo_post = fpm.repo_fingerprint(self.project_root)
            handoff_ok = handoff_post == handoff_pre
            if repo_pre is None and repo_post is None:
                repo_ok = result.outcome == OUTCOME_SPAWN_FAILED   # non-git: nothing ran
                repo_why = "not a git repo"
            elif fpm.UNSUPPORTED in (repo_pre, repo_post):
                repo_ok = False
                repo_why = "repo fingerprint UNSUPPORTED (git failure / unmerged index / parse error)"
            else:
                repo_ok = repo_post == repo_pre
                repo_why = "repo fingerprint unchanged" if repo_ok else "worktree changed"
            if retryable and handoff_ok and repo_ok:
                self._log(f"   headless: retry {attempt + 1}/{self.retries} "
                          f"({result.outcome}; {repo_why}; handoff fingerprint unchanged)")
                with open(result.log_path, "ab") as f:
                    f.write((f"[tagteam] retry {attempt + 1}/{self.retries} — "
                             f"repo + handoff fingerprints unchanged\n").encode())
                # the failed attempt already wrote its usage row; clear its
                # pause marker so the retry can proceed. An operator's stays.
                if result.pause_id and clear_pause(self.project_root, expect=result.pause_id):
                    continue
                self._log("   headless: not retrying: dispatch was paused meanwhile")
                break
            why = []
            if not retryable:
                why.append(f"{result.outcome} is never retried")
            if not handoff_ok:
                why.append("handoff state changed (never retry after a transition)")
            if not repo_ok:
                why.append(repo_why)
            self._log(f"   headless: not retrying — {'; '.join(why)}")
            break
        return result

    def _no_longer_owed(self, state: dict) -> str | None:
        """Phase 98: asked while HOLDING the slot. An agent whose runner died
        can record its entry after the watcher read the state, and a pause can
        arrive while the claim waits for the lock. A pause leaves `seq` alone,
        so the turn stays owed (`slot_busy` is what the watcher retries on)."""
        from tagteam.state import read_state
        if self.paused():
            self.slot_busy = {"marker": {}, "reason": "dispatch was paused"}
            return "dispatch was paused meanwhile; the turn stays owed"
        now = read_state(self.project_root) or {}
        moved = [k for k in ("seq", "turn", "phase", "type", "round", "status") if now.get(k) != state.get(k)]
        return f"the turn has moved on meanwhile ({', '.join(moved)})" if moved else None

    def _run_attempt(self, state: dict, ident: TurnIdentity, spec: RoleSpec,
                     attempt: int, commit: Callable[[], dict] | None = None) -> TurnResult | None:
        role = spec.role
        stem = (f"{ident.phase or 'nophase'}_{ident.type}_r{ident.round}"
                f"_{role}_{_stamp()}_{secrets.token_hex(3)}" + (f"_a{attempt + 1}" if attempt else ""))
        d = turns_dir(self.project_root)
        d.mkdir(parents=True, exist_ok=True)
        log_path = d / f"{stem}.log"
        events_path = d / f"{stem}.events.jsonl"

        if self.confirm:            # before the claim: waiting for a key must not hold the slot
            try:
                input(f"   Press Enter to spawn {spec.provider} for "
                      f"{spec.agent_name} ({role})...")
            except EOFError:
                self.not_started = "not confirmed"
                return None

        started_at = _now_iso()
        watcher_pid = os.getpid()
        inflight = {
            "phase": ident.phase, "type": ident.type, "round": ident.round,
            "role": role, "agent": spec.agent_name, "provider": spec.provider,
            "stem": stem, "log_path": str(log_path),
            "events_path": str(events_path), "started_at": started_at,
            "pid": None, "watcher_pid": watcher_pid,
            "watcher_ident": procs.identity(watcher_pid), "child_ident": None,
            "attempt": attempt + 1, "interjection_ids": [], **self.marker_fields,
        }
        # Phase 37: the slot is claimed atomically; a live conversation or
        # briefer turn makes this tick a no-op (the watcher retries once the
        # slot frees), never a duplicate spawn or a clobbered marker.
        try:
            claim = claim_turn_slot(self.project_root, kind=SLOT_KIND_CYCLE, role=role,
                                    fields=inflight)
        except SlotBusy as busy:
            self.slot_busy = {"marker": busy.marker, "reason": busy.reason}
            self._log(f"   headless: turn slot busy — {busy.reason} "
                      f"(kind={busy.marker.get('kind', 'cycle')}, stem="
                      f"{busy.marker.get('stem')!r}); will retry when it frees")
            self.not_started = f"the turn slot is held: {busy.reason}"
            return None
        self.slot_busy = None
        # Phase 99: from here until the agent is about to start, whatever goes
        # wrong frees the slot.
        try:
            if commit is not None:
                from tagteam.dualwrite import writer_lock
                with writer_lock(self.project_root):
                    state = commit()
                ident = snapshot_identity(self.project_root, state)
            changed = self._no_longer_owed(state)
            if not changed:
                prompt, notes, seen = self._build_prompt(state, ident, spec)
        except BaseException:
            release_turn_slot(claim)
            raise
        if changed:
            release_turn_slot(claim)
            self._log(f"   headless: not started: {changed}")
            self.not_started = changed
            return None
        if claim.recovered_from is not None:
            self._log(f"   headless: recovered a stale turn slot (stem "
                      f"{claim.recovered_from.get('stem')!r})")
        # A stale cancel marker from an earlier turn must never apply here.
        stale = read_cancel(self.project_root)
        if stale is not None:
            self._log(f"   headless: removing stale cancel marker for stem "
                      f"{stale.get('stem')!r}")
            clear_cancel(self.project_root)

        def _on_spawn(pid: int) -> None:
            agent_started(claim, pid)

        def _before_spawn() -> None:
            """The last check, in one locked section with the mark that an agent may exist."""
            from tagteam.dualwrite import writer_lock
            with writer_lock(self.project_root):
                why = self._no_longer_owed(state)
                if why:
                    raise _NotStarted(why)
                if _entry_count(self.project_root, ident) != seen:
                    raise _NotStarted("the cycle has a new entry", rebuild=True)
                update_turn_slot(claim, interjection_ids=note_ids)
                agent_starting(claim)

        note_ids = [n["id"] for n in notes]
        self._log(f"   headless: spawning {spec.provider} for {spec.agent_name} "
                  f"({role}) — log: {log_path}"
                  + (f" [{len(notes)} interjection(s)]" if notes else ""))

        # Child env: make sure nested-session guards don't refuse to run.
        env = dict(os.environ)
        for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            env.pop(k, None)

        timeout_s = spec.timeout_s or self.timeout_s
        spawn_error: str | None = None
        try:
            for rebuilds in range(MAX_PROMPT_BUILDS):
                try:
                    out = run_process(spec.argv, prompt, self.project_root,
                                      events_path=events_path, log_path=log_path,
                                      provider=spec.provider, timeout_s=timeout_s,
                                      on_spawn=_on_spawn, env=env,
                                      before_spawn=_before_spawn,
                                      on_settled=lambda: agent_settled(claim))
                    break
                except _NotStarted as e:
                    if not e.rebuild or rebuilds + 1 >= MAX_PROMPT_BUILDS:
                        raise
                    self._log(f"   headless: {e}; building the prompt again")
                    ident = snapshot_identity(self.project_root, state)
                    prompt, notes, seen = self._build_prompt(state, ident, spec)
                    note_ids = [n["id"] for n in notes]
        except _NotStarted as e:
            if e.rebuild:       # `seq` did not move, so the watcher retries only what counts as busy
                self.slot_busy = {"marker": {}, "reason": str(e)}
            for f in (log_path, events_path):       # no agent ran: leave no log of one
                f.unlink(missing_ok=True)
            self._log(f"   headless: not started: {e}")
            self.not_started = str(e)
            return None
        except SpawnError as e:
            spawn_error = str(e)
            out = RunOutput(exit_code=None, timed_out=False, duration_ms=0)
        finally:
            release_turn_slot(claim)

        # Cancel marker (Phase 32): the arbiter's intent wins regardless of
        # exit code; a marker for another stem is stale and never applied.
        cancel = read_cancel(self.project_root)
        cancelled_by = None
        if cancel is not None:
            clear_cancel(self.project_root)
            if cancel.get("stem") == stem:
                cancelled_by = cancel.get("by") or "arbiter"
            else:
                self._log(f"   headless: ignoring stale cancel marker for stem "
                          f"{cancel.get('stem')!r}")

        # Outcome
        if cancelled_by is not None:
            outcome, reason = OUTCOME_CANCELLED, f"cancelled by {cancelled_by}"
        elif spawn_error is not None:
            outcome, reason = OUTCOME_SPAWN_FAILED, (
                f"could not start {spec.provider} ({spec.executable}): {spawn_error}")
        elif out.timed_out:
            outcome, reason = OUTCOME_TIMEOUT, (
                f"turn exceeded {timeout_s / 60:.0f} min timeout")
        elif out.exit_code != 0:
            outcome, reason = OUTCOME_NONZERO, f"{spec.provider} exited {out.exit_code}"
        else:
            ok, why = verify_transition(self.project_root, ident, spec.agent_name)
            outcome, reason = (OUTCOME_OK, why) if ok else (OUTCOME_NO_ROUND, why)

        # Usage (never fails the turn)
        try:
            lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        usage = parse_usage(spec.provider, lines)
        row_id = self._record_usage(ident, spec, outcome, out, usage, log_path)
        record_rate_limits(self.project_root, spec.provider, lines, log=self._log)

        # Interjection delivery: exactly the rendered ids, only on ok.
        if outcome == OUTCOME_OK and note_ids:
            try:
                from tagteam import db
                conn = db.connect(project_dir=self.project_root)
                try:
                    db.mark_interjections_delivered(conn, note_ids, role=role,
                                                    round_=ident.target_round,
                                                    stem=stem, ts=_now_iso())
                finally:
                    conn.close()
            except Exception as e:
                self._log(f"   headless: could not stamp interjection delivery: {e}")

        with open(log_path, "ab") as f:
            f.write(f"[tagteam] outcome {outcome}: {reason}\n".encode("utf-8", "replace"))

        result = TurnResult(outcome=outcome, reason=reason, exit_code=out.exit_code,
                            duration_ms=out.duration_ms, stem=stem,
                            log_path=str(log_path), events_path=str(events_path),
                            usage=usage, usage_row_id=row_id, entries_seen=seen)
        if outcome == OUTCOME_OK:
            self._log(f"   headless: turn ok — {reason} ({out.duration_ms} ms)")
        else:
            self._fail(ident, spec, result)
        return result

    def _build_prompt(self, state: dict, ident: TurnIdentity,
                      spec: RoleSpec) -> tuple[str, list[dict], int]:
        """(prompt, the arbiter's notes in it, the number of round entries it
        was built from). The count is read first: an entry that arrives while
        the prompt is built makes the last check build it again."""
        from tagteam import questions
        role = spec.role
        seen = _entry_count(self.project_root, ident)
        from tagteam.cycle import tail_rounds as _tail
        # The tail comes from the cycle this turn is verified against (for a
        # `start` command that is the not-yet-existing target cycle → empty),
        # never from a previous cycle's history.
        try:
            tail = _tail(ident.target_phase, ident.target_type, self.tail_n,
                         self.project_root) if ident.target_phase else []
        except Exception:
            tail = []
        # Notes targeted at the *other* role must not appear anywhere in this
        # role's prompt — strip them from the round tail's interactive view.
        for e in tail:
            if isinstance(e, dict) and e.get("interjections"):
                e["interjections"] = [i for i in e["interjections"]
                                      if i.get("target_role") in (None, role)]
        # Arbiter interjections eligible for this turn (Phase 32): the ids
        # rendered here are exactly the ids stamped as delivered on `ok`.
        # Phase 99: an answer that has ended is not eligible.
        notes: list[dict] = []
        try:
            from tagteam import db
            conn = db.connect(project_dir=self.project_root)
            try:
                notes = questions.live_notes(
                    db.pending_interjections_for(conn, role, ident.target_phase, ident.target_type),
                    self.project_root, ident.target_phase, ident.target_type)
            finally:
                conn.close()
        except Exception as e:
            if self.strict_notes:
                raise questions.NotesUnavailable(f"the arbiter's notes could not be read: {e}") from e
            self._log(f"   headless: could not read interjections: {e}")
        if self.required_note is not None and self.required_note not in [n["id"] for n in notes]:
            raise questions.NotesUnavailable(f"the stored answer (note #{self.required_note}) is not among the notes")
        skill_text = self.skill_path.read_text(encoding="utf-8")
        self._log(f"   headless: contract from {self.skill_source} ({self.skill_path})")

        # Phase 47: give this turn the project's own context and, on an impl
        # cycle, the file list attributable to the phase. Both degrade to None
        # rather than failing the turn.
        project_context = read_project_context(self.project_root, spec.provider)
        if project_context:
            self._log(f"   headless: project context from {project_context[0]}")
        change_surface = collect_change_surface(ident.target_phase,
                                                ident.target_type,
                                                self.project_root,
                                                for_review=role == "reviewer")
        if change_surface:
            self._log(f"   headless: change surface "
                      f"{len(change_surface.get('paths') or [])} path(s)")
        # Phase 103: the reviewer alone also gets the checklist and the plan.
        review_guide = None
        if role == "reviewer":
            review_guide = collect_review_guide(ident.target_phase, ident.target_type, self.project_root)
            sizes = [f"{k} {len(review_guide[k][1])} chars" for k in ("checklist", "plan") if review_guide[k]]
            self._log("   headless: review guide: " + "; ".join((sizes or ["none"]) + review_guide["notes"]))
        prompt = compose_prompt(role=role, agent_name=spec.agent_name,
                                project_root=self.project_root, state=state,
                                review_guide=review_guide,
                                skill_text=skill_text, tail_entries=tail,
                                tail_n=self.tail_n, interjections=notes,
                                project_context=project_context,
                                skill_source=self.skill_source,
                                change_surface=change_surface,
                                orders_block=_standing_orders_block(state, self.project_root))
        return prompt, notes, seen

    def _record_usage(self, ident: TurnIdentity, spec: RoleSpec, outcome: str,
                      out: RunOutput, usage: dict | None, log_path: Path) -> int | None:
        from tagteam import db
        try:
            conn = db.connect(project_dir=self.project_root)
        except Exception as e:
            self._log(f"   headless: could not open DB for usage row: {e}")
            return None
        try:
            fields = dict(
                ts=_now_iso(), phase=ident.phase or None, type=ident.type,
                round=ident.round, role=ident.role, agent=spec.agent_name,
                provider=spec.provider, status=outcome, exit_code=out.exit_code,
                duration_ms=out.duration_ms, log_path=str(log_path),
            )
            if usage:
                fields.update({k: usage.get(k) for k in (
                    "model", "input_tokens", "output_tokens", "cache_read_tokens",
                    "cache_write_tokens", "cost_usd", "num_turns", "session_id",
                    "model_usage_json")})
            # Phase 55: the cycle entry this turn was dispatched to produce
            # (the stored phase/type/round above is the owed state).
            if ident.target_phase:
                fields.update(target_phase=ident.target_phase, target_type=ident.target_type,
                              target_round=ident.target_round)
            row_id = db.add_usage(conn, **fields)
            if usage is None:
                db.add_diagnostic(conn, "headless_usage_unparsed", {
                    "phase": ident.phase, "type": ident.type, "round": ident.round,
                    "role": ident.role, "provider": spec.provider,
                    "events_path": str(log_path.with_name(
                        log_path.name[:-4] + ".events.jsonl")),
                }, _now_iso())
                conn.commit()
            return row_id
        except Exception as e:
            self._log(f"   headless: usage row failed: {e}")
            return None
        finally:
            conn.close()

    def _fail(self, ident: TurnIdentity, spec: RoleSpec, result: TurnResult) -> None:
        from tagteam import db
        payload = {
            "reason": f"headless turn {result.outcome}: {result.reason}",
            "outcome": result.outcome, "phase": ident.phase, "type": ident.type,
            "round": ident.round, "role": ident.role, "agent": spec.agent_name,
            "provider": spec.provider, "exit_code": result.exit_code,
            "duration_ms": result.duration_ms, "log_path": result.log_path,
            "events_path": result.events_path, "ts": _now_iso(),
        }
        kind = ("headless_turn_cancelled" if result.outcome == OUTCOME_CANCELLED
                else "headless_turn_failed")
        try:
            conn = db.connect(project_dir=self.project_root)
            try:
                db.add_diagnostic(conn, kind, payload, payload["ts"])
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            self._log(f"   headless: diagnostics write failed: {e}")
        from tagteam.dualwrite import writer_lock
        payload["pause_id"] = secrets.token_hex(8)
        with writer_lock(self.project_root):
            if self.keep_question:
                self._keep_question(ident, spec, result, payload["pause_id"])
            write_pause(self.project_root, payload)
            if (self.paused() or {}).get("pause_id") == payload["pause_id"]:
                result.pause_id = payload["pause_id"]
        self._log(f"!! headless turn {result.outcome}: {result.reason}")
        self._log(f"   log: {result.log_path}")
        self._log(f"   dispatch PAUSED — resume by inspecting the log, fixing the "
                  f"tree/state if needed, then deleting {pause_path(self.project_root)}")
        self._notify("Tagteam", f"Headless turn {result.outcome} "
                                f"({spec.agent_name}, {ident.phase} r{ident.round}) — paused")


    def _keep_question(self, ident: TurnIdentity, spec: RoleSpec, result: TurnResult, pause_id: str) -> None:
        """Phase 99: a reviewer that ended normally, recorded nothing and said something. Never a
        verdict, whatever it says."""
        from tagteam import questions
        if result.outcome != OUTCOME_NO_ROUND or result.exit_code != 0:
            return
        rounds = questions.entries(self.project_root, ident.target_phase, ident.target_type)
        text = questions.final_message(spec.provider, result.events_path)
        if not text or questions.answered_after(rounds, ident.pre_entries) is not None:
            return
        try:
            questions.keep(self.project_root, {
                "stem": result.stem, "phase": ident.target_phase, "type": ident.target_type,
                "round": ident.target_round, "born": questions.born(rounds), "entries": ident.pre_entries,
                "text": text, "ts": _now_iso(), "agent": spec.agent_name, "pause_id": pause_id,
                "log_path": result.log_path})
        except OSError as e:
            self._log(f"   could not keep the reviewer's question ({e}); it is in {result.log_path}")


# ---------------------------------------------------------------------------
# `tagteam tail`
# ---------------------------------------------------------------------------

def _latest_log(project_root: str | Path, events: bool) -> Path | None:
    d = turns_dir(project_root)
    if not d.exists():
        return None
    suffix = ".events.jsonl" if events else ".log"
    cands = [f for f in d.iterdir()
             if f.is_file() and f.name.endswith(suffix)]
    if not cands:
        return None
    return max(cands, key=lambda f: f.stat().st_mtime)


def _tail_lines(path: Path, n: int) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = data.splitlines()
    return "\n".join(lines[-n:])


def tail_command(args: list[str], project_root: str | Path | None = None,
                 out=None, poll_interval: float = 0.5,
                 max_follow_s: float | None = None) -> int:
    """Follow the in-flight headless turn log (or show the last one)."""
    out = out or sys.stdout
    lines = 40
    follow = True
    events = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--lines" and i + 1 < len(args):
            try:
                lines = int(args[i + 1])
            except ValueError:
                print(f"--lines must be an integer, got {args[i+1]!r}", file=out)
                return 1
            i += 2
        elif a == "--no-follow":
            follow = False; i += 1
        elif a == "--events":
            events = True; i += 1
        elif a in ("-h", "--help"):
            print("Usage: tagteam tail [--lines N] [--no-follow] [--events]", file=out)
            print("  Follows the in-flight headless turn log; with nothing in", file=out)
            print("  flight prints the most recent turn log's last N lines.", file=out)
            return 0
        else:
            print(f"Unknown argument: {a}", file=out)
            return 1

    if project_root is None:
        from tagteam.state import _resolve_project_root
        project_root = _resolve_project_root()
    root = Path(project_root)

    inflight = read_inflight(root)
    if inflight is None or not follow:
        target = None
        if inflight is not None:
            target = Path(inflight["events_path" if events else "log_path"])
        if target is None or not target.exists():
            target = _latest_log(root, events)
        if target is None:
            print("No headless turn logs found (.tagteam/turns/ is empty). "
                  "Start the watcher with `tagteam watch --mode headless`.", file=out)
            return 1
        print(f"== {target} ==", file=out)
        print(_tail_lines(target, lines), file=out)
        return 0

    target = Path(inflight["events_path" if events else "log_path"])
    print(f"== following {inflight.get('provider')} turn for {inflight.get('agent')} "
          f"({inflight.get('role')}) — {inflight.get('phase')} "
          f"{inflight.get('type')} r{inflight.get('round')} ==", file=out)
    print(f"== {target} ==", file=out)
    pos = 0
    started = time.monotonic()
    printed_tail = False
    try:
        while True:
            if target.exists():
                with open(target, "rb") as f:
                    if not printed_tail:
                        data = f.read()
                        text = data.decode("utf-8", "replace")
                        tail = "\n".join(text.splitlines()[-lines:])
                        if tail:
                            print(tail, file=out)
                        pos = len(data)
                        printed_tail = True
                    else:
                        f.seek(pos)
                        chunk = f.read()
                        if chunk:
                            out.write(chunk.decode("utf-8", "replace"))
                            out.flush()
                            pos += len(chunk)
            if read_inflight(root) is None:
                # drain once more, then stop
                if target.exists():
                    with open(target, "rb") as f:
                        f.seek(pos)
                        chunk = f.read()
                        if chunk:
                            out.write(chunk.decode("utf-8", "replace")); out.flush()
                break
            if max_follow_s is not None and time.monotonic() - started > max_follow_s:
                break
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        pass
    return 0
