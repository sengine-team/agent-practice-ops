"""Tests of opt-in usage views and the evidence each host reports."""

from __future__ import annotations

import json
from argparse import ArgumentParser
from dataclasses import asdict
from pathlib import Path

import pytest
from agent_ops import cli
from agent_ops.usage_breakdowns import (
    ContextObservation,
    ModelUsage,
    SessionUsage,
    UsageTotals,
    classify_role,
    group_activity,
    group_context,
    group_usage,
)
from agent_ops.usage_events import decode_activity
from agent_ops.usage_views import (
    BreakdownSelection,
    add_breakdown_flags,
    breakdown_section,
    render_breakdowns,
)


def _message(
    kind: str, content: object, *, role_key: str = "type", **fields: object
) -> dict[str, object]:
    return {role_key: kind, "message": {"content": content, **fields}}


def _tool(call_id: str, name: str, **fields: object) -> dict[str, object]:
    return {"type": "tool_use", "id": call_id, "name": name, **fields}


def test_claude_streamed_tools_and_tool_results() -> None:
    skill = _tool("use-1", "Skill", input={"skill": "writing-python:writing-python"})
    activity = decode_activity(
        "claude",
        [
            {"type": "user", "uuid": "prompt-1", "message": {"content": "Review"}},
            _message("assistant", [skill], id="model-1"),
            _message("assistant", [skill, _tool("use-2", "Read")], id="model-1"),
            _message("user", [{"type": "tool_result", "tool_use_id": "use-2"}]),
        ],
    )

    assert [(p.turn_id, p.text) for p in activity.prompts] == [("prompt-1", "Review")]
    assert [(t.call_id, t.name, t.turn_id, t.skill) for t in activity.tools] == [
        ("use-1", "Skill", "prompt-1", "writing-python:writing-python"),
        ("use-2", "Read", "prompt-1", ""),
    ]


def _codex(source: str, kind: str, **fields: object) -> dict[str, object]:
    return {"type": source, "payload": {"type": kind, **fields}}


@pytest.mark.parametrize("with_turn_ids", [True, False])
def test_codex_prompt_pairs_and_namespaced_tool_identity(with_turn_ids: bool) -> None:
    prompt = "Check [$example](skill://sample/example)"
    raw_prompt = _codex("response_item", "message", role="user", content=prompt)
    event = _codex("event_msg", "user_message", message=prompt)
    call = _codex(
        "response_item",
        "function_call",
        call_id="call-1",
        namespace="mcp__example.",
        name="search",
        arguments="{}",
    )
    first = "turn-1" if with_turn_ids else ""
    second = "turn-2" if with_turn_ids else ""
    activity = decode_activity(
        "codex",
        [
            _codex(
                "response_item",
                "message",
                role="user",
                content="<environment_context>ignore",
            ),
            _codex("event_msg", "task_started", turn_id=first),
            raw_prompt,
            event,
            call,
            call,
            _codex("response_item", "function_call_output", call_id="call-1"),
            _codex("event_msg", "task_started", turn_id=second),
            event,
            raw_prompt,
            _codex("response_item", "custom_tool_call", name="patch"),
        ],
    )

    turns = [first or "prompt:1", second or "prompt:2"]
    assert [(p.turn_id, p.skills) for p in activity.prompts] == [
        (turn, ("sample/example",)) for turn in turns
    ]
    assert [t.turn_id for t in activity.tools] == turns
    assert [t.name for t in activity.tools] == ["mcp__example.search", "patch"]


def test_agy_step_replay_preserves_distinct_calls_at_same_step() -> None:
    response = {
        "type": "PLANNER_RESPONSE",
        "step_index": 2,
        "tool_calls": [
            {"name": "activate_skill", "args": {"skill_name": "review"}},
            {"name": "read_file"},
            {"name": "read_file"},
            {},
        ],
    }
    request = "<USER_REQUEST>Inspect</USER_REQUEST>"
    prompt = {"type": "USER_INPUT", "step_index": 1, "content": request}
    activity = decode_activity("agy", [prompt, response, response])

    assert [(p.text, p.turn_id) for p in activity.prompts] == [("Inspect", "step:1")]
    assert [t.name for t in activity.tools] == [
        "activate_skill",
        "read_file",
        "read_file",
        "unknown",
    ]
    assert activity.tools[0].skill == "review"


def _acp(kind: str, **fields: object) -> dict[str, object]:
    return {"params": {"update": {"sessionUpdate": kind, **fields}}}


def test_grok_activity_chunks_calls_and_sibling_tool_use() -> None:
    call = _acp("tool_call", toolCallId="read-1", title="read")
    activity = decode_activity(
        "grok",
        [
            _acp("user_message_chunk", content={"text": "Look "}),
            _acp("user_message_chunk", content={"text": "here"}),
            call,
            call,
            _acp("tool_call_update", toolCallId="read-1"),
            _acp("turn_completed", prompt_id="turn-1", usage={"modelCalls": 3}),
            _message("user", "Again", role_key="role"),
            _message(
                "assistant", [_tool("use-2", "Skill", input="{}")], role_key="role"
            ),
        ],
    )

    assert [p.text for p in activity.prompts] == ["Look here", "Again"]
    assert [(t.name, t.turn_id, t.skill) for t in activity.tools] == [
        ("read", "prompt:1", ""),
        ("Skill", "prompt:2", "unknown"),
    ]


@pytest.mark.parametrize(
    ("mode", "standing", "expected"),
    [
        ("build", "practice:ovr", "orchestration"),
        ("", "oversee", "orchestration"),
        ("", "route", "orchestration"),
        ("build", "", "build"),
        ("review", "", "review"),
        ("research", "", "investigate"),
        ("garden", "", "garden"),
        ("release", "", "release"),
        ("interactive", "", "interactive"),
        ("other", "", "unknown"),
    ],
)
def test_role_uses_session_metadata(mode: str, standing: str, expected: str) -> None:
    assert classify_role(mode=mode, standing_role=standing) == expected


def test_mixed_model_allocations_and_unknown_remainder() -> None:
    report = group_usage(
        [
            SessionUsage(
                host="codex",
                session_key="one",
                role="build",
                totals=UsageTotals(500, 50, 2),
                models=(
                    ModelUsage("gpt-small", UsageTotals(300, 20, 1)),
                    ModelUsage("gpt-large", UsageTotals(200, 30, 1)),
                ),
            ),
            SessionUsage(
                host="grok",
                session_key="two",
                role="review",
                totals=UsageTotals(800, 80, 4),
                models=(
                    ModelUsage("grok-fast", UsageTotals(500, 50)),
                    ModelUsage("grok-deep", UsageTotals(200, 20, 1)),
                ),
            ),
            SessionUsage(
                host="agy",
                session_key="three",
                totals=UsageTotals(100, 10, 1),
                models=(ModelUsage("inconsistent", UsageTotals(101, 10, 1)),),
            ),
        ]
    )

    def row(host: str, model: str, totals: UsageTotals) -> dict[str, object]:
        return {"host": host, "model": model, **asdict(totals)}

    assert report["by_model"] == [
        row("agy", "unknown", UsageTotals(100, 10, 1)),
        row("codex", "gpt-large", UsageTotals(200, 30, 1)),
        row("codex", "gpt-small", UsageTotals(300, 20, 1)),
        row("grok", "grok-deep", UsageTotals(200, 20, 1)),
        row("grok", "grok-fast", UsageTotals(500, 50)),
        row("grok", "unknown", UsageTotals(100, 10, 3)),
    ]
    assert {
        "role": "review",
        **row("grok", "unknown", UsageTotals(100, 10, 3)),
    } in report["by_role_model"]
    assert {
        "role": "build",
        "input_tokens": 500,
        "output_tokens": 50,
        "model_calls": 2,
    } in report["by_role"]


def test_activity_distinguishes_empty_and_unavailable_transcripts() -> None:
    mention = "[$example](skill://sample/example)"
    activity = decode_activity(
        "codex",
        [
            _codex("event_msg", "user_message", message=f"Use {mention} {mention}"),
            _codex("response_item", "custom_tool_call", call_id="unresolved"),
        ],
    )
    report = group_activity(
        SessionUsage(
            host="codex", session_key=key, totals=UsageTotals(), activity=decoded
        )
        for key, decoded in (
            ("active", activity),
            ("empty", decode_activity("codex", [])),
            ("missing", None),
        )
    )

    assert report["by_plugin"] == [
        {"host": "codex", "plugin_or_skill": "sample/example", "count": 1}
    ]
    assert report["by_tool"] == [{"host": "codex", "tool": "unknown", "count": 1}]
    assert report["activity_coverage"]["codex"] == {
        "sessions": 3,
        "available_sessions": 2,
    }


def _context_session(
    host: str, key: str, *observations: ContextObservation
) -> SessionUsage:
    return SessionUsage(
        host=host, session_key=key, totals=UsageTotals(), context=observations
    )


def test_context_uses_observed_call_peaks_with_host_coverage() -> None:
    obs = ContextObservation
    report = group_context(
        [
            _context_session(
                "claude",
                "a",
                obs(turn_id="one", input_tokens=10),
                obs(turn_id="one", input_tokens=70, prompt_overhead_tokens=12),
                obs(turn_id="two", input_tokens=None),
            ),
            _context_session(
                "codex",
                "b",
                obs(turn_id="one", input_tokens=100_000),
                obs(turn_id="two", input_tokens=110_000),
                obs(turn_id="", input_tokens=900_000),
            ),
            _context_session(
                "grok",
                "c",
                obs(turn_id="one", input_tokens=600_000, model_calls=3),
                obs(turn_id="two", input_tokens=80),
            ),
            _context_session("agy", "d"),
        ]
    )

    assert (report["p50"], report["p90"], report["max"]) == (80, 110_000, 110_000)
    assert report["prompt_overhead"] == {"p50": 12, "p90": 12, "max": 12}
    assert report["top_sessions"] == [
        {
            "host": "codex",
            "session_key": "b",
            "turn_id": "two",
            "peak_input_tokens": 110_000,
        },
    ]
    assert report["coverage"]["grok"]["turns_with_peaks"] == 1
    assert report["coverage"]["grok"]["identified_turns"] == 2
    assert report["coverage"]["agy"]["sessions_with_peaks"] == 0
    assert report["coverage"]["claude"]["turns_with_prompt_overhead"] == 1
    assert report["coverage"]["codex"]["unjoined_observations"] == 1


def test_top_context_includes_threshold_and_stops_at_ten() -> None:
    report = group_context(
        _context_session(
            "codex",
            f"s-{n:02d}",
            ContextObservation(turn_id="one", input_tokens=100_000),
        )
        for n in reversed(range(11))
    )

    assert [row["session_key"] for row in report["top_sessions"]] == [
        f"s-{n:02d}" for n in range(10)
    ]


def test_view_selection_is_composable_and_default_is_empty() -> None:
    parser = ArgumentParser()
    add_breakdown_flags(parser)
    default = BreakdownSelection.from_args(parser.parse_args([]))
    selected = BreakdownSelection.from_args(
        parser.parse_args(["--by-model", "--by-tool", "--context-size"])
    )
    sections = {
        **group_usage([]),
        **group_activity([]),
        "context_size": group_context([]),
    }

    assert breakdown_section(default, {}) == {}
    assert render_breakdowns(default, {}) == []
    assert breakdown_section(selected, sections) == {
        "breakdowns": {
            "version": 1,
            "by_model": [],
            "by_role_model": [],
            "by_tool": [],
            "context_size": sections["context_size"],
            "activity_coverage": sections["activity_coverage"],
        }
    }
    lines = render_breakdowns(selected, sections)
    assert "Usage by role, host and model" in lines
    assert "  p50=unavailable, p90=unavailable, max=unavailable" in lines
    assert "Activity coverage by host" in lines


def test_usage_cli_keeps_legacy_totals_and_scopes_composed_views(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fixtures = Path(__file__).parent / "transcript_fixtures"
    grok = tmp_path / "usage.json"
    grok.write_bytes((fixtures / "grok_usage.json").read_bytes())
    (tmp_path / "updates.jsonl").write_text(
        json.dumps(_acp("tool_call", title="read", toolCallId="read-1")),
        encoding="utf-8",
    )
    args = ["usage", "--json", "--turns", "--since", "all", "--transcript", str(grok)]
    args += ["--transcript", str(fixtures / "claude_session.jsonl")]
    assert cli.main(args) == 0
    legacy = json.loads(capsys.readouterr().out)
    assert "breakdowns" not in legacy

    flags = ["--by-role", "--by-model", "--by-tool", "--by-plugin", "--context-size"]
    assert cli.main(args + flags) == 0
    result = json.loads(capsys.readouterr().out)
    breakdown = result.pop("breakdowns")
    assert result == legacy
    assert breakdown["version"] == 1
    direct, allocated, unallocated = breakdown["by_model"]
    assert (direct["input_tokens"], direct["model_calls"]) == (34500, 3)
    assert (allocated["model"], allocated["input_tokens"]) == ("grok-4.7", 30000)
    assert (unallocated["model"], unallocated["model_calls"]) == ("unknown", 5)
    assert breakdown["context_size"]["max"] == 12300
    assert breakdown["context_size"]["prompt_overhead"]["max"] == 24
    assert breakdown["context_size"]["coverage"]["grok"]["turns_with_peaks"] == 0
    assert breakdown["by_tool"] == [{"host": "grok", "tool": "read", "count": 1}]
    assert cli.main([*args, "--host", "claude", "--by-tool"]) == 0
    scoped = json.loads(capsys.readouterr().out)
    assert scoped["breakdowns"]["by_tool"] == []
    assert scoped["breakdowns"]["activity_coverage"]["grok"]["sessions"] == 0
