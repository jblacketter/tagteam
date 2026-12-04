"""Phase 81: the session log reader (`tagteam/agentlogs.py`) and `tagteam context`.

Captured fixtures (`tests/fixtures/agentlogs/`, reduced from real logs by
`reduce.py`) carry the main paths; their expected numbers were counted
independently of the reader. Cases no captured log contains (missing usage, a
falling total, a log over the ceiling, the marker log) are CONSTRUCTED here
from numbers and field names only.
"""

import importlib.util
import json
import os
import shutil
import threading
import time
from datetime import date
from pathlib import Path

import pytest

from tagteam import agentlogs, cli

FIX = Path(__file__).parent / "fixtures" / "agentlogs"
MARK = "ZZ-PRIVATE-MARKER-ZZ"

pytestmark = pytest.mark.skipif(not agentlogs.anchored(),
                                reason="descriptor-anchored walk not available on this platform")


# ------------------------------------------------------------------ builders

@pytest.fixture
def env(tmp_path):
    root = tmp_path / "work" / "proj"
    root.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    return root, home


def claude_dir(home, root):
    return home / ".claude" / "projects" / agentlogs.encoded_project_dir(root)


def codex_day(home):
    d = date.today()
    return home / ".codex" / "sessions" / f"{d.year:04d}" / f"{d.month:02d}" / f"{d.day:02d}"


def write(path, objs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((o if isinstance(o, str) else json.dumps(o)) + "\n" for o in objs))
    return path


def a_line(rid, inp, out, cr=0, cw=0, cwd="/proj", model="model-a", content=None, **extra):
    line = {"type": "assistant", "requestId": rid, "isSidechain": False, "cwd": str(cwd),
            "timestamp": "2026-12-04T10:00:00.000Z", "entrypoint": "cli",
            "message": {"model": model, "content": content or [],
                        "usage": {"input_tokens": inp, "output_tokens": out,
                                  "cache_read_input_tokens": cr,
                                  "cache_creation_input_tokens": cw}}}
    line.update(extra)
    return line


def listing(names, cwd):
    return {"type": "attachment", "cwd": str(cwd), "timestamp": "2026-12-04T09:59:00.000Z",
            "attachment": {"type": "skill_listing", "names": names, "skillCount": len(names)}}


def tool(name, tid, **inp):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def meta(cwd, sid="0199aaaa-bbbb-7ccc-8ddd-eeeeffff0001"):
    return {"type": "session_meta", "timestamp": "2026-12-04T10:00:00.000Z",
            "payload": {"id": sid, "timestamp": "2026-12-04T10:00:00.000Z", "cwd": str(cwd)}}


def turn(model):
    return {"type": "turn_context", "payload": {"model": model}}


def count(total, last_in, window=10000, info=True, used=(40.0, 7.0)):
    payload = {"type": "token_count",
               "rate_limits": {"primary": {"used_percent": used[0], "window_minutes": 300,
                                           "resets_at": 1796417163},
                               "secondary": {"used_percent": used[1], "window_minutes": 10080,
                                             "resets_at": 1796889154}}}
    if info:
        inp, cached, out = total
        payload["info"] = {
            "total_token_usage": {"input_tokens": inp, "cached_input_tokens": cached,
                                  "cache_write_input_tokens": 0, "output_tokens": out,
                                  "reasoning_output_tokens": 0, "total_tokens": inp + out},
            "last_token_usage": {"input_tokens": last_in, "cached_input_tokens": 0,
                                 "output_tokens": 1, "total_tokens": last_in + 1},
            "model_context_window": window}
    else:
        payload["info"] = None
    return {"type": "event_msg", "timestamp": "2026-12-04T10:05:00.000Z", "payload": payload}


def install_claude_fixture(home, root, name="5fb46ea4-0000-4000-8000-000000000001"):
    """The captured Claude session (+ its subagent logs), with `/proj` set to `root`."""
    target = claude_dir(home, root)
    text = (FIX / "claude" / "session.jsonl").read_text().replace('"/proj"', json.dumps(str(root)))
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{name}.jsonl").write_text(text)
    shutil.copytree(FIX / "claude" / "session" / "subagents", target / name / "subagents")
    return target / f"{name}.jsonl"


def install_codex_fixture(home, root, fixture, name="rollout-2026-12-04T10-00-00-fixture.jsonl"):
    text = (FIX / fixture).read_text().replace('"/proj"', json.dumps(str(root)))
    path = codex_day(home) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def only(result, provider):
    sessions = result[provider]["sessions"]
    assert len(sessions) == 1, result[provider]
    return sessions[0]


def run_cli(monkeypatch, capsys, root, home, *args):
    if not (root / "tagteam.yaml").exists():
        (root / "tagteam.yaml").write_text(
            "agents:\n  lead:\n    name: claude\n  reviewer:\n    name: codex\n")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HOME", str(home))
    from tagteam import state as state_mod
    monkeypatch.setattr(state_mod, "_cached_project_root", None, raising=False)   # resolved per test
    code = cli.context_command(list(args))
    return code, capsys.readouterr().out


# ------------------------------------------------------- Claude: captured log

class TestClaudeCaptured:
    def test_requests_and_tokens_equal_the_independent_count(self, env):
        root, home = env
        install_claude_fixture(home, root)
        s = only(agentlogs.summary(root, home), "claude")
        # 43 assistant lines carry usage; they are 19 distinct requestIds.
        assert s["totals"] == {"requests": 19, "input": 52, "output": 22919,
                               "cache_read": 2032173, "cache_write": 124898}
        assert s["models"] == {"claude-fable-5-2": s["totals"]}
        assert s["in_project"] is True and s["entrypoint"] == "cli"

    def test_context_is_the_last_request_and_has_no_percentage(self, env):
        root, home = env
        install_claude_fixture(home, root)
        s = only(agentlogs.summary(root, home), "claude")
        assert s["context"]["tokens"] == 151659
        assert s["context"]["window"] is None and s["context"]["percent"] is None
        assert any("no percentage" in n for n in s["notes"])

    def test_skills_available_used_and_never_used(self, env):
        root, home = env
        install_claude_fixture(home, root)
        sk = only(agentlogs.summary(root, home), "claude")["skills"]
        assert len(sk["available"]) == 65
        assert sk["used"] == {"superpowers:brainstorming": 1, "tagteam:handoff": 1}
        assert len(sk["never_used"]) == 63 and not set(sk["never_used"]) & set(sk["used"])

    def test_subagents_by_type_and_their_tokens_apart_from_the_main_thread(self, env):
        root, home = env
        install_claude_fixture(home, root)
        s = only(agentlogs.summary(root, home), "claude")
        assert sum(s["subagents"]["used"].values()) == 2 and s["subagents"]["used"]["Explore"] == 1
        assert s["subagents"]["files"] == 2
        assert s["subagents"]["totals"] == {"requests": 24, "input": 48, "output": 14956,
                                            "cache_read": 1045404, "cache_write": 100732}
        assert s["totals"]["requests"] == 19          # the main thread is unchanged by them


# ---------------------------------------------------- Claude: constructed logs

class TestClaudeRules:
    def test_one_request_on_four_lines_is_counted_once(self, env):
        root, home = env
        write(claude_dir(home, root) / "s.jsonl",
              [a_line("req-1", 10, 5, 100, 20, cwd=root)] * 4 + [a_line("req-2", 1, 2, 3, 4, cwd=root)])
        s = only(agentlogs.summary(root, home), "claude")
        assert s["totals"] == {"requests": 2, "input": 11, "output": 7,
                               "cache_read": 103, "cache_write": 24}
        assert s["context"]["tokens"] == 1 + 3 + 4

    def test_a_line_without_a_request_id_counts_on_its_own(self, env):
        root, home = env
        lone = a_line(None, 1, 1, cwd=root)
        write(claude_dir(home, root) / "s.jsonl", [lone, lone])
        assert only(agentlogs.summary(root, home), "claude")["totals"]["requests"] == 2

    def test_sidechain_lines_never_set_the_context(self, env):
        root, home = env
        write(claude_dir(home, root) / "s.jsonl",
              [a_line("r1", 100, 1, cwd=root), a_line("r2", 9000, 1, cwd=root, isSidechain=True)])
        s = only(agentlogs.summary(root, home), "claude")
        assert s["context"]["tokens"] == 100 and s["totals"]["requests"] == 1

    def test_no_skill_listing_means_unknown_not_zero(self, env):
        root, home = env
        write(claude_dir(home, root) / "s.jsonl",
              [a_line("r1", 1, 1, cwd=root, content=[tool("Skill", "t1", skill="alpha")])])
        s = only(agentlogs.summary(root, home), "claude")
        assert s["skills"] == {"available": None, "used": {"alpha": 1}, "never_used": None}
        assert any("available skills unknown" in n for n in s["notes"])
        assert "available unknown" in agentlogs.render_session(s)

    def test_the_latest_listing_wins_and_a_tool_call_is_counted_once(self, env):
        root, home = env
        call = a_line("r1", 1, 1, cwd=root, content=[tool("Skill", "t1", skill="b"),
                                                     tool("Agent", "t2", subagent_type="Explore")])
        write(claude_dir(home, root) / "s.jsonl",
              [listing(["a"], root), call, call, listing(["a", "b", "c"], root),
               {"type": "system", "subtype": "compact_boundary", "cwd": str(root)}])
        s = only(agentlogs.summary(root, home), "claude")
        assert s["skills"] == {"available": ["a", "b", "c"], "used": {"b": 1},
                               "never_used": ["a", "c"]}
        assert s["subagents"]["used"] == {"Explore": 1} and s["compactions"] == 1

    def test_an_interactive_session_is_preferred_over_a_newer_headless_one(self, env):
        root, home = env
        d = claude_dir(home, root)
        old = write(d / "interactive.jsonl", [a_line("r1", 5, 1, cwd=root)])
        new = write(d / "headless.jsonl", [a_line("r1", 7, 1, cwd=root, entrypoint="sdk-cli")])
        os.utime(old, (1_000_000, 1_000_000))
        os.utime(new, (2_000_000, 2_000_000))
        assert only(agentlogs.summary(root, home), "claude")["session_id"] == "interactive"
        both = agentlogs.summary(root, home, limit=5, include_headless=True)["claude"]["sessions"]
        assert [s["session_id"] for s in both] == ["headless", "interactive"]
        old.unlink()
        result = agentlogs.summary(root, home)
        assert only(result, "claude")["session_id"] == "headless"
        assert any("only headless" in n for n in result["claude"]["notes"])


# ------------------------------------------------------------------- Codex

class TestCodex:
    def test_captured_log_with_a_repeated_total(self, env):
        root, home = env
        install_codex_fixture(home, root, "codex-repeat.jsonl")
        s = only(agentlogs.summary(root, home), "codex")
        # 10 token_count events, one repeats the previous total: 9 requests.
        assert s["totals"] == {"requests": 9, "input": 411953 - 366080, "output": 4627,
                               "cache_read": 366080, "cache_write": 0}
        assert s["context"]["tokens"] == 60672 and s["context"]["window"] == 475000
        assert s["context"]["percent"] == 12.8
        assert [(lim["name"], lim["used_percent"], lim["window_minutes"]) for lim in s["limits"]] \
            == [("primary", 2.0, 300), ("secondary", 21.0, 10080)]
        assert s["limits"][0]["resets_at"] == agentlogs._iso(1795870085)

    def test_captured_log_with_a_model_switch(self, env):
        root, home = env
        install_codex_fixture(home, root, "codex-model-switch.jsonl")
        s = only(agentlogs.summary(root, home), "codex")
        assert s["models"] == {
            "gpt-6.1-sol": {"requests": 14, "input": 696466 - 616192, "output": 2539,
                            "cache_read": 616192, "cache_write": 0},
            "gpt-6.2-astra": {"requests": 35, "input": 4083439 - 3936896, "output": 5375,
                              "cache_read": 3936896, "cache_write": 0}}
        assert s["totals"] == {"requests": 49, "input": 4779905 - 4553088, "output": 7914,
                               "cache_read": 4553088, "cache_write": 0}
        assert s["context"] == {"tokens": 146015, "window": 258400, "percent": 56.5,
                                "as_of": s["context"]["as_of"]}

    EVENTS = [turn("model-a"),
              count((1000, 400, 10), 1000),
              count((2500, 1400, 30), 1500),
              count((2500, 1400, 30), 1500),            # the same total again
              count(None, None, info=False),           # no usage
              turn("model-b"),
              count((4500, 3000, 70), 2000),
              count((7000, 5200, 100), 2500, used=(55.0, 9.0))]

    def test_accounting_exact_numbers(self, env):
        """CONSTRUCTED. Adding snapshots together gives input 17,500; counting cached twice
        gives input 7,000; the running total as context gives 7,000 or 7,100. None is right."""
        root, home = env
        write(codex_day(home) / "rollout-a.jsonl", [meta(root)] + self.EVENTS)
        s = only(agentlogs.summary(root, home), "codex")
        assert s["totals"] == {"requests": 4, "input": 1800, "output": 100,
                               "cache_read": 5200, "cache_write": 0}
        assert s["models"] == {
            "model-a": {"requests": 2, "input": 1100, "output": 30, "cache_read": 1400, "cache_write": 0},
            "model-b": {"requests": 2, "input": 700, "output": 70, "cache_read": 3800, "cache_write": 0}}
        for field in ("requests", "input", "output", "cache_read", "cache_write"):
            assert sum(m[field] for m in s["models"].values()) == s["totals"][field]
        assert s["context"]["tokens"] == 2500 and s["context"]["percent"] == 25.0
        assert [lim["used_percent"] for lim in s["limits"]] == [55.0, 9.0]
        assert any("1 token event(s) carried no usage" in n for n in s["notes"])
        text = agentlogs.render_session(s)
        assert "2,500 of 10,000 tokens (25%)" in text
        assert "4 requests: 7,000 in (5,200 cached), 100 out" in text
        assert "5-hour 55% used" in text and "weekly 9% used" in text

    def test_a_falling_total_gives_no_per_model_split(self, env):
        """CONSTRUCTED: never seen in a real log."""
        root, home = env
        write(codex_day(home) / "rollout-a.jsonl",
              [meta(root)] + self.EVENTS + [count((3000, 1000, 20), 3000)])
        s = only(agentlogs.summary(root, home), "codex")
        assert s["models"] is None and any("went down" in n for n in s["notes"])
        assert s["totals"]["input"] == 2000 and s["totals"]["cache_read"] == 1000

    def test_no_event_with_usage_and_no_window(self, env):
        root, home = env
        write(codex_day(home) / "rollout-a.jsonl", [meta(root), count(None, None, info=False)])
        s = only(agentlogs.summary(root, home), "codex")
        assert s["totals"] is None and s["context"] is None and s["limits"]
        write(codex_day(home) / "rollout-a.jsonl", [meta(root), count((10, 0, 1), 10, window=0)])
        s = only(agentlogs.summary(root, home), "codex")
        assert s["context"]["tokens"] == 10 and s["context"]["percent"] is None

    def test_only_the_last_14_days_and_only_session_meta_first_lines(self, env):
        root, home = env
        old = home / ".codex" / "sessions" / "2020" / "01" / "01" / "rollout-old.jsonl"
        write(old, [meta(root), count((10, 0, 1), 10)])
        write(codex_day(home) / "rollout-nometa.jsonl", [count((10, 0, 1), 10), meta(root)])
        result = agentlogs.summary(root, home)
        assert result["codex"]["sessions"] == []
        assert any("session_meta" in n for n in result["codex"]["notes"])


# -------------------------------------------------- criterion 6: nothing leaks

def marker_logs(root):
    claude = [
        {"type": "user", "cwd": str(root), "gitBranch": MARK,
         "message": {"role": "user", "content": MARK + ' "usage"'}},
        {"type": "last-prompt", "lastPrompt": MARK + ' "tool_use"'},
        {"type": "attachment", "cwd": str(root), "rendered": MARK,
         "attachment": {"type": "skill_listing", "names": ["alpha", "beta"], "skillCount": 2,
                        "content": MARK, "digests": {MARK: MARK}}},
        a_line("r1", 10, 5, 1, 1, cwd=root, gitBranch=MARK, requestedModel=MARK, content=[
            {"type": "text", "text": MARK},
            {"type": "thinking", "thinking": MARK, "signature": MARK},
            tool("Bash", "t0", command=MARK, description=MARK),
            tool("Read", "t1", file_path="/" + MARK),
            tool("Skill", "t2", skill="alpha", args=MARK),
            tool("Agent", "t3", subagent_type="Explore", prompt=MARK, description=MARK),
            tool("Skill", "t4", skill=MARK + " free text\nwith a newline", args=MARK),
            tool("Agent", "t5", subagent_type={"nested": MARK}, prompt=MARK)]),
        {"type": "system", "subtype": "compact_boundary", "content": MARK, "cwd": str(root)},
    ]
    codex = [
        {"type": "session_meta", "timestamp": "2026-12-04T10:00:00.000Z",
         "payload": {"id": "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0001", "cwd": str(root),
                     "timestamp": "2026-12-04T10:00:00.000Z", "base_instructions": {"text": MARK},
                     "git": {"branch": MARK}}},
        {"type": "turn_context", "payload": {"model": "model-a", "summary": MARK, "cwd": "/" + MARK}},
        {"type": "response_item", "payload": {"type": "message", "content": MARK + ' "token_count"'}},
        count((100, 40, 5), 100),
    ]
    codex[-1]["payload"]["rate_limits"].update(plan_type=MARK, limit_id=MARK,
                                               credits={"balance": MARK})
    codex[-1]["payload"]["info"]["note"] = MARK
    return claude, codex


class TestNothingButNamesAndNumbersLeavesALog:
    def test_marker_appears_in_no_output(self, env, monkeypatch, capsys):
        root, home = env
        claude, codex = marker_logs(root)
        write(claude_dir(home, root) / "s.jsonl", claude)
        write(claude_dir(home, root) / "s" / "subagents" / "agent-1.jsonl", claude)
        write(codex_day(home) / "rollout-a.jsonl", codex)
        result = agentlogs.summary(root, home, limit=3, include_headless=True)
        c, x = only(result, "claude"), only(result, "codex")
        # the reader did read both logs (so the absence below means something)
        assert c["totals"]["requests"] == 1 and c["skills"]["used"] == {"alpha": 1, "unnamed": 1}
        assert c["subagents"]["used"] == {"Explore": 1, "unnamed": 1} and c["compactions"] == 1
        assert x["totals"]["requests"] == 1 and c["subagents"]["totals"]["requests"] == 1
        assert MARK not in json.dumps(result)
        for kwargs in ({}, {"skills": True}, {"all_lines": True}):
            assert MARK not in agentlogs.render(result, {"lead": "claude", "reviewer": "codex"}, **kwargs)
        for args in ((), ("--json",), ("--skills",), ("--all",), ("--all", "3")):
            code, out = run_cli(monkeypatch, capsys, root, home, *args)
            assert code == 0 and MARK not in out
            assert "no session log found" not in out and "model-a" in json.dumps(result)

    def test_the_fixture_reduction_script_drops_it_too(self, env):
        root, _home = env
        spec = importlib.util.spec_from_file_location("agentlogs_reduce", FIX / "reduce.py")
        reduce = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reduce)

        def keys(obj):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    yield k
                    yield from keys(v)
            elif isinstance(obj, list):
                for v in obj:
                    yield from keys(v)

        for provider, objs in zip(("claude", "codex"), marker_logs(root)):
            reduced = list(reduce.reduce_lines(provider, [json.dumps(o) for o in objs]))
            assert reduced, provider
            assert MARK not in "\n".join(reduced)
            assert str(root) not in "\n".join(reduced)            # cwd became a placeholder
            for line in reduced:
                assert set(keys(json.loads(line))) <= reduce.ALLOWED_KEYS

    def test_committed_fixtures_hold_only_allowlisted_keys(self):
        spec = importlib.util.spec_from_file_location("agentlogs_reduce", FIX / "reduce.py")
        reduce = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reduce)
        for path in FIX.rglob("*.jsonl"):
            provider = "codex" if path.name.startswith("codex") else "claude"
            lines = path.read_text().splitlines()
            # reducing a fixture again changes nothing: it holds nothing the script would drop
            assert [json.loads(x) for x in reduce.reduce_lines(provider, lines)] \
                == [json.loads(x) for x in lines], path


# ---------------------------------------------------- criterion 7: fail soft

class TestFailSoft:
    @pytest.mark.parametrize("lines, expect_unparsed", [
        (["{\"type\": \"assistant\", \"message\": {\"usage\": {\"input_tok"], 1),      # truncated
        (["this is not json but says \"usage\""], 1),
        (["[1, 2, \"usage\"]", "\"usage\"", "null"], 2),
        ([json.dumps({"type": "brand-new-kind", "usage": {"x": 1}})], 0),
        ([json.dumps({"type": "assistant", "message": {"usage_v2": {"input_tokens": 1}, "note": "usage"}})], 0),
        ([json.dumps({"type": "assistant", "message": "usage"}),
          json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": "9", "output_tokens": 1}}}),
          json.dumps({"type": "assistant", "message": {"usage": [], "content": [None, 3, {"type": "tool_use"}]}})], 0),
        ([], 0),
    ])
    def test_claude_shapes(self, env, monkeypatch, capsys, lines, expect_unparsed):
        root, home = env
        good = a_line("r1", 1, 1, cwd=root)
        write(claude_dir(home, root) / "s.jsonl", [good] + lines)
        s = only(agentlogs.summary(root, home), "claude")
        assert s["unparsed_lines"] == expect_unparsed
        assert s["totals"]["requests"] == 1
        code, _out = run_cli(monkeypatch, capsys, root, home)
        assert code == 0

    def test_a_log_with_no_usable_line_is_a_note_not_an_error(self, env, monkeypatch, capsys):
        root, home = env
        write(claude_dir(home, root) / "s.jsonl",
              [{"type": "assistant", "cwd": str(root), "message": {"usage_v2": {}, "x": "usage"}}])
        (claude_dir(home, root) / "empty.jsonl").write_text("")
        result = agentlogs.summary(root, home)
        s = only(result, "claude")
        assert s["totals"] is None and s["context"] is None
        assert any("no token usage" in n for n in s["notes"])
        assert any("carried no readable usage" in n for n in s["notes"])
        code, out = run_cli(monkeypatch, capsys, root, home)
        assert code == 0 and "tokens    none found" in out

    def test_codex_shapes(self, env):
        root, home = env
        write(codex_day(home) / "rollout-a.jsonl", [
            meta(root), "{\"type\": \"event_msg\", \"payload\": {\"type\": \"token_count\"",
            {"type": "event_msg", "payload": "token_count"},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": 7},
                                              "rate_limits": {"primary": "x", "secondary": {"used_percent": "9"}}}},
            {"type": "turn_context", "payload": {"model": 12}},
            count((10, 20, 1), 10)])                 # cached > input: not subtracted, noted
        s = only(agentlogs.summary(root, home), "codex")
        assert s["unparsed_lines"] == 1
        assert s["totals"] == {"requests": 1, "input": 10, "output": 1, "cache_read": 20, "cache_write": 0}
        assert s["models"] == {"unknown": s["totals"]}
        assert any("cached input exceeded input" in n for n in s["notes"])

    def test_an_over_long_line_is_skipped_and_counted(self, env, monkeypatch):
        root, home = env
        monkeypatch.setattr(agentlogs, "MAX_LINE", 1500)
        big = a_line("big", 999, 999, cwd=root, padding="x" * 5000)
        write(claude_dir(home, root) / "s.jsonl",
              [a_line("r1", 1, 1, cwd=root), big, a_line("r2", 2, 2, cwd=root)])
        s = only(agentlogs.summary(root, home), "claude")
        assert s["unparsed_lines"] == 1 and s["totals"]["requests"] == 2
        assert s["totals"]["input"] == 3 and s["partial"] is None


# ------------------------------------------- criterion 8: the guard, by level

def finished(fn, seconds=10):
    """Run `fn` in a thread; fail instead of hanging if it blocks."""
    box = {}
    worker = threading.Thread(target=lambda: box.setdefault("value", fn()), daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), "the reader blocked"
    return box["value"]


def opened_logs(monkeypatch):
    names, real = [], agentlogs._open_log

    def spy(dir_fd, name):
        names.append(name)
        return real(dir_fd, name)
    monkeypatch.setattr(agentlogs, "_open_log", spy)
    return names


class TestGuard:
    def test_symlinked_log_fifo_and_directory_in_place_of_a_log(self, env, tmp_path):
        root, home = env
        d = claude_dir(home, root)
        real = write(tmp_path / "elsewhere" / "real.jsonl", [a_line("r1", 1, 1, cwd=root)])
        d.mkdir(parents=True)
        (d / "link.jsonl").symlink_to(real)
        os.mkfifo(d / "fifo.jsonl")
        (d / "dir.jsonl").mkdir()
        day = codex_day(home)
        day.mkdir(parents=True)
        (day / "rollout-link.jsonl").symlink_to(write(tmp_path / "elsewhere" / "r.jsonl", [meta(root)]))
        os.mkfifo(day / "rollout-fifo.jsonl")
        (day / "rollout-dir.jsonl").mkdir()
        result = finished(lambda: agentlogs.summary(root, home))
        assert result["claude"]["sessions"] == [] and result["codex"]["sessions"] == []
        assert any("a symlink or not a regular file" in n for n in result["claude"]["notes"])
        assert any("a symlink or not a regular file" in n for n in result["codex"]["notes"])

    def test_the_guarded_open_itself_refuses_them_without_blocking(self, env, tmp_path):
        """The listing filters by lstat; the open must hold by itself too (a file can be
        swapped between the two)."""
        root, home = env
        d = claude_dir(home, root)
        d.mkdir(parents=True)
        (d / "link.jsonl").symlink_to(write(tmp_path / "real.jsonl", [a_line("r1", 1, 1, cwd=root)]))
        os.mkfifo(d / "fifo.jsonl")
        (d / "dir.jsonl").mkdir()
        fd = os.open(d, os.O_RDONLY)
        try:
            for name in ("link.jsonl", "fifo.jsonl", "dir.jsonl", "missing.jsonl"):
                assert finished(lambda n=name: agentlogs._open_log(fd, n)) is None
        finally:
            os.close(fd)
        session = {"home": str(home), "parts": (".claude", "projects", d.name), "name": "fifo.jsonl",
                   "session_id": "fifo", "mtime": 0}
        out = finished(lambda: agentlogs.read_claude(session, root))
        assert out["totals"] is None and any("not a regular file" in n for n in out["notes"])
        day = codex_day(home)
        day.mkdir(parents=True)
        os.mkfifo(day / "rollout-fifo.jsonl")
        fd = os.open(day, os.O_RDONLY)
        try:        # what the Codex first-line probe does with a FIFO it was handed
            assert finished(lambda: agentlogs._open_log(fd, "rollout-fifo.jsonl")) is None
        finally:
            os.close(fd)

    LEVELS = {
        "claude": [(".claude",), (".claude", "projects"), (".claude", "projects", "<enc>")],
        "codex": [(".codex",), (".codex", "sessions"), (".codex", "sessions", "<y>"),
                  (".codex", "sessions", "<y>", "<m>"), (".codex", "sessions", "<y>", "<m>", "<d>")],
    }

    @pytest.mark.parametrize("provider, depth", [("claude", 0), ("claude", 1), ("claude", 2),
                                                 ("codex", 0), ("codex", 1), ("codex", 2),
                                                 ("codex", 3), ("codex", 4)])
    def test_a_symlinked_directory_at_any_level_is_not_followed(self, env, tmp_path, monkeypatch,
                                                                provider, depth):
        root, home = env
        real_home = tmp_path / "real-home"
        if provider == "claude":
            log = write(claude_dir(real_home, root) / "s.jsonl", [a_line("r1", 1, 1, cwd=root)])
        else:
            log = write(codex_day(real_home) / "rollout-a.jsonl", [meta(root), count((10, 0, 1), 10)])
        chain = log.parent.relative_to(real_home).parts
        level = chain[:depth + 1]
        assert len(level) == len(self.LEVELS[provider][depth])
        # sanity: the same tree, not linked, IS found
        assert len(agentlogs.summary(root, real_home)[provider]["sessions"]) == 1
        link = home.joinpath(*level)
        link.parent.mkdir(parents=True, exist_ok=True)
        if depth:           # real directories above the link
            pass
        link.symlink_to(real_home.joinpath(*level), target_is_directory=True)
        assert (home.joinpath(*chain) / log.name).exists()       # reachable through the link
        names = opened_logs(monkeypatch)
        result = agentlogs.summary(root, home)
        assert result[provider]["sessions"] == []
        assert names == []                                        # nothing behind the link opened
        assert any("is a symlink: not followed" in n and "/".join(level) in n
                   for n in result[provider]["notes"]), result[provider]["notes"]

    def test_a_symlinked_subagents_directory_is_not_followed(self, env, tmp_path, monkeypatch):
        root, home = env
        d = claude_dir(home, root)
        write(d / "s.jsonl", [a_line("r1", 1, 1, cwd=root)])
        decoy = write(tmp_path / "decoy" / "agent-1.jsonl", [a_line("x", 500, 500, cwd=root)])
        (d / "s").mkdir()
        (d / "s" / "subagents").symlink_to(decoy.parent, target_is_directory=True)
        names = opened_logs(monkeypatch)
        s = only(agentlogs.summary(root, home), "claude")
        assert names == ["s.jsonl"]
        assert s["subagents"]["totals"] is None and s["subagents"]["files"] == 0
        assert any("subagents/ is a symlink" in n for n in s["notes"])
        # and the session directory itself
        (d / "s" / "subagents").unlink()
        (d / "s").rmdir()
        (d / "s").symlink_to(tmp_path / "decoy-session", target_is_directory=True)
        write(tmp_path / "decoy-session" / "subagents" / "agent-1.jsonl", [a_line("x", 5, 5, cwd=root)])
        s = only(agentlogs.summary(root, home), "claude")
        assert s["subagents"]["totals"] is None
        assert any("session directory is a symlink" in n for n in s["notes"])

    @pytest.mark.parametrize("provider", ["claude", "codex"])
    def test_replacing_a_parent_after_it_was_verified_cannot_redirect_the_open(
            self, env, tmp_path, monkeypatch, provider):
        root, home = env
        decoy_home = tmp_path / "decoy-home"
        if provider == "claude":
            log = write(claude_dir(home, root) / "s.jsonl", [a_line("r1", 11, 1, cwd=root)])
            write(claude_dir(decoy_home, root) / "s.jsonl", [a_line("r1", 99999, 1, cwd=root)])
        else:
            log = write(codex_day(home) / "rollout-a.jsonl", [meta(root), count((11, 0, 1), 11)])
            write(codex_day(decoy_home) / "rollout-a.jsonl",
                  [meta(root, sid="decoy-session-id"), count((99999, 0, 1), 99999)])
        parent = log.parent
        decoy_parent = decoy_home / parent.relative_to(home)
        real, swaps = agentlogs._list, []

        def list_then_swap(dir_fd, notes, where):
            found = real(dir_fd, notes, where)
            if not swaps and log.name in found[1]:     # the log's directory was just listed:
                parent.rename(tmp_path / "moved-away")  # every open from here on comes after
                parent.symlink_to(decoy_parent, target_is_directory=True)
                swaps.append(where)
            return found
        monkeypatch.setattr(agentlogs, "_list", list_then_swap)
        sessions = agentlogs.summary(root, home)[provider]["sessions"]
        assert swaps and parent.is_symlink()
        assert (parent / log.name).read_text() != (tmp_path / "moved-away" / log.name).read_text()
        seen = [s["totals"]["input"] for s in sessions if s["totals"]]
        assert 99999 not in seen             # never the decoy's numbers
        assert "decoy-session-id" not in json.dumps(sessions)     # nor its first line
        assert seen in ([11], [])            # the verified directory's log, or nothing

    def test_a_first_line_over_the_line_ceiling_does_not_match(self, env, monkeypatch):
        root, home = env
        big = meta(root)
        big["payload"]["base_instructions"] = "x" * 5000
        write(codex_day(home) / "rollout-a.jsonl", [big, count((10, 0, 1), 10)])
        assert len(agentlogs.summary(root, home)["codex"]["sessions"]) == 1
        monkeypatch.setattr(agentlogs, "MAX_LINE", 1000)
        result = agentlogs.summary(root, home)
        assert result["codex"]["sessions"] == []
        assert any("not matched" in n for n in result["codex"]["notes"])

    def test_without_the_capability_no_log_is_opened(self, env, monkeypatch, capsys):
        """The reviewer's ruling (plan round 3): no path-based fallback."""
        root, home = env
        install_claude_fixture(home, root)
        install_codex_fixture(home, root, "codex-repeat.jsonl")
        monkeypatch.setattr(agentlogs, "anchored", lambda: False)

        def refuse(*a, **k):
            raise AssertionError("opened something without the capability")
        monkeypatch.setattr(agentlogs, "_open_dir", refuse)
        monkeypatch.setattr(agentlogs, "_open_log", refuse)
        result = agentlogs.summary(root, home)
        for provider in ("claude", "codex"):
            assert result[provider]["sessions"] == []
            assert any("not read" in n for n in result[provider]["notes"])
        session = {"home": str(home), "parts": (".claude",), "name": "x.jsonl", "session_id": "x", "mtime": 0}
        assert agentlogs.read_claude(session)["totals"] is None
        assert agentlogs.read_codex(session)["totals"] is None
        code, out = run_cli(monkeypatch, capsys, root, home)
        assert code == 0 and "session logs not read" in out


# --------------------------------------------- criterion 9: project matching

class TestProjectMatching:
    def test_inside_is_by_component(self):
        roots = agentlogs._roots("/a/proj")
        assert agentlogs._inside("/a/proj", roots) and agentlogs._inside("/a/proj/sub/x", roots)
        assert agentlogs._inside("/a/proj/", roots) and agentlogs._inside("/a/proj/sub/..", roots)
        for other in ("/a/proj-2", "/a/proj2/sub", "/a/pro", "/a", "proj", "", None, 7, "/b/a/proj"):
            assert not agentlogs._inside(other, roots), other

    def test_a_matching_directory_whose_sessions_say_another_cwd_is_skipped(self, env):
        root, home = env
        d = claude_dir(home, root)
        write(d / "other.jsonl", [a_line("r1", 1, 1, cwd="/somewhere/else")])
        write(d / "sibling.jsonl", [a_line("r1", 1, 1, cwd=str(root) + "-2")])
        write(d / "nocwd.jsonl", [{"type": "assistant", "requestId": "r", "message": {
            "usage": {"input_tokens": 1, "output_tokens": 1}}}])
        result = agentlogs.summary(root, home, limit=5)
        assert result["claude"]["sessions"] == []
        assert any("3 log(s)" in n and "skipped" in n for n in result["claude"]["notes"])
        write(d / "sub.jsonl", [a_line("r1", 1, 1, cwd=root / "pkg")])
        assert only(agentlogs.summary(root, home, limit=5), "claude")["session_id"] == "sub"

    def test_codex_sibling_with_the_same_string_prefix_does_not_match(self, env):
        root, home = env
        write(codex_day(home) / "rollout-sibling.jsonl", [meta(str(root) + "-2"), count((10, 0, 1), 10)])
        write(codex_day(home) / "rollout-other.jsonl", [meta("/somewhere/else"), count((10, 0, 1), 10)])
        assert agentlogs.summary(root, home)["codex"]["sessions"] == []
        write(codex_day(home) / "rollout-sub.jsonl", [meta(root / "pkg"), count((10, 0, 1), 10)])
        assert len(agentlogs.summary(root, home)["codex"]["sessions"]) == 1

    def test_the_encoded_directory_name(self):
        assert agentlogs.encoded_project_dir("/Users/a.b/my_proj-1") == "-Users-a-b-my-proj-1"


# ------------------------------------------------ criterion 12: partial logs

class TestPartial:
    def claude_log(self, env):
        root, home = env
        first = [listing(["a", "b"], root),
                 a_line("r1", 100, 10, cwd=root, content=[tool("Skill", "t1", skill="a")])]
        later = [a_line("r2", 900, 50, 5000, cwd=root, content=[tool("Skill", "t2", skill="b")])]
        path = write(claude_dir(home, root) / "s.jsonl", first + later)
        cut = len("".join(json.dumps(o) + "\n" for o in first)) + 40    # inside the later line
        return root, home, path, cut

    def test_a_later_request_beyond_the_ceiling(self, env):
        root, home, path, cut = self.claude_log(env)
        s = only(agentlogs.summary(root, home, max_bytes=cut), "claude")
        assert s["partial"] == {"bytes_read": cut, "bytes_total": path.stat().st_size}
        assert s["context"] is None
        assert s["skills"]["available"] is None and s["skills"]["never_used"] is None
        assert s["skills"]["used"] == {"a": 1}
        assert s["totals"] == {"requests": 1, "input": 100, "output": 10,
                               "cache_read": 0, "cache_write": 0}
        assert s["unparsed_lines"] == 0               # the cut line is not a bad line
        text = agentlogs.render_session(s)
        assert "partial: read the first" in text and "counts are at least" in text
        assert "at least 1 requests" in text and "context " not in text.replace("context and", "")
        assert json.loads(json.dumps(s)) == s

    def test_the_same_log_read_whole(self, env):
        root, home, _path, _cut = self.claude_log(env)
        s = only(agentlogs.summary(root, home), "claude")
        assert s["partial"] is None and s["context"]["tokens"] == 5900
        assert s["totals"]["requests"] == 2 and s["skills"]["never_used"] == []
        assert "at least" not in agentlogs.render_session(s)

    def test_codex_partial_hides_context_and_limits(self, env):
        root, home = env
        first = [meta(root), turn("model-a"), count((1000, 400, 10), 1000)]
        path = write(codex_day(home) / "rollout-a.jsonl", first + [count((9000, 400, 10), 8000)])
        cut = len("".join(json.dumps(o) + "\n" for o in first)) + 10
        s = only(agentlogs.summary(root, home, max_bytes=cut), "codex")
        assert s["partial"] == {"bytes_read": cut, "bytes_total": path.stat().st_size}
        assert s["context"] is None and s["limits"] is None
        assert s["totals"]["input"] == 600 and s["totals"]["requests"] == 1
        whole = only(agentlogs.summary(root, home), "codex")
        assert whole["context"]["tokens"] == 8000 and whole["limits"] and whole["partial"] is None

    def test_a_session_still_being_written_is_not_partial(self, env):
        root, home = env
        path = write(claude_dir(home, root) / "s.jsonl", [a_line("r1", 1, 1, cwd=root)])
        with path.open("a") as fh:
            fh.write('{"type": "assistant", "message": {"usage": {"input_tok')   # no newline yet
        s = only(agentlogs.summary(root, home), "claude")
        assert s["partial"] is None and s["unparsed_lines"] == 1 and s["totals"]["requests"] == 1


# ------------------------------------------- impl review round 1: regressions

class TestReviewRoundOne:
    def test_codex_log_replaced_by_another_projects_between_probe_and_read(self, env, monkeypatch):
        """1. Membership is what the summarized descriptor's own first line says."""
        root, home = env
        stale = write(codex_day(home) / "rollout-new.jsonl", [meta(root), count((11, 0, 1), 11)])
        good = write(codex_day(home) / "rollout-old.jsonl",
                     [meta(root, sid="good-session"), count((22, 0, 2), 22)])
        os.utime(good, (1_000_000, 1_000_000))
        real = agentlogs.codex_sessions

        def discover_then_replace(*a, **k):
            found = real(*a, **k)
            assert [f["name"] for f in found] == ["rollout-new.jsonl", "rollout-old.jsonl"]
            write(stale, [meta("/another/project", sid="other-project"), count((99999, 0, 9), 99999)])
            return found
        monkeypatch.setattr(agentlogs, "codex_sessions", discover_then_replace)
        result = agentlogs.summary(root, home)
        s = only(result, "codex")                      # went on to the next matching one
        assert s["session_id"] == "good-session" and s["totals"]["input"] == 22
        assert "99999" not in json.dumps(result) and "other-project" not in json.dumps(result)
        assert any("1 Codex log(s) no longer say" in n for n in result["codex"]["notes"])

    def test_codex_identity_comes_from_the_first_line_only(self, env):
        root, home = env
        write(codex_day(home) / "rollout-a.jsonl",
              [meta(root, sid="first"), count((10, 0, 1), 10), meta("/another/project", sid="later")])
        assert only(agentlogs.summary(root, home), "codex")["session_id"] == "first"
        session = agentlogs.codex_sessions(root, home)[0]
        write(codex_day(home) / "rollout-a.jsonl",
              ["not json", meta(root, sid="second-line"), count((10, 0, 1), 10)])
        one = agentlogs.read_codex(session, root)
        assert one["in_project"] is None and one["session_id"] is None
        assert agentlogs.summary(root, home)["codex"]["sessions"] == []

    def test_all_30_returns_30_matching_sessions(self, env):
        """2. No silent cutoff."""
        root, home = env
        for i in range(30):
            path = write(claude_dir(home, root) / f"s{i:02d}.jsonl", [a_line("r", i + 1, 1, cwd=root)])
            os.utime(path, (1_000_000 + i, 1_000_000 + i))
        sessions = agentlogs.summary(root, home, limit=30, include_headless=True)["claude"]["sessions"]
        assert [s["session_id"] for s in sessions] == [f"s{i:02d}" for i in range(29, -1, -1)]

    def test_an_interactive_session_behind_26_newer_headless_runs_is_found(self, env):
        root, home = env
        d = claude_dir(home, root)
        old = write(d / "interactive.jsonl", [a_line("r", 5, 1, cwd=root)])
        os.utime(old, (1_000_000, 1_000_000))
        for i in range(26):
            path = write(d / f"headless{i:02d}.jsonl", [a_line("r", 7, 1, cwd=root, entrypoint="sdk-cli")])
            os.utime(path, (2_000_000 + i, 2_000_000 + i))
        result = agentlogs.summary(root, home)
        assert only(result, "claude")["session_id"] == "interactive"
        assert not any("only headless" in n for n in result["claude"]["notes"])

    def test_metadata_on_a_line_without_a_marker(self, env):
        """3. cwd, start time and entrypoint come from an ordinary first line."""
        root, home = env
        first = {"type": "user", "cwd": str(root), "timestamp": "2026-12-04T08:00:00.000Z",
                 "entrypoint": "sdk-cli", "message": {"role": "user", "content": "hello"}}
        usage = {"type": "assistant", "requestId": "r1", "timestamp": "2026-12-04T09:30:00.000Z",
                 "message": {"model": "model-a", "usage": {"input_tokens": 3, "output_tokens": 4}}}
        write(claude_dir(home, root) / "s.jsonl", [first, usage])
        result = agentlogs.summary(root, home, include_headless=True)
        s = only(result, "claude")
        assert s["in_project"] is True and s["totals"]["requests"] == 1
        assert s["started_at"] == "2026-12-04T08:00:00.000Z"       # not the first usage time
        assert s["entrypoint"] == "sdk-cli"
        assert s["context"]["as_of"] == "2026-12-04T09:30:00.000Z"
        assert "hello" not in json.dumps(result)

    def test_metadata_split_over_several_marker_less_lines(self, env):
        root, home = env
        write(claude_dir(home, root) / "s.jsonl", [
            {"type": "mode", "mode": "normal"},
            {"type": "user", "timestamp": "2026-12-04T08:00:00.000Z"},
            "a broken line with no marker",
            {"type": "user", "cwd": str(root)},
            {"type": "user", "entrypoint": "cli"},
            {"type": "assistant", "requestId": "r1",
             "message": {"usage": {"input_tokens": 3, "output_tokens": 4}}}])
        s = only(agentlogs.summary(root, home), "claude")
        assert (s["started_at"], s["entrypoint"]) == ("2026-12-04T08:00:00.000Z", "cli")
        assert s["unparsed_lines"] == 1

    def test_a_truncated_subagent_log_under_a_complete_parent(self, env):
        """4. The child's tokens are a lower bound and say so; the parent's context stays."""
        root, home = env
        d = claude_dir(home, root)
        parent = write(d / "s.jsonl", [a_line("r1", 100, 10, cwd="/p")])
        (d / "s.jsonl").write_text(json.dumps(a_line("r1", 100, 10, cwd=root)) + "\n")
        child_lines = [a_line(f"c{i}", 10, 1, cwd=root) for i in range(40)]
        child = write(d / "s" / "subagents" / "agent-1.jsonl", child_lines)
        ceiling = (d / "s.jsonl").stat().st_size + len(json.dumps(child_lines[0])) * 3
        assert parent.stat().st_size < ceiling < child.stat().st_size
        s = only(agentlogs.summary(root, home, max_bytes=ceiling), "claude")
        assert s["partial"] is None and s["context"]["tokens"] == 100
        assert s["subagents"]["partial"] is True
        assert 0 < s["subagents"]["totals"]["requests"] < 40
        text = agentlogs.render_session(s)
        assert "context   100 tokens" in text
        assert "at least: a subagent log is over the size ceiling" in text
        assert "tokens    1 requests" in text                   # the main thread is not "at least"
        whole = only(agentlogs.summary(root, home), "claude")
        assert whole["subagents"]["partial"] is False and whole["subagents"]["totals"]["requests"] == 40
        assert "at least" not in agentlogs.render_session(whole)

    @pytest.mark.parametrize("name", ["..jsonl", "...jsonl", ".hidden.jsonl", "a b.jsonl"])
    def test_a_session_file_whose_stem_is_not_a_plain_id(self, env, monkeypatch, name):
        """5. '.' and '..' are never opened as the session directory."""
        root, home = env
        d = claude_dir(home, root)
        write(d / name, [a_line("r1", 1, 1, cwd=root)])
        trap = [a_line("x", 77777, 1, cwd=root)]
        write(d / "subagents" / "agent-1.jsonl", trap)               # what '.' would reach
        write(d.parent / "subagents" / "agent-1.jsonl", trap)        # what '..' would reach
        dirs, real = [], agentlogs._open_dir

        def spy(component, dir_fd=None):
            dirs.append(component)
            return real(component, dir_fd=dir_fd)
        monkeypatch.setattr(agentlogs, "_open_dir", spy)
        s = only(agentlogs.summary(root, home), "claude")
        assert s["totals"]["requests"] == 1 and s["session_id"] is None
        assert s["subagents"]["totals"] is None and s["subagents"]["files"] == 0
        assert "77777" not in json.dumps(s)
        assert not {".", "..", "subagents"} & set(dirs)
        assert any("not a plain id" in n for n in s["notes"])


# ------------------------------------------------------- the command itself

class TestContextCommand:
    def test_text_output_for_both_agents(self, env, monkeypatch, capsys):
        root, home = env
        install_claude_fixture(home, root)
        install_codex_fixture(home, root, "codex-repeat.jsonl")
        code, out = run_cli(monkeypatch, capsys, root, home)
        assert code == 0
        assert "claude (lead)   session 5fb46ea4, last activity " in out
        assert "context   151,659 tokens (window size not in Claude's log)" in out
        assert "tokens    19 requests: 52 in, 22.9k out, 2.0M cache read, 124.9k cache write" in out
        assert "models    claude-fable-5-2 19" in out
        assert "skills    65 available, 2 used (" in out and "63 never used" in out
        assert "apart from the main thread" in out
        assert "codex (reviewer)   session " in out
        assert "context   60,672 of 475,000 tokens (13%)" in out
        assert "tokens    9 requests: 412k in (366.1k cached), 4,627 out" in out
        assert "limits    5-hour 2% used, resets " in out and "weekly 21% used" in out
        assert "$" not in out

    @pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
    def test_times_are_shown_in_the_machines_zone(self, monkeypatch):
        """The zone is the machine's, whatever it is (CI runs in UTC), so pin one here."""
        try:
            monkeypatch.setenv("TZ", "America/Los_Angeles")
            time.tzset()
            assert agentlogs._local("2020-01-15T15:33:00Z") == "Jan 15 7:33 AM PST"
            assert agentlogs._local("2020-07-15T15:33:00+00:00") == "Jul 15 8:33 AM PDT"
            monkeypatch.setenv("TZ", "UTC")
            time.tzset()
            assert agentlogs._local("2020-01-15T15:33:00Z") == "Jan 15 3:33 PM UTC"
            assert agentlogs._local(None) == "unknown" and agentlogs._local("not a time") == "unknown"
        finally:
            monkeypatch.undo()
            time.tzset()

    def test_json_all_and_skills(self, env, monkeypatch, capsys):
        root, home = env
        install_claude_fixture(home, root)
        code, out = run_cli(monkeypatch, capsys, root, home, "--json")
        data = json.loads(out)
        assert code == 0 and data["claude"]["sessions"][0]["totals"]["requests"] == 19
        assert data["codex"]["sessions"] == []
        code, out = run_cli(monkeypatch, capsys, root, home, "--all", "2")
        assert code == 0 and out.splitlines()[0].startswith("claude (lead)")
        assert "19 requests" in out.splitlines()[0]
        code, out = run_cli(monkeypatch, capsys, root, home, "--skills")
        assert "    never used: " in out and "    available: " in out

    def test_no_session_is_one_line_and_exit_0(self, env, monkeypatch, capsys):
        root, home = env
        code, out = run_cli(monkeypatch, capsys, root, home)
        assert code == 0
        assert "claude (lead)   no session log found for this project (looked in ~/.claude/projects/" in out
        assert "codex (reviewer)   no session log found for this project (looked in ~/.codex/sessions" in out

    def test_bad_argument_and_help(self, env, monkeypatch, capsys):
        root, home = env
        assert run_cli(monkeypatch, capsys, root, home, "--nope")[0] == 2
        code, out = run_cli(monkeypatch, capsys, root, home, "--help")
        assert code == 0 and "usage: tagteam context" in out

    def test_same_provider_in_both_roles_is_labelled_by_provider_only(self):
        assert agentlogs._label("claude", {"lead": "claude", "reviewer": "claude"}) == "claude"
        assert agentlogs._label("claude", {"lead": "claude", "reviewer": "codex"}) == "claude (lead)"
        assert agentlogs._label("codex", {"lead": "claude", "reviewer": "codex"}) == "codex (reviewer)"
        assert agentlogs._label("codex", None) == "codex"

    def test_it_is_a_read_command_and_writes_nothing(self, env, monkeypatch, capsys):
        root, home = env
        for rest in ([], ["--json"], ["--all", "3"], ["--skills"]):
            assert cli.read_only_refusal(["context"] + rest) is None
        assert ("context", None) in cli._read_only_summary()
        install_claude_fixture(home, root)
        install_codex_fixture(home, root, "codex-model-switch.jsonl")
        (root / ".tagteam").mkdir()
        (root / "tagteam.yaml").write_text("agents:\n  lead:\n    name: claude\n  reviewer:\n    name: codex\n")

        def snapshot():
            return {str(p): (p.lstat().st_mtime_ns, p.lstat().st_size)
                    for base in (home, root) for p in [base, *base.rglob("*")]}
        before = snapshot()
        monkeypatch.setenv("TAGTEAM_READ_ONLY", "1")
        for args in ((), ("--json",), ("--all",), ("--skills",)):
            code, _out = run_cli(monkeypatch, capsys, root, home, *args)
            assert code == 0
        assert snapshot() == before

    def test_the_module_imports_nothing_else_from_tagteam(self):
        source = (Path(agentlogs.__file__)).read_text()
        assert "import tagteam" not in source and "from tagteam" not in source
        assert "from ." not in source
