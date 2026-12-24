"""Read-only reader for the agents' own session logs (Phase 81).

Claude Code and Codex each write a JSONL log per session under the user's home.
This module reads the ones that belong to a project and returns, per session,
token totals by model, the size of the current context, Codex limits, and the
skills and subagents Claude used. It writes nothing, anywhere.

Three rules shape the code:

* **Nothing but numbers and a few names leaves a log.** The only strings taken
  from log content are model names, skill names, subagent type names, ids,
  timestamps and the entrypoint, each validated by shape (`_name`, `_ts`, …).
  No prompt, message, tool input, command, path or thinking is returned.
* **The walk is anchored at `home` and goes by descriptor.** Every directory
  below `home` is opened relative to its already verified parent with
  `O_NOFOLLOW | O_DIRECTORY`, every log relative to its verified directory with
  `O_NOFOLLOW | O_NONBLOCK`, then `fstat`-checked. A symlink at any level ends
  that branch with a note. Where the platform cannot do that (`anchored()` is
  false: Windows) no log is opened at all.
* **Fail soft, never guess.** The formats are undocumented. A line that does
  not parse is counted, a field that cannot be read is `None` with a note, and
  a log cut off by the byte ceiling is reported as `partial`, never as current.

No imports from the rest of tagteam: the CLI passes the project root and the
role names in.
"""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_BYTES = 64 * 1024 * 1024      # per log; beyond it the summary is `partial`
MAX_LINE = 8 * 1024 * 1024        # a longer line is skipped and counted
CODEX_DAYS = 14                   # dated directories scanned for Codex rollouts
HEADLESS_ENTRYPOINTS = ("sdk-cli",)   # `claude -p`; seen only in headless runs (2026-12-04)

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)

# A line is JSON-parsed only if it contains one of these.
_CLAUDE_MARKERS = (b'"usage"', b'"tool_use"', b'"skill_listing"', b'"compact_boundary"')
_CODEX_MARKERS = (b'"token_count"', b'"session_meta"', b'"turn_context"')

_TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write")


# ---------------------------------------------------------------- validators

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/@+\[\]()<>-]{0,119}$")
_TS_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,9})?)?(Z|[+-]\d\d:?\d\d)?$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


def _name(value):
    """A model, skill or subagent-type name, or None. Short, one line, no free text."""
    return value if isinstance(value, str) and _NAME_RE.match(value) else None


def _ts(value):
    return value if isinstance(value, str) and _TS_RE.match(value) else None


def _ident(value):
    return value if isinstance(value, str) and _ID_RE.match(value) else None


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _iso(epoch):
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# ------------------------------------------------------------- guarded opens

def anchored() -> bool:
    """Can this platform walk by descriptor without following links?"""
    return bool(_O_NOFOLLOW and _O_DIRECTORY
                and os.open in os.supports_dir_fd
                and os.stat in os.supports_dir_fd
                and os.scandir in os.supports_fd)


_UNANCHORED_NOTE = ("session logs not read: this platform cannot open files relative to a "
                    "verified directory without following links")


def _open_dir(name, dir_fd=None):
    """(fd, None) for a real directory, else (None, 'missing' | 'a symlink' | 'not a directory').

    With `dir_fd=None`, `name` is the anchor itself (the caller's `home`) and is
    opened as given. Every other call names ONE component under a verified fd.
    """
    flags = os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC | (_O_NOFOLLOW if dir_fd is not None else 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd) if dir_fd is not None else os.open(name, flags)
    except OSError:
        try:
            st = os.lstat(name, dir_fd=dir_fd) if dir_fd is not None else os.lstat(name)
        except OSError:
            return None, "missing"
        return None, "a symlink" if stat.S_ISLNK(st.st_mode) else "not a directory"
    try:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            return fd, None
    except OSError:
        pass
    os.close(fd)
    return None, "not a directory"


def _walk(home, parts, notes):
    """Descriptor of `home/parts…`, each component verified; None (with a note unless missing)."""
    fd, _why = _open_dir(str(home))
    if fd is None:
        return None
    for i, part in enumerate(parts):
        nxt, why = _open_dir(part, dir_fd=fd)
        os.close(fd)
        if nxt is None:
            if why != "missing":
                notes.append(f"{'/'.join(parts[:i + 1])} is {why}: not followed, nothing below it read")
            return None
        fd = nxt
    return fd


def _open_log(dir_fd, name):
    """Descriptor of a regular file `name` in the verified directory, or None. Never blocks."""
    try:
        fd = os.open(name, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_CLOEXEC, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _list(dir_fd, notes, where):
    """(directories, regular files as {name: lstat}) of a verified directory, by lstat type."""
    dirs, files, odd = [], {}, 0
    try:
        with os.scandir(dir_fd) as it:
            for entry in it:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    dirs.append(entry.name)
                elif stat.S_ISREG(st.st_mode):
                    files[entry.name] = st
                elif entry.name.endswith(".jsonl") or stat.S_ISLNK(st.st_mode):
                    odd += 1
    except OSError:
        return [], {}
    if odd:
        notes.append(f"{odd} entr{'y' if odd == 1 else 'ies'} in {where} skipped: "
                     "a symlink or not a regular file")
    return dirs, files


class _Lines:
    """Lines of an open log, bounded: at most `max_bytes` in all, `max_line` each."""

    def __init__(self, fd, max_bytes, max_line=None):
        st = os.fstat(fd)
        self.bytes_total = st.st_size
        self.limit = min(st.st_size, max(0, max_bytes))
        self.partial = st.st_size > self.limit
        self.mtime = st.st_mtime
        self.bytes_read = 0
        self.unparsed = 0
        self.line_no = 0                 # of the line last handed out (1 = the log's first)
        self._fd, self._max_line = fd, MAX_LINE if max_line is None else max_line

    def __iter__(self):
        with os.fdopen(self._fd, "rb") as fh:
            skipping = False
            while self.bytes_read < self.limit:
                piece = fh.readline(min(self._max_line + 1, self.limit - self.bytes_read))
                if not piece:
                    break
                self.bytes_read += len(piece)
                ended = piece.endswith(b"\n")
                if skipping:                      # the rest of an over-long line
                    skipping = not ended
                    continue
                if not ended and len(piece) > self._max_line:
                    self.unparsed += 1
                    self.line_no += 1
                    skipping = True
                    continue
                if not ended and self.partial and self.bytes_read >= self.limit:
                    break                         # cut by the ceiling, not a real line
                self.line_no += 1
                yield piece

    def objects(self, markers, parse_all=None):
        """Parsed lines that contain a marker; every line while `parse_all()` is true."""
        for line in self:
            if not any(m in line for m in markers) and not (parse_all and parse_all()):
                continue
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError):
                self.unparsed += 1
                continue
            if isinstance(obj, dict):
                yield obj
            else:
                self.unparsed += 1


# ------------------------------------------------------------------ helpers

def _roots(project_root):
    """The project root as given and resolved, as tuples of path components."""
    out = []
    for p in (os.path.abspath(str(project_root)), os.path.realpath(str(project_root))):
        parts = Path(p).parts
        if parts not in out:
            out.append(parts)
    return out


def _inside(cwd, roots) -> bool:
    """Is `cwd` the root or below it? By path component, never by string prefix."""
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return False
    parts = Path(os.path.normpath(cwd)).parts
    return any(parts[:len(r)] == r for r in roots)


def encoded_project_dir(project_root) -> str:
    """Claude Code's directory name for a project path."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(project_root))


def _blank(provider, session):
    return {
        "provider": provider, "session_id": session.get("session_id"),
        "started_at": None, "last_activity_at": _iso(session.get("mtime")),
        "entrypoint": None, "in_project": None,
        "models": None, "totals": None, "context": None, "compactions": None,
        "limits": None, "skills": None, "subagents": None,
        "unparsed_lines": 0, "partial": None, "notes": [],
    }


def _zero():
    return {"requests": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0}


def _add(into, tokens, requests=1):
    into["requests"] += requests
    for k, v in zip(_TOKEN_FIELDS, tokens):
        into[k] += v


def _mark_partial(out, lines):
    out["partial"] = {"bytes_read": lines.bytes_read, "bytes_total": lines.bytes_total}
    out["notes"].append(
        f"partial: read the first {_size(lines.bytes_read)} of {_size(lines.bytes_total)}; "
        "the latest values are not known and counts are lower bounds")


# ------------------------------------------------------------------- Claude

def _claude_usage(message):
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None
    inp, out = _int(usage.get("input_tokens")), _int(usage.get("output_tokens"))
    if inp is None or out is None:
        return None
    return (inp, out, _int(usage.get("cache_read_input_tokens")) or 0,
            _int(usage.get("cache_creation_input_tokens")) or 0)


def _claude_requests(lines, on_object=None, parse_all=None):
    """{request key: (model, tokens, sidechain, timestamp)}, one entry per request, in order.

    A request is written as several `assistant` lines that repeat its usage;
    the last line seen wins. A line without a requestId counts on its own.
    Returns (requests, assistant lines that carried no readable usage).
    """
    requests, no_usage, lone = {}, 0, 0
    for obj in lines.objects(_CLAUDE_MARKERS, parse_all):
        try:
            if on_object is not None:
                on_object(obj)
            if obj.get("type") != "assistant" or not isinstance(obj.get("message"), dict):
                continue
            message = obj["message"]
            if message.get("model") == "<synthetic>":
                continue
            model = _name(message.get("model"))
            tokens = _claude_usage(message)
            if tokens is None:
                no_usage += 1
                continue
            rid = obj.get("requestId")
            if not isinstance(rid, str) or not rid:
                lone += 1
                rid = ("lone", lone)
            requests.pop(rid, None)               # keep file order of the LAST line
            requests[rid] = (model or "unknown", tokens, bool(obj.get("isSidechain")),
                             _ts(obj.get("timestamp")))
        except Exception:                         # an unexpected shape is never fatal
            lines.unparsed += 1
    return requests, no_usage


def read_claude(session, project_root=None, max_bytes=MAX_BYTES):
    """Summary of one Claude Code session (a record from `claude_sessions`)."""
    out = _blank("claude", session)
    if not anchored():
        out["notes"].append(_UNANCHORED_NOTE)
        return out
    dir_fd = _walk(session["home"], session["parts"], out["notes"])
    if dir_fd is None:
        out["notes"].append("session log not readable")
        return out
    try:
        fd = _open_log(dir_fd, session["name"])
        if fd is None:
            out["notes"].append("session log not readable: not a regular file")
            return out
        lines = _Lines(fd, max_bytes)
        out["last_activity_at"] = _iso(lines.mtime)
        seen = {"cwd": None, "started": None, "entry": None, "listing": None,
                "compactions": 0, "tool_ids": set(), "skills": {}, "agents": {}}

        def on_object(obj):
            if seen["cwd"] is None and isinstance(obj.get("cwd"), str):
                seen["cwd"] = obj["cwd"]
            if seen["started"] is None:
                seen["started"] = _ts(obj.get("timestamp"))
            if seen["entry"] is None:
                seen["entry"] = _ident(obj.get("entrypoint"))
            kind = obj.get("type")
            if kind == "system" and obj.get("subtype") == "compact_boundary":
                seen["compactions"] += 1
            elif kind == "attachment":
                att = obj.get("attachment")
                if isinstance(att, dict) and att.get("type") == "skill_listing" \
                        and isinstance(att.get("names"), list):
                    seen["listing"] = sorted({n for n in map(_name, att["names"]) if n})
            elif kind == "assistant" and isinstance(obj.get("message"), dict):
                content = obj["message"].get("content")
                for block in content if isinstance(content, list) else ():
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    tool, inp = block.get("name"), block.get("input")
                    if tool not in ("Skill", "Agent", "Task") or not isinstance(inp, dict):
                        continue
                    tid = block.get("id")
                    if isinstance(tid, str):
                        if tid in seen["tool_ids"]:
                            continue
                        seen["tool_ids"].add(tid)
                    if tool == "Skill":
                        key, bucket = _name(inp.get("skill")), seen["skills"]
                    else:
                        key, bucket = _name(inp.get("subagent_type")), seen["agents"]
                    key = key or "unnamed"
                    bucket[key] = bucket.get(key, 0) + 1

        # cwd, start time and entrypoint sit on ordinary lines (a user message, say) that carry
        # no marker: until all three are known every line is parsed, not only marker lines.
        requests, no_usage = _claude_requests(
            lines, on_object,
            parse_all=lambda: seen["cwd"] is None or seen["started"] is None or seen["entry"] is None)
        out["unparsed_lines"] = lines.unparsed
        out["started_at"], out["entrypoint"] = seen["started"], seen["entry"]
        if project_root is not None:
            out["in_project"] = _inside(seen["cwd"], _roots(project_root))

        main = [r for r in requests.values() if not r[2]]
        if main:
            models, totals = {}, _zero()
            for model, tokens, _side, _when in main:
                _add(models.setdefault(model, _zero()), tokens)
                _add(totals, tokens)
            out["models"], out["totals"] = models, totals
            _model, (inp, _out, cread, cwrite), _side, when = main[-1]
            out["context"] = {"tokens": inp + cread + cwrite, "window": None,
                              "percent": None, "as_of": when}
            out["notes"].append("context window size is not in Claude's log: no percentage")
        else:
            out["notes"].append("no token usage found in this log")
        if no_usage:
            out["notes"].append(f"{no_usage} assistant line(s) carried no readable usage")
        out["compactions"] = seen["compactions"]

        available = seen["listing"]
        out["skills"] = {
            "available": available, "used": dict(sorted(seen["skills"].items())),
            "never_used": None if available is None
            else [n for n in available if n not in seen["skills"]],
        }
        if available is None:
            out["notes"].append("no skill listing in this log: available skills unknown")

        sub_totals, sub_files, sub_partial = _claude_subagents(
            dir_fd, session["name"], max_bytes, out)
        out["subagents"] = {"used": dict(sorted(seen["agents"].items())),
                            "totals": sub_totals, "files": sub_files, "partial": sub_partial}
        if sub_partial:
            out["notes"].append("a subagent log is over the size ceiling: "
                                "subagent tokens are a lower bound")
        if lines.partial:
            _mark_partial(out, lines)
            out["context"] = None
            out["skills"]["available"] = None
            out["skills"]["never_used"] = None
        return out
    finally:
        os.close(dir_fd)


def _claude_subagents(project_fd, log_name, max_bytes, out):
    """Token totals of `<session>/subagents/*.jsonl`: (totals | None, files read, any partial)."""
    stem = log_name[:-len(".jsonl")] if log_name.endswith(".jsonl") else log_name
    if _ident(stem) is None:        # '.', '..' or anything that is not one plain name
        out["notes"].append("the session file name is not a plain id: subagent logs not looked for")
        return None, 0, False
    sess_fd, why = _open_dir(stem, dir_fd=project_fd)
    if sess_fd is None:
        if why != "missing":
            out["notes"].append(f"session directory is {why}: subagent logs not read")
        return None, 0, False
    try:
        sub_fd, why = _open_dir("subagents", dir_fd=sess_fd)
    finally:
        os.close(sess_fd)
    if sub_fd is None:
        if why != "missing":
            out["notes"].append(f"subagents/ is {why}: subagent logs not read")
        return None, 0, False
    try:
        _dirs, files = _list(sub_fd, out["notes"], "subagents/")
        totals, count, partial = _zero(), 0, False
        for name in sorted(n for n in files if n.endswith(".jsonl")):
            fd = _open_log(sub_fd, name)
            if fd is None:
                continue
            lines = _Lines(fd, max_bytes)
            requests, _no_usage = _claude_requests(lines)
            out["unparsed_lines"] += lines.unparsed
            partial = partial or lines.partial
            count += 1
            for _model, tokens, _side, _when in requests.values():
                _add(totals, tokens)
        return (totals if count else None), count, partial
    finally:
        os.close(sub_fd)


def claude_sessions(project_root, home=None, notes=None):
    """This project's Claude session logs by directory name, newest first.

    Candidates only: `read_claude(..., project_root)` confirms each by the
    `cwd` its lines carry (two paths can encode to the same directory name).
    """
    notes = [] if notes is None else notes
    home = str(home if home is not None else Path.home())
    if not anchored():
        notes.append(_UNANCHORED_NOTE)
        return []
    found, seen_dirs = [], []
    for root in dict.fromkeys((os.path.abspath(str(project_root)),
                               os.path.realpath(str(project_root)))):
        enc = encoded_project_dir(root)
        if enc in seen_dirs:
            continue
        seen_dirs.append(enc)
        parts = (".claude", "projects", enc)
        fd = _walk(home, parts, notes)
        if fd is None:
            continue
        try:
            _dirs, files = _list(fd, notes, f".claude/projects/{enc}")
        finally:
            os.close(fd)
        for name, st in files.items():
            if name.endswith(".jsonl"):
                found.append({"provider": "claude", "home": home, "parts": parts, "name": name,
                              "session_id": _ident(name[:-len(".jsonl")]),
                              "mtime": st.st_mtime, "size": st.st_size})
    return sorted(found, key=lambda s: s["mtime"], reverse=True)


# -------------------------------------------------------------------- Codex

def _first_object(fd, max_line=None):
    """The first line of an open log as a dict, or None. Bounded like any other line."""
    max_line = MAX_LINE if max_line is None else max_line
    with os.fdopen(fd, "rb") as fh:
        line = fh.readline(max_line + 1)
    if len(line) > max_line or not line:
        return None
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def codex_sessions(project_root, home=None, notes=None, days=CODEX_DAYS, today=None):
    """Codex rollout logs whose `session_meta` names this project, newest first.

    Only the first line of each file in the last `days` dated directories is read.
    """
    notes = [] if notes is None else notes
    home = str(home if home is not None else Path.home())
    if not anchored():
        notes.append(_UNANCHORED_NOTE)
        return []
    roots = _roots(project_root)
    today = today or datetime.now().date()
    found, unmatched_shape = [], 0
    root_fd = _walk(home, (".codex", "sessions"), notes)
    if root_fd is None:
        return []
    os.close(root_fd)
    for back in range(days):
        day = today - timedelta(days=back)
        parts = (".codex", "sessions", f"{day.year:04d}", f"{day.month:02d}", f"{day.day:02d}")
        fd = _walk(home, parts, notes)
        if fd is None:
            continue
        try:
            _dirs, files = _list(fd, notes, "/".join(parts))
            for name, st in files.items():
                if not (name.startswith("rollout-") and name.endswith(".jsonl")):
                    continue
                log_fd = _open_log(fd, name)
                if log_fd is None:
                    continue
                first = _first_object(log_fd)
                payload = first.get("payload") if first else None
                if not first or first.get("type") != "session_meta" or not isinstance(payload, dict):
                    unmatched_shape += 1
                    continue
                if not _inside(payload.get("cwd"), roots):
                    continue
                found.append({"provider": "codex", "home": home, "parts": parts, "name": name,
                              "session_id": _ident(payload.get("id")),
                              "started_at": _ts(payload.get("timestamp")),
                              "mtime": st.st_mtime, "size": st.st_size})
        finally:
            os.close(fd)
    if unmatched_shape:
        notes.append(f"{unmatched_shape} Codex log(s) do not start with a readable session_meta "
                     "line: not matched")
    return sorted(found, key=lambda s: s["mtime"], reverse=True)


def _codex_snapshot(usage):
    """(input excl. cached, output, cache_read, cache_write, cached > input) or None."""
    if not isinstance(usage, dict):
        return None
    inp, out = _int(usage.get("input_tokens")), _int(usage.get("output_tokens"))
    if inp is None or out is None:
        return None
    cached = _int(usage.get("cached_input_tokens")) or 0
    odd = cached > inp
    return (inp if odd else inp - cached, out, cached,
            _int(usage.get("cache_write_input_tokens")) or 0, odd)


def read_codex(session, project_root=None, max_bytes=MAX_BYTES):
    """Summary of one Codex session (a record from `codex_sessions`)."""
    out = _blank("codex", session)
    if not anchored():
        out["notes"].append(_UNANCHORED_NOTE)
        return out
    dir_fd = _walk(session["home"], session["parts"], out["notes"])
    if dir_fd is None:
        out["notes"].append("session log not readable")
        return out
    try:
        fd = _open_log(dir_fd, session["name"])
    finally:
        os.close(dir_fd)
    if fd is None:
        out["notes"].append("session log not readable: not a regular file")
        return out
    lines = _Lines(fd, max_bytes)
    out["last_activity_at"] = _iso(lines.mtime)

    model = "unknown"
    prev = None                      # last distinct snapshot (4 token fields)
    models, requests = {}, 0
    fell = odd_cache = False
    no_usage = 0
    context = limits = None
    out["session_id"] = out["started_at"] = None     # from this read's first line, not the probe's
    for obj in lines.objects(_CODEX_MARKERS):
        first = lines.line_no == 1
        try:
            kind, payload = obj.get("type"), obj.get("payload")
            if not isinstance(payload, dict):
                continue
            if kind == "session_meta":
                if not first:
                    continue             # only the log's first line says whose session it is
                if project_root is not None:
                    out["in_project"] = _inside(payload.get("cwd"), _roots(project_root))
                out["session_id"] = _ident(payload.get("id"))
                out["started_at"] = _ts(payload.get("timestamp"))
            elif kind == "turn_context":
                model = _name(payload.get("model")) or model
            elif payload.get("type") == "token_count":
                rate = payload.get("rate_limits")
                if isinstance(rate, dict):
                    limits = _codex_limits(rate)
                info = payload.get("info")
                snap = _codex_snapshot(info.get("total_token_usage")) if isinstance(info, dict) else None
                if snap is None:
                    no_usage += 1
                    continue
                odd_cache = odd_cache or snap[4]
                snap = snap[:4]
                last = info.get("last_token_usage")
                tokens = _int(last.get("input_tokens")) if isinstance(last, dict) else None
                window = _int(info.get("model_context_window"))
                context = None if tokens is None else {
                    "tokens": tokens, "window": window or None,
                    "percent": round(100.0 * tokens / window, 1) if window else None,
                    "as_of": _ts(obj.get("timestamp"))}
                if snap == prev:
                    continue                      # a repeated total is not a new request
                base = prev or (0, 0, 0, 0)
                if any(new < old for new, old in zip(snap, base)):
                    fell = True
                else:
                    _add(models.setdefault(model, _zero()),
                         tuple(new - old for new, old in zip(snap, base)))
                requests += 1
                prev = snap
        except Exception:
            lines.unparsed += 1
    out["unparsed_lines"] = lines.unparsed

    if prev is not None:
        out["totals"] = {"requests": requests, **dict(zip(_TOKEN_FIELDS, prev))}
        if fell:
            out["notes"].append("a running total went down: tokens cannot be split by model")
        else:
            out["models"] = models
        out["context"] = context
        if context is None:
            out["notes"].append("the last token event carried no request size: context unknown")
        elif context["window"] is None:
            out["notes"].append("no context window size in the log: no percentage")
    else:
        out["notes"].append("no token usage found in this log")
    if odd_cache:
        out["notes"].append("cached input exceeded input in an event: cached tokens were not "
                            "subtracted from input")
    if no_usage:
        out["notes"].append(f"{no_usage} token event(s) carried no usage")
    out["limits"] = limits
    if lines.partial:
        _mark_partial(out, lines)
        out["context"] = None
        out["limits"] = None
    return out


def _codex_limits(rate):
    out = []
    for name in ("primary", "secondary"):
        lim = rate.get(name)
        if not isinstance(lim, dict):
            continue
        used = lim.get("used_percent")
        out.append({
            "name": name,
            "used_percent": used if isinstance(used, (int, float)) and not isinstance(used, bool) else None,
            "window_minutes": _int(lim.get("window_minutes")),
            "resets_at": _iso(lim["resets_at"]) if _int(lim.get("resets_at")) is not None else None,
        })
    return out


# ------------------------------------------------------------------ summary

def summary(project_root, home=None, limit=1, max_bytes=MAX_BYTES, include_headless=False):
    """What the CLI and the cockpit call: per provider, the newest `limit` sessions.

    `{"claude": {"sessions": [...], "notes": [...], "looked_in": str}, "codex": {...}}`.
    Unless `include_headless`, an interactive Claude session is preferred over a
    headless (`claude -p`) one; headless ones are returned only when nothing else is.
    """
    home = str(home if home is not None else Path.home())
    limit = max(1, int(limit))
    result = {}

    notes = []
    picked, headless, other_cwd = [], [], 0
    for session in claude_sessions(project_root, home, notes):     # newest first, no cutoff
        one = read_claude(session, project_root, max_bytes)
        if not one["in_project"]:
            other_cwd += 1
            continue
        if not include_headless and one["entrypoint"] in HEADLESS_ENTRYPOINTS:
            headless.append(one)
            continue
        picked.append(one)
        if len(picked) >= limit:
            break
    if not picked and headless:
        picked = headless[:limit]
        notes.append("only headless (claude -p) sessions found")
    if other_cwd:
        notes.append(f"{other_cwd} log(s) in the matching directory do not say they ran in "
                     "this project: skipped")
    result["claude"] = {"sessions": picked, "notes": notes,
                        "looked_in": f"~/.claude/projects/{encoded_project_dir(os.path.abspath(str(project_root)))}"}

    notes = []
    sessions, stale = [], 0
    for session in codex_sessions(project_root, home, notes):
        # The probe and this read are two opens: the file may have been replaced in between.
        # Only what THIS read's own session_meta says about the project counts.
        one = read_codex(session, project_root, max_bytes)
        if one["in_project"] is not True:
            stale += 1
            continue
        sessions.append(one)
        if len(sessions) >= limit:
            break
    if stale:
        notes.append(f"{stale} Codex log(s) no longer say they ran in this project when read: skipped")
    result["codex"] = {"sessions": sessions, "notes": notes,
                       "looked_in": f"~/.codex/sessions (last {CODEX_DAYS} days)"}
    return result


# ---------------------------------------------------------------- rendering

def _n(value):
    """1234 -> '1,234'; 12_345 -> '12.3k'; 1_234_567 -> '1.2M'."""
    if value is None:
        return "?"
    if value < 10_000:
        return f"{value:,}"
    if value < 1_000_000:
        return f"{value / 1000:.1f}k".replace(".0k", "k")
    return f"{value / 1_000_000:.1f}M"


def _size(nbytes):
    return f"{nbytes / (1024 * 1024):.1f} MB" if nbytes >= 1024 * 1024 else f"{nbytes / 1024:.0f} KB"


def _local(iso):
    """'7:33 AM PST' today, 'Dec 3 7:33 AM PST' otherwise, in the machine's zone."""
    if not iso:
        return "unknown"
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return "unknown"
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    when = when.astimezone()
    clock = f"{when.strftime('%I:%M %p').lstrip('0')} {when.strftime('%Z')}".strip()
    if when.date() == datetime.now().astimezone().date():
        return clock
    return f"{when.strftime('%b')} {when.day} {clock}"


def _limit_name(minutes):
    if minutes == 300:
        return "5-hour"
    if minutes == 10080:
        return "weekly"
    if not minutes:
        return "limit"
    return f"{minutes // 60}-hour" if minutes % 60 == 0 else f"{minutes}-minute"


def role_of(provider, roles):
    """The one role configured for this provider; None when both roles use it or neither does."""
    mine = [role for role, name in (roles or {}).items()
            if isinstance(name, str) and provider in name.lower()]
    return mine[0] if len(mine) == 1 else None


def _label(provider, roles):
    """'claude (lead)'; the provider alone when it has no single role."""
    role = role_of(provider, roles)
    return f"{provider} ({role})" if role else provider


def _tokens_line(totals, provider, least):
    cached = totals["cache_read"]
    if provider == "codex":
        text = (f"{_n(totals['input'] + cached)} in ({_n(cached)} cached), "
                f"{_n(totals['output'])} out")
    else:
        text = (f"{_n(totals['input'])} in, {_n(totals['output'])} out, "
                f"{_n(cached)} cache read, {_n(totals['cache_write'])} cache write")
    return f"{least}{_n(totals['requests'])} requests: {text}"


def render_session(s, roles=None, skills=False):
    """The text block for one session summary."""
    least = "at least " if s.get("partial") else ""
    head = f"{_label(s['provider'], roles)}   session {(s.get('session_id') or 'unknown')[:8]}"
    head += f", last activity {_local(s.get('last_activity_at'))}"
    if s.get("entrypoint") in HEADLESS_ENTRYPOINTS:
        head += "   (headless)"
    rows = [head]
    if s.get("partial"):
        p = s["partial"]
        rows.append(f"  partial: read the first {_size(p['bytes_read'])} of {_size(p['bytes_total'])}; "
                    "context and limits not shown, counts are at least")
    ctx = s.get("context")
    if ctx:
        if ctx.get("window"):
            text = f"{ctx['tokens']:,} of {ctx['window']:,} tokens ({ctx['percent']:.0f}%)"
        else:
            text = f"{ctx['tokens']:,} tokens (window size not in {s['provider'].capitalize()}'s log)"
        if s.get("compactions"):
            text += f"   {s['compactions']} compaction{'s' if s['compactions'] != 1 else ''}"
        rows.append(f"  context   {text}")
    elif not s.get("partial"):
        rows.append("  context   unknown")
    if s.get("totals"):
        rows.append(f"  tokens    {_tokens_line(s['totals'], s['provider'], least)}")
    else:
        rows.append("  tokens    none found")
    if s.get("models") and (len(s["models"]) > 1 or s["provider"] == "claude"):
        rows.append("  models    " + ", ".join(
            f"{m} {v['requests']}" for m, v in sorted(s["models"].items(),
                                                      key=lambda kv: -kv[1]["requests"])))
    if s.get("limits"):
        parts = []
        for lim in s["limits"]:
            if lim.get("used_percent") is None:
                continue
            text = f"{_limit_name(lim.get('window_minutes'))} {lim['used_percent']:.0f}% used"
            if lim.get("resets_at"):
                text += f", resets {_local(lim['resets_at'])}"
            parts.append(text)
        if parts:
            rows.append("  limits    " + "; ".join(parts))
    sk = s.get("skills")
    if sk:
        used = ", ".join(f"{k} {v}" for k, v in sorted(sk["used"].items(), key=lambda kv: -kv[1]))
        if sk.get("available") is None:
            text = f"available unknown, {least}{len(sk['used'])} used" + (f" ({used})" if used else "")
        else:
            text = (f"{len(sk['available'])} available, {len(sk['used'])} used"
                    + (f" ({used})" if used else "") + f", {len(sk['never_used'])} never used")
        rows.append(f"  skills    {text}")
        if skills:
            for title, names in (("available", sk.get("available")), ("never used", sk.get("never_used"))):
                rows.append(f"    {title}: " + ("unknown" if names is None else ", ".join(names) or "none"))
    sub = s.get("subagents")
    if sub and (sub["used"] or sub.get("totals")):
        text = ", ".join(f"{k} {v}" for k, v in sorted(sub["used"].items(), key=lambda kv: -kv[1])) or "none called"
        if sub.get("totals"):
            t = sub["totals"]
            text += (f" ({_n(t['input'] + t['cache_read'] + t['cache_write'])} in, "
                     f"{_n(t['output'])} out, apart from the main thread)")
            if sub.get("partial") and not least:
                text += "   (at least: a subagent log is over the size ceiling)"
        rows.append(f"  subagents {least}{text}")
    return "\n".join(rows)


def render_line(s, roles=None):
    """One line per session, for `--all`."""
    ctx, totals = s.get("context"), s.get("totals")
    bits = [f"{_label(s['provider'], roles):<18}", (s.get("session_id") or "unknown")[:8],
            f"{_local(s.get('last_activity_at')):<18}"]
    bits.append(f"context {_n(ctx['tokens']) if ctx else '?':>7}")
    if totals:
        bits.append(f"{_n(totals['requests'])} requests, {_n(totals['output'])} out")
    if s.get("entrypoint") in HEADLESS_ENTRYPOINTS:
        bits.append("headless")
    if s.get("partial"):
        bits.append("partial")
    return "  ".join(bits)


def render(result, roles=None, skills=False, all_lines=False):
    """The whole text output of `tagteam context`."""
    blocks = []
    for provider in ("claude", "codex"):
        block = result.get(provider) or {}
        sessions = block.get("sessions") or []
        if not sessions:
            text = f"{_label(provider, roles)}   no session log found for this project (looked in {block.get('looked_in')})"
        elif all_lines:
            text = "\n".join(render_line(s, roles) for s in sessions)
        else:
            text = "\n\n".join(render_session(s, roles, skills) for s in sessions)
        for note in block.get("notes") or []:
            text += f"\n  note: {note}"
        blocks.append(text)
    return ("\n" if all_lines else "\n\n").join(blocks)
