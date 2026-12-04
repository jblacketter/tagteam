"""Reduce a real Claude Code or Codex session log to a test fixture.

    python tests/fixtures/agentlogs/reduce.py claude SRC.jsonl DST.jsonl
    python tests/fixtures/agentlogs/reduce.py codex  SRC.jsonl DST.jsonl

Keeps ONLY the keys listed below (an allowlist: a key that is not named here
never reaches the fixture) and drops every line the reader has no use for. No
prompt, message text, tool input, command, path or thinking survives:

* `cwd` becomes `/proj` (the first directory the session names) or `/elsewhere`;
* a skill or subagent name outside `KEEP_NAMES` becomes `skill-NN` / `agent-NN`
  (which skills a person has installed is their business, not the fixture's);
* ids, timestamps, model names and numbers are kept as written.

`tests/test_agentlogs.py` runs this on a log with a marker in every text field.
"""

from __future__ import annotations

import json
import sys

KEEP_NAMES = {"tagteam:handoff", "superpowers:brainstorming", "Explore", "general-purpose",
              "tagteam:verifier", "tagteam:test-runner", "tagteam:explore"}

USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens",
              "cache_creation_input_tokens")
CODEX_USAGE_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                    "output_tokens", "reasoning_output_tokens", "total_tokens")
LIMIT_KEYS = ("used_percent", "window_minutes", "resets_at")
CLAUDE_TOP = ("type", "subtype", "requestId", "isSidechain", "timestamp", "entrypoint")
ALLOWED_KEYS = set(USAGE_KEYS + CODEX_USAGE_KEYS + LIMIT_KEYS + CLAUDE_TOP) | {
    "cwd", "message", "model", "usage", "content", "id", "name", "input", "skill",
    "subagent_type", "attachment", "names", "skillCount", "payload", "info",
    "total_token_usage", "last_token_usage", "model_context_window", "rate_limits",
    "primary", "secondary"}


class State:
    def __init__(self):
        self.home = None
        self.alias = {}

    def cwd(self, value):
        if not isinstance(value, str):
            return None
        if self.home is None:
            self.home = value
        return "/proj" if value == self.home else "/elsewhere"

    def name(self, value, prefix):
        if not isinstance(value, str):
            return None
        if value in KEEP_NAMES:
            return value
        if value not in self.alias:
            self.alias[value] = f"{prefix}-{len(self.alias) + 1:02d}"
        return self.alias[value]


def _pick(obj, keys):
    return {k: obj[k] for k in keys if k in obj and isinstance(obj[k], (int, float, bool, type(None)))}


def _scalars(obj, keys):
    return {k: obj[k] for k in keys
            if k in obj and isinstance(obj[k], (str, int, float, bool, type(None)))}


def reduce_claude(obj, state):
    if not isinstance(obj, dict):
        return None
    kind = obj.get("type")
    out = _scalars(obj, CLAUDE_TOP)
    if "cwd" in obj:
        out["cwd"] = state.cwd(obj["cwd"])
    if kind == "system" and obj.get("subtype") == "compact_boundary":
        return out
    if kind == "attachment":
        att = obj.get("attachment")
        if not isinstance(att, dict) or att.get("type") != "skill_listing":
            return None
        names = [state.name(n, "skill") for n in att.get("names") or [] if isinstance(n, str)]
        out["attachment"] = {"type": "skill_listing", "names": names, "skillCount": len(names)}
        return out
    if kind == "assistant" and isinstance(obj.get("message"), dict):
        msg = obj["message"]
        kept = {}
        if isinstance(msg.get("model"), str):
            kept["model"] = msg["model"]
        if isinstance(msg.get("usage"), dict):
            kept["usage"] = _pick(msg["usage"], USAGE_KEYS)
        blocks = []
        for block in msg.get("content") if isinstance(msg.get("content"), list) else ():
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if block.get("name") not in ("Skill", "Agent", "Task"):
                continue
            inp = block.get("input") if isinstance(block.get("input"), dict) else {}
            small = {}
            if block["name"] == "Skill" and "skill" in inp:
                small["skill"] = state.name(inp["skill"], "skill")
            if block["name"] != "Skill" and "subagent_type" in inp:
                small["subagent_type"] = state.name(inp["subagent_type"], "agent")
            blocks.append({"type": "tool_use", "name": block["name"], "input": small,
                           **({"id": block["id"]} if isinstance(block.get("id"), str) else {})})
        kept["content"] = blocks
        if "usage" not in kept and not blocks:
            return None
        out["message"] = kept
        return out
    return None


def reduce_codex(obj, state):
    if not isinstance(obj, dict) or not isinstance(obj.get("payload"), dict):
        return None
    kind, payload = obj.get("type"), obj["payload"]
    out = _scalars(obj, ("type", "timestamp"))
    if kind == "session_meta":
        out["payload"] = {**_scalars(payload, ("id", "timestamp")), "cwd": state.cwd(payload.get("cwd"))}
        return out
    if kind == "turn_context":
        out["payload"] = _scalars(payload, ("model",))
        return out
    if payload.get("type") != "token_count":
        return None
    kept = {"type": "token_count"}
    info = payload.get("info")
    if isinstance(info, dict):
        kept["info"] = _pick(info, ("model_context_window",))
        for key in ("total_token_usage", "last_token_usage"):
            if isinstance(info.get(key), dict):
                kept["info"][key] = _pick(info[key], CODEX_USAGE_KEYS)
    elif "info" in payload:
        kept["info"] = None
    rate = payload.get("rate_limits")
    if isinstance(rate, dict):
        kept["rate_limits"] = {k: _pick(rate[k], LIMIT_KEYS)
                               for k in ("primary", "secondary") if isinstance(rate.get(k), dict)}
    out["payload"] = kept
    return out


def reduce_lines(provider, lines):
    """Reduced JSON lines (str) for an iterable of raw lines."""
    state, fn = State(), reduce_claude if provider == "claude" else reduce_codex
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        small = fn(obj, state)
        if small is not None:
            yield json.dumps(small, separators=(",", ":"))


def main(argv):
    if len(argv) != 3 or argv[0] not in ("claude", "codex"):
        print(__doc__)
        return 2
    with open(argv[1], errors="replace") as src, open(argv[2], "w") as dst:
        for line in reduce_lines(argv[0], src):
            dst.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
