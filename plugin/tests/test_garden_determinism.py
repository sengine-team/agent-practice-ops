"""Tests for daily LLM-vs-determinism audit across overseers and workers."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import (
    garden_determinism,
    token_usage,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _write_jsonl(path: Path, rows: Sequence[dict[str, object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(row) for row in rows) + "\n"
    _ = path.write_text(text, encoding="utf-8")
    return path


def _session(
    key: str,
    host: str,
    transcript: Path,
    *,
    division: str = "agent-practice",
    repo: str = "agent-practice-ops",
    run_id: str = "",
    mode: str = "route",
    turns: int = 2,
    updated_at: float = 5000.0,
) -> token_usage.SessionRecord:
    return token_usage.SessionRecord(
        session_key=key,
        host=host,
        model="test-model",
        transcript_path=str(transcript),
        division=division,
        repo=repo,
        run_id=run_id,
        unit_id="",
        mode=mode,
        session_id=key,
        updated_at=updated_at,
        turn_count=turns,
        model_calls=turns,
        cumulative=token_usage.TokenBuckets(1000, 4000, 0, 200, 50),
    )


def _agy_overseer_transcript(path: Path) -> Path:
    return _write_jsonl(
        path,
        [
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>\nRead /state/prompts/ovr-ap.md and follow it.\n</USER_REQUEST>",
            },
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-low",
                "input_tokens": 1000,
                "cache_read_tokens": 5000,
                "output_tokens": 100,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": '"agent-ops dispatch /repo fix bug"'},
                    }
                ],
            },
            {
                "step_index": 2,
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>\nAgent Ops: 1 unread inbox notice(s) for `agent-practice` (gate: pass, outcome=merged).\n</USER_REQUEST>",
            },
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-low",
                "input_tokens": 500,
                "cache_read_tokens": 6000,
                "output_tokens": 60,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": '"agent-ops handoff list --inbox && agent-ops handoff ack h-1"'
                        },
                    }
                ],
            },
            {
                "step_index": 4,
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>\nCompletion notice: worker d-123 finished and merged cleanly (info brief).\n</USER_REQUEST>",
            },
            {
                "step_index": 5,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-low",
                "input_tokens": 500,
                "cache_read_tokens": 6500,
                "output_tokens": 60,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": '"agent-ops brief list --division ap"'},
                    }
                ],
            },
            {
                "step_index": 6,
                "type": "USER_INPUT",
                "content": "<USER_REQUEST>\nAgent Ops: 1 unread inbox notice(s): blocker gate: fail on repo.\n</USER_REQUEST>",
            },
            {
                "step_index": 7,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-low",
                "input_tokens": 500,
                "cache_read_tokens": 7000,
                "output_tokens": 60,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": '"agent-ops brief list --division ap"'},
                    }
                ],
            },
        ],
    )


def _claude_survey_transcript(path: Path) -> Path:
    return _write_jsonl(
        path,
        [
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": "Survey ready plans and list open docs in repo.",
                },
            },
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-sonnet",
                    "usage": {
                        "input_tokens": 500,
                        "cache_read_input_tokens": 2000,
                        "output_tokens": 80,
                    },
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {
                                "command": "rg -n 'status:' docs/plans/ && ls docs/"
                            },
                        }
                    ],
                },
            },
            {
                "type": "assistant",
                "message": {
                    "id": "m2",
                    "model": "claude-sonnet",
                    "usage": {
                        "input_tokens": 200,
                        "cache_read_input_tokens": 2500,
                        "output_tokens": 90,
                    },
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {
                                "command": "agent-ops brief add --division ap --severity info --title survey --summary ok"
                            },
                        }
                    ],
                },
            },
        ],
    )


def _codex_survey_transcript(path: Path) -> Path:
    return _write_jsonl(
        path,
        [
            {"type": "session_meta", "payload": {"id": "c1", "model": "gpt-5.6-terra"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "# AGENTS.md instructions\npreamble",
                        }
                    ],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "Inspect git status and inventory plans.",
                        }
                    ],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": 'text(await tools.exec_command({cmd:"git status --short && ls docs/plans"}))',
                },
            },
        ],
    )


def test_parse_multi_host_and_sibling_resolution(tmp_path: Path) -> None:
    agy_full = tmp_path / "brain" / "transcript_full.jsonl"
    _ = agy_full.parent.mkdir(parents=True)
    _ = agy_full.write_text("{}\n", encoding="utf-8")
    _ = _agy_overseer_transcript(tmp_path / "brain" / "transcript.jsonl")
    agy_act = garden_determinism.parse_session_activity(str(agy_full), "agy")
    assert len(agy_act.turns) == 4
    assert "agent-ops handoff ack h-1" in agy_act.commands[1]

    grok_dir = tmp_path / ".grok" / "sessions" / "demo" / "s1"
    grok_usage = grok_dir / "usage.json"
    _ = grok_dir.mkdir(parents=True)
    _ = grok_usage.write_text('{"sessionId":"s1"}\n', encoding="utf-8")
    _ = _write_jsonl(
        grok_dir / "updates.jsonl",
        [
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "user_message_chunk",
                        "content": {"type": "text", "text": "Delete merged branch"},
                    }
                },
            },
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "tool_call",
                        "title": "run_command",
                        "rawInput": {"command": "git branch -D dispatch/d-1"},
                    }
                },
            },
            {
                "method": "session/update",
                "params": {"update": {"sessionUpdate": "turn_completed"}},
            },
        ],
    )
    grok_act = garden_determinism.parse_session_activity(str(grok_usage), "grok")
    assert len(grok_act.turns) == 1
    assert grok_act.commands == ("git branch -D dispatch/d-1",)

    big_log = tmp_path / "big-agy.jsonl"
    padding = ['{"type":"GENERIC","content":"pad"}'] * 4100
    tail = '{"type":"USER_INPUT","content":"Tail wake"}\n'
    _ = big_log.write_text("\n".join(padding) + "\n" + tail, encoding="utf-8")
    big_act = garden_determinism.parse_session_activity(str(big_log), "agy")
    assert [t.prompt for t in big_act.turns] == ["Tail wake"]


def test_audit_detects_overseer_wakes_surveys_and_mechanical_turns(
    tmp_path: Path,
) -> None:
    ovr_t = _agy_overseer_transcript(tmp_path / "ovr" / "transcript.jsonl")
    c_survey = _claude_survey_transcript(tmp_path / "claude-survey.jsonl")
    x_survey = _codex_survey_transcript(tmp_path / "codex-survey.jsonl")
    real_build = _write_jsonl(
        tmp_path / "real-build.jsonl",
        [
            {
                "type": "user",
                "message": {"role": "user", "content": "Implement feature X"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Edit", "input": {"file": "a.py"}},
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "pytest && git commit -m ok"},
                        },
                    ]
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "File pass brief"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {
                                "command": "agent-ops brief add --division ap --severity info --title gate:pass --summary ok"
                            },
                        }
                    ]
                },
            },
        ],
    )
    mech_ovr = _write_jsonl(
        tmp_path / "mech-ovr.jsonl",
        [
            {
                "type": "user",
                "message": {"role": "user", "content": "Clean up branches"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "git branch -D dispatch/old-1"},
                        }
                    ]
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "Clean second branch"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "git worktree remove /tmp/wt"},
                        }
                    ]
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "Issue sprawl grant"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {
                                "command": "agent-ops decisions sprawl-grant --target 'agent_ops.garden->agent_ops.garden_determinism'"
                            },
                        }
                    ]
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "Second sprawl grant"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "agent-practice-sprawl accept edges"},
                        }
                    ]
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "Resolve info brief"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "agent-ops brief resolve b-1"},
                        }
                    ]
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "Resolve second brief"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "agent-ops handoff done h-2"},
                        }
                    ]
                },
            },
        ],
    )

    records = [
        _session("s-ovr", "agy", ovr_t, mode="route", turns=8),
        _session("s-c", "claude", c_survey, run_id="d-1", mode="research", turns=2),
        _session("s-x", "codex", x_survey, run_id="d-2", mode="research", turns=2),
        _session("s-build", "claude", real_build, run_id="d-3", mode="build", turns=3),
        _session("s-mech", "claude", mech_ovr, mode="route", turns=6),
    ]
    report = garden_determinism.audit_sessions(records)
    assert (
        report.sessions_scanned,
        report.overseer_sessions,
        report.worker_sessions,
    ) == (
        5,
        2,
        3,
    )
    assert all(hit.session_key != "s-build" for hit in report.hits)
    by_pat = {(f.pattern, f.role): f.occurrences for f in report.recurring}
    assert by_pat == {
        ("info-only-completion-wake", "overseer"): 2,
        ("short-readonly-survey", "worker"): 2,
        ("mechanical-branch-delete-turns", "overseer"): 2,
        ("mechanical-sprawl-grant-turns", "overseer"): 2,
        ("mechanical-brief-turns", "overseer"): 2,
    }
    md = garden_determinism.render_markdown_section(report)
    assert "## LLM-vs-determinism audit" in md
    assert "### Recurring patterns" in md
    assert "### Flagged transcripts" in md


def test_collect_findings_markdown_division_digests_and_json(tmp_path: Path) -> None:
    t_ovr = _agy_overseer_transcript(tmp_path / "brain" / "transcript.jsonl")
    report = garden_determinism.audit_sessions(
        [_session("s-ovr", "agy", t_ovr, mode="route", turns=8)]
    )
    by_div: dict[str, list[str]] = {}
    lines = garden_determinism.collect_findings(report, by_div)
    assert len(lines) == 1
    assert lines[0].startswith(
        "determinism: info-only-completion-wake [agent-practice | overseer] x2"
    )
    assert by_div == {"agent-practice": lines}

    merged = garden_determinism.append_markdown("# Digest\n", report)
    assert "## LLM-vs-determinism audit" in merged
    assert "determinism: 1 scanned (1 overseer, 0 worker), 1 flagged, 1 recurring" in (
        garden_determinism.garden_summary_line(report)
    )
    payload = garden_determinism.report_to_dict(report)
    assert payload["sessions_scanned"] == 1
    assert isinstance(payload["recurring"], list)

    div_dir = tmp_path / "divisions"
    div_dir.mkdir()
    ap_md = div_dir / "agent-practice.md"
    _ = ap_md.write_text("# agent-practice\n", encoding="utf-8")
    garden_determinism.append_division_digests(
        div_dir,
        ("agent-practice",),
        lambda name: {name},
        report,
        lambda dest, text: _write_text(dest, text),
    )
    assert "## LLM-vs-determinism audit" in ap_md.read_text(encoding="utf-8")


def _write_text(path: Path, text: str) -> None:
    _ = path.write_text(text, encoding="utf-8")


def test_single_occurrence_and_turn_limit(tmp_path: Path) -> None:
    one_survey = _claude_survey_transcript(tmp_path / "one.jsonl")
    long_survey = _claude_survey_transcript(tmp_path / "long.jsonl")
    report = garden_determinism.audit_sessions(
        [
            _session(
                "s-one", "claude", one_survey, run_id="d-1", mode="research", turns=2
            ),
            _session(
                "s-long", "claude", long_survey, run_id="d-2", mode="research", turns=4
            ),
        ]
    )
    assert len(report.hits) == 1
    assert report.recurring == ()
    assert "### Flagged transcripts" in garden_determinism.render_markdown_section(
        report
    )


def test_review_regressions_cutoff_grok_and_codex(tmp_path: Path) -> None:
    aged_ovr = _write_jsonl(
        tmp_path / "aged-ovr.jsonl",
        [
            {
                "type": "USER_INPUT",
                "created_at": "2026-12-10T00:00:00Z",
                "content": "Read /state/prompts/ovr-ap.md",
            },
            {
                "type": "USER_INPUT",
                "created_at": "2026-12-10T01:00:00Z",
                "content": "Agent Ops: 1 unread inbox notice(s) (gate: pass, outcome=merged).",
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-10T01:00:05Z",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": '"agent-ops handoff ack h-1"'},
                    }
                ],
            },
            {
                "type": "USER_INPUT",
                "created_at": "2026-12-15T12:00:00Z",
                "content": "Dispatch build fix",
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-15T12:00:05Z",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": '"agent-ops dispatch /repo fix"'},
                    }
                ],
            },
        ],
    )
    cutoff_ts = 1797330000.0
    rep_old = garden_determinism.audit_sessions(
        [_session("s-aged", "agy", aged_ovr, mode="", turns=4)], cutoff=cutoff_ts
    )
    assert (rep_old.overseer_sessions, rep_old.hits) == (1, ())

    grok_usage = tmp_path / ".grok" / "agent-host" / "sessions" / "sid1" / "usage.json"
    grok_usage.parent.mkdir(parents=True)
    _ = grok_usage.write_text('{"sessionId":"sid1"}\n', encoding="utf-8")
    _ = _write_jsonl(
        tmp_path / ".grok" / "agent-transcripts" / "sid1" / "sid1.jsonl",
        [
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "user_message_chunk",
                        "content": {"type": "text", "text": "Agent Ops: unread "},
                    }
                },
            },
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "user_message_chunk",
                        "content": {
                            "type": "text",
                            "text": "inbox notice (gate: pass)",
                        },
                    }
                },
            },
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "tool_call",
                        "title": "search_replace",
                        "rawInput": {"path": "a.py"},
                    }
                },
            },
            {
                "method": "session/update",
                "params": {
                    "update": {
                        "sessionUpdate": "tool_call",
                        "title": "run_terminal_command",
                        "rawInput": {
                            "command": 'git commit -m "update sprawl-approvals.json"'
                        },
                    }
                },
            },
        ],
    )
    grok_rep = garden_determinism.audit_sessions(
        [_session("s-g", "grok", grok_usage, mode="route", turns=2)]
    )
    assert grok_rep.hits == ()

    codex_paired = _write_jsonl(
        tmp_path / "codex-paired.jsonl",
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "Completion notice: worker merged cleanly",
                        }
                    ],
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "user_message",
                    "message": "Completion notice: worker merged cleanly",
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": 'await tools.exec_command({cmd:"cat sprawl-approvals.json"}); await tools.apply_patch({patch:"..."})',
                },
            },
        ],
    )
    codex_rep = garden_determinism.audit_sessions(
        [_session("s-cx", "codex", codex_paired, mode="route", turns=1)]
    )
    assert codex_rep.hits == ()

    one_survey = _claude_survey_transcript(tmp_path / "one-s.jsonl")
    scoped = garden_determinism.audit_sessions(
        [
            _session(
                "s-hit", "claude", one_survey, run_id="d-1", mode="research", turns=2
            ),
            _session("s-clean", "codex", codex_paired, mode="route", turns=1),
        ]
    ).scoped({"agent-practice"})
    assert (
        scoped.sessions_scanned,
        scoped.overseer_sessions,
        scoped.worker_sessions,
    ) == (
        2,
        1,
        1,
    )
    md = garden_determinism.render_markdown_section(scoped)
    assert "`agent-practice / agent-practice-ops / d-1`" in md


def test_recheck_regressions_grok_projects_backticks_gap_and_aged_write(
    tmp_path: Path,
) -> None:
    proj_usage = tmp_path / ".grok" / "agent-host" / "sessions" / "sid2" / "usage.json"
    proj_usage.parent.mkdir(parents=True)
    _ = proj_usage.write_text('{"sessionId":"sid2"}\n', encoding="utf-8")
    _ = _write_jsonl(
        tmp_path
        / ".grok"
        / "agent-host"
        / "projects"
        / "demo"
        / "agent-transcripts"
        / "sid2"
        / "sid2.jsonl",
        [
            {
                "role": "user",
                "timestamp": "2026-12-15T12:00:00Z",
                "message": {"content": "Completion notice: worker merged cleanly"},
            },
            {
                "role": "assistant",
                "timestamp": "2026-12-15T12:00:05Z",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "StrReplace", "input": {"p": "a"}}
                    ]
                },
            },
        ],
    )
    rep_grok = garden_determinism.audit_sessions(
        [_session("s-gp", "grok", proj_usage, mode="route", turns=1)]
    )
    assert rep_grok.hits == ()

    backtick_codex = _write_jsonl(
        tmp_path / "bt-codex.jsonl",
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Redirect output"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": "await tools.exec_command({cmd:`echo hi 1>out.txt`})",
                },
            },
        ],
    )
    rep_bt = garden_determinism.audit_sessions(
        [
            _session(
                "s-bt", "codex", backtick_codex, run_id="d-9", mode="research", turns=1
            )
        ]
    )
    assert rep_bt.hits == ()

    gap_log = tmp_path / "gap-agy.jsonl"
    head = [
        '{"type":"USER_INPUT","created_at":"2026-12-10T00:00:00Z","content":"Completion notice: worker merged cleanly"}'
    ]
    mid = ['{"type":"GENERIC","content":"pad"}'] * 4100
    tail = [
        '{"type":"PLANNER_RESPONSE","created_at":"2026-12-15T12:00:00Z","tool_calls":[{"name":"run_command","args":{"CommandLine":"\\"agent-ops handoff ack h-1\\""}}]}'
    ]
    _ = gap_log.write_text("\n".join([*head, *mid, *tail]) + "\n", encoding="utf-8")
    rep_gap = garden_determinism.audit_sessions(
        [_session("s-gap", "agy", gap_log, mode="route", turns=2)],
        cutoff=1797330000.0,
    )
    assert rep_gap.hits == ()

    aged_write = _write_jsonl(
        tmp_path / "aged-write.jsonl",
        [
            {
                "type": "user",
                "timestamp": "2026-12-10T00:00:00Z",
                "message": {"role": "user", "content": "Survey and fix file"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-10T00:00:05Z",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Edit", "input": {"file": "x.py"}}
                    ]
                },
            },
            {
                "type": "user",
                "timestamp": "2026-12-15T12:00:00Z",
                "message": {"role": "user", "content": "File closing brief"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-15T12:00:05Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {
                                "command": "agent-ops brief add --division ap --severity info --title done --summary ok"
                            },
                        }
                    ]
                },
            },
        ],
    )
    rep_aw = garden_determinism.audit_sessions(
        [_session("s-aw", "claude", aged_write, run_id="d-7", mode="build", turns=2)],
        cutoff=1797330000.0,
    )
    assert rep_aw.hits == ()

    grok_embed_ts = _write_jsonl(
        tmp_path
        / ".grok"
        / "agent-host"
        / "projects"
        / "demo"
        / "agent-transcripts"
        / "sid3"
        / "sid3.jsonl",
        [
            {
                "role": "user",
                "message": {
                    "content": "<timestamp>Thursday, Dec 10, 2026, 1:00 AM (UTC-5)</timestamp>\nCompletion notice: worker merged cleanly"
                },
            },
            {
                "role": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": "Quoted <timestamp>Tuesday, Dec 15, 2026, 9:44 AM (UTC-5)</timestamp>",
                        },
                        {
                            "type": "tool_use",
                            "name": "run_terminal_command",
                            "input": {
                                "command": "agent-ops handoff ack h-1 2>>/dev/null"
                            },
                        },
                    ]
                },
            },
        ],
    )
    rep_gts = garden_determinism.audit_sessions(
        [_session("s-gts", "grok", grok_embed_ts, mode="route", turns=1)],
        cutoff=1797330000.0,
    )
    assert rep_gts.hits == ()

    multi_bt = _write_jsonl(
        tmp_path / "multi-bt.jsonl",
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Survey repo"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": r"await tools.exec_command({cmd:`git status\ngit commit -m x`})",
                },
            },
        ],
    )
    rep_mbt = garden_determinism.audit_sessions(
        [_session("s-mbt", "codex", multi_bt, run_id="d-10", mode="research", turns=1)]
    )
    assert rep_mbt.hits == ()

    quoted_cmd = _write_jsonl(
        tmp_path / "quoted-survey.jsonl",
        [
            {
                "type": "user",
                "message": {"role": "user", "content": "Survey symbols"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {
                                "command": 'rg "foo|bar" docs/ 2>>/dev/null && agent-ops brief add --summary "done; a->b"'
                            },
                        }
                    ]
                },
            },
        ],
    )
    rep_q = garden_determinism.audit_sessions(
        [_session("s-q", "claude", quoted_cmd, run_id="d-11", mode="research", turns=1)]
    )
    assert [h.pattern for h in rep_q.hits] == ["short-readonly-survey"]

    trunc_survey = tmp_path / "trunc-survey.jsonl"
    _ = trunc_survey.write_text(
        "\n".join(
            [
                *(['{"type":"GENERIC","content":"pad"}'] * 4100),
                '{"type":"USER_INPUT","content":"Survey repo"}',
                '{"type":"PLANNER_RESPONSE","tool_calls":[{"name":"run_command","args":{"CommandLine":"\\"git status\\""}}]}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    rep_ts = garden_determinism.audit_sessions(
        [_session("s-ts", "agy", trunc_survey, run_id="d-12", mode="research", turns=2)]
    )
    assert rep_ts.hits == ()

    escaped_cmd = _write_jsonl(
        tmp_path / "escaped-mut.jsonl",
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Survey files"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "input": r'await tools.exec_command({cmd:"rg \\\" docs/ && echo \'hi\'\ngit commit -m \"fix\""})',
                },
            },
        ],
    )
    rep_esc = garden_determinism.audit_sessions(
        [
            _session(
                "s-esc", "codex", escaped_cmd, run_id="d-13", mode="research", turns=1
            )
        ]
    )
    assert rep_esc.hits == ()


def test_garden_wires_determinism_into_digest_cli_and_escalate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import (
        cli,
        garden,
        garden_host,
        handoffs,
        paths,
        token_usage,
        token_usage_report,
    )
    from agent_ops.garden_host import CommandResult
    from plugin.tests.test_message_pointer import Desk

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("AGENT_OPS_NIGHTLY_REVIEW_DIR", str(tmp_path / "missing"))
    cfg = tmp_path / "config/agent-ops/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    _ = cfg.write_text(
        '[divisions.agent-practice]\nshort = "ap"\n',
        encoding="utf-8",
    )
    desk = Desk(tmp_path, monkeypatch)
    desk.set(name="ovr-ap")
    monkeypatch.setattr(garden, "default_repos", lambda _n: ())
    monkeypatch.setattr(garden_host, "scan_systemd_failed", lambda _r, **_k: [])
    monkeypatch.setattr(garden, "default_exec", lambda *_a: CommandResult(0, "", ""))

    t1 = _write_jsonl(
        tmp_path / "w1.jsonl",
        [
            {"type": "user", "message": {"content": "Check repo status"}},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "git status"},
                        }
                    ]
                },
            },
        ],
    )
    t2 = _write_jsonl(
        tmp_path / "w2.jsonl",
        [
            {"type": "user", "message": {"content": "Check git diff"}},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "git diff --stat"},
                        }
                    ]
                },
            },
        ],
    )
    sessions = (
        token_usage.SessionRecord(
            session_key="s-1",
            session_id="s-1",
            host="claude",
            model="claude-sonnet",
            division="agent-practice",
            repo="agent-practice-ops",
            run_id="d-1",
            unit_id="",
            mode="research",
            turn_count=1,
            model_calls=1,
            updated_at=10_050.0,
            cumulative=token_usage.TokenBuckets(),
            transcript_path=str(t1),
        ),
        token_usage.SessionRecord(
            session_key="s-2",
            session_id="s-2",
            host="claude",
            model="claude-sonnet",
            division="agent-practice",
            repo="agent-practice-ops",
            run_id="d-2",
            unit_id="",
            mode="research",
            turn_count=1,
            model_calls=1,
            updated_at=10_055.0,
            cumulative=token_usage.TokenBuckets(),
            transcript_path=str(t2),
        ),
    )
    fake_usage = token_usage_report.UsageReport(
        since="24h",
        threshold=0.5,
        min_turns=3,
        totals=token_usage_report.GroupSummary(2, 2, 2, token_usage.TokenBuckets()),
        by_division={},
        by_repo={},
        by_run={},
        by_host={},
        by_model={},
        outliers=(),
        sessions=sessions,
    )
    monkeypatch.setattr(token_usage, "usage_for_garden", lambda _scope: fake_usage)

    digest = garden.run_garden(now=10_060.0)
    assert digest.determinism is not None
    assert len(digest.determinism.recurring) == 1
    assert any("determinism: short-readonly-survey" in f for f in digest.findings)
    assert "## LLM-vs-determinism audit" in digest.markdown
    div_md = (
        paths.state_dir() / "garden" / "divisions" / "agent-practice.md"
    ).read_text(encoding="utf-8")
    assert "## LLM-vs-determinism audit" in div_md

    monkeypatch.setattr("time.time", lambda: 10_060.0)
    assert cli.main(["garden", "--since", "24h", "--json"], now=10_060.0) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["determinism"]["sessions_scanned"] == 2
    assert len(payload["determinism"]["recurring"]) == 1

    assert cli.main(["garden", "--since", "24h", "--escalate", "ap"], now=10_060.0) == 0
    out_text = capsys.readouterr().out
    assert "determinism: 2 scanned" in out_text
    assert [h for h in handoffs.list_handoffs("agent-practice") if not h.inbox] == []

    monkeypatch.setattr("time.time", lambda: 17_260.0)
    assert cli.main(["garden", "--since", "24h", "--escalate", "ap"], now=17_260.0) == 0
    queued = [h for h in handoffs.list_handoffs("agent-practice") if not h.inbox]
    assert len(queued) == 1
    assert "determinism: short-readonly-survey" in queued[0].message
