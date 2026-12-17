"""Replay bounded Garden usage evidence and its normal reporting path."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import garden, garden_cli, garden_escalate, handoffs, paths, token_usage
from agent_ops.garden_usage_signals import Window
from agent_ops.garden_usage_signals_io import collect
from agent_ops.garden_usage_signals_render import append_markdown, report_to_dict

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_OPUS = "claude-opus-4-7"
_SONNET = "claude-sonnet-4-6"


def _write(path: Path, *rows: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(
        "".join(f"{json.dumps(row)}\n" for row in rows), encoding="utf-8"
    )


def _session(path: Path, division: str = "child") -> token_usage.SessionRecord:
    return token_usage.SessionRecord(
        path.stem,
        "claude",
        _OPUS,
        str(path),
        division,
        "",
        "",
        "",
        "build",
        path.stem,
        200,
        0,
        0,
        token_usage.TokenBuckets(),
    )


def _spawn(identity: str, *, stamp: object = 150, model: str = "") -> dict[str, object]:
    return {
        "type": "assistant",
        "timestamp": stamp,
        "message": {
            "id": identity,
            "model": _OPUS,
            "content": [
                {
                    "type": "tool_use",
                    "id": identity,
                    "name": "Agent",
                    "input": {
                        "model": model,
                        "subagent_type": "review",
                        "prompt": "SECRET",
                    },
                }
            ],
        },
    }


def _result(
    identity: str, *, model: str = _OPUS, provenance: str = ""
) -> dict[str, object]:
    return {
        "type": "user",
        "message": {"content": [{"type": "tool_result", "tool_use_id": identity}]},
        "toolUseResult": {
            "agentId": identity,
            "resolvedModel": model,
            "modelSource": provenance,
        },
    }


def _attachment(
    uuid: str, name: Path, content: object, stamp: object = 150
) -> dict[str, object]:
    return {
        "type": "attachment",
        "uuid": uuid,
        "timestamp": stamp,
        "attachment": {
            "type": "instructions",
            "files": [
                {"path": str(name), "content": content, "type": "User"},
            ],
        },
    }


def test_child_classification_and_scoped_policy(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    cfg = tmp_path / "config.toml"
    prompt = tmp_path / "CLAUDE.md"
    _ = prompt.write_text("SECRET DISK", encoding="utf-8")
    _ = cfg.write_text(
        f'[garden_usage_signals.claude_lighter_models]\nreview = "{_SONNET}"\n'
        f'[garden_usage_signals.prompt_roots]\nchild = "{tmp_path}"\n',
        encoding="utf-8",
    )
    rows = [
        _spawn("match"),
        _result("match"),
        _spawn("verified"),
        _result("verified", provenance="inherit"),
        _spawn("explicit", model="inherit"),
        _result("explicit", provenance="inherit"),
        _spawn("requested", model="inherit"),
        _result("requested"),
        _spawn("override", model="sonnet"),
        _result("override", model=_SONNET),
        _spawn("conflict"),
        _result("conflict", model=_SONNET),
        _spawn("missing"),
        _spawn("undated", stamp=None),
        _result("undated", provenance="inherit"),
        _spawn("old", stamp=99),
        _spawn("future", stamp=201),
        _spawn("verified"),
        _result("verified", provenance="inherit"),
    ]
    _write(path, *rows)
    for identity in (
        "match",
        "verified",
        "explicit",
        "override",
        "conflict",
        "undated",
        "requested",
    ):
        _write(
            tmp_path / "session" / "subagents" / f"agent-{identity}.jsonl",
            {
                "type": "assistant",
                "message": {"model": _SONNET if identity == "override" else _OPUS},
            },
            _attachment("same-load", prompt, "é123456"),
        )
    report = collect([_session(path)] * 2, Window(100, 200), config_path=cfg)
    assert {c.call_id: c.status for c in report.sessions[0].children} == {
        "match": "candidate",
        "verified": "verified",
        "explicit": "verified",
        "requested": "candidate",
        "override": "override",
        "conflict": "conflict",
        "missing": "unknown",
        "undated": "unknown",
    }
    assert report.findings() == {
        "child": [
            f"Claude heavyweight inheritance [child] claude/review policy={_SONNET} x2"
        ],
    }
    assert report.scoped({"elsewhere"}).findings() == {}
    assert replace(report, policies={}).findings() == {}
    digest = append_markdown("", report)
    assert "SECRET" not in digest
    assert digest.count("estimated 2 tokens") == 1
    _write(path, *rows, _result("verified", model=_SONNET))
    conflict = collect([_session(path)], Window(100, 200), config_path=cfg)
    assert conflict.findings() == {}


def _request(
    identity: str,
    stamp: object = 150,
    *,
    cache: str = "uncached",
    tokens: int = 20,
    denominator: int = 100,
) -> dict[str, object]:
    return {
        "type": "assistant",
        "timestamp": stamp,
        "requestId": identity,
        "message": {
            "id": identity,
            "model": _OPUS,
            "usage": {
                "input_tokens": 100,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 0,
                "input_token_components": {
                    "request_id": identity,
                    "input_tokens": denominator,
                    "token_basis": "input_tokens",
                    "cache_treatment": cache,
                    "rows": [
                        {
                            "kind": "skill",
                            "name": "writing-python",
                            "input_tokens": tokens,
                        }
                    ],
                },
            },
        },
    }


def test_request_coverage_keeps_separate_cache_bases(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    first = _request("a")
    _write(
        path,
        first,
        first,
        _request("b", tokens=40),
        _request("c", cache="total", denominator=200, tokens=70),
        _request("d", denominator=150),
        _request("e", None),
        _request("f", 99),
        _request("g", 201),
        _request("h"),
        _request("h", tokens=30),
    )
    assert Window.timestamp(1_797_467_370_000) == 1_797_467_370
    before = token_usage.parse_transcript(path, host="claude")
    report = collect(
        [_session(path)], Window(100, 200), config_path=tmp_path / "absent"
    )
    assert report_to_dict(report)["request_coverage"] == {
        "eligible": 6,
        "observed": 3,
        "unknown": 3,
    }
    assert "measured 70/200 input tokens (input_tokens, total)" in append_markdown(
        "", report
    )
    assert "measured 60/200 input tokens (input_tokens, uncached)" in append_markdown(
        "", report
    )
    assert token_usage.parse_transcript(path, host="claude") == before


def test_prompt_inventory_scope_containment_and_estimates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "missing-claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "missing-codex"))
    cfg = tmp_path / "config.toml"
    _ = cfg.write_text(
        f'[garden_usage_signals.prompt_roots]\nchild = "{root}"\n', encoding="utf-8"
    )
    prompt = root / "CLAUDE.md"
    _ = prompt.write_text("SECRET DISK", encoding="utf-8")
    outside = tmp_path / "AGENTS.md"
    _ = outside.write_text("SECRET OUTSIDE", encoding="utf-8")
    escape = root / "AGENTS.md"
    escape.symlink_to(outside)
    path = tmp_path / "session.jsonl"

    trusted = _attachment("load", prompt, "é123456")
    _write(
        path,
        trusted,
        trusted,
        _attachment("outside", escape, "SECRET"),
        _attachment("unknown", prompt, None),
    )
    with path.open("ab") as stream:
        _ = stream.write(b"x" * (4 * 1024 * 1024 + 1))
    report = collect([_session(path)], Window(100, 200), config_path=cfg)
    text = append_markdown("", report)
    assert f"{prompt} (child), 11 bytes, loaded observed" in text
    assert f"{escape} (child), unknown size, loaded unknown" in text
    assert text.count("estimated 2 tokens") == 1
    assert "estimate unavailable" in text
    assert "partial or unavailable evidence" in text
    assert "SECRET" not in text
    assert "é123456" not in text
    assert str(outside) not in text
    assert str(prompt) not in append_markdown("", report.scoped({"elsewhere"}))


def test_garden_preview_and_escalation_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cfg = paths.config_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    _ = cfg.write_text(
        '[divisions.parent]\nshort = "p"\n[divisions.child]\nshort = "c"\nparent = "parent"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(garden, "default_repos", lambda _now: ())
    opts = garden.GardenOptions(
        dry_run=True, division="child", output=tmp_path / "preview.md"
    )
    assert garden_cli.cmd_garden(opts, json_out=True) == 0
    assert "usage_signals" in json.loads(capsys.readouterr().out)
    assert not (tmp_path / "preview.md").exists()
    assert garden_cli.cmd_garden(garden.GardenOptions(), json_out=True) == 0
    live = json.loads(capsys.readouterr().out)
    assert live["usage_signals"]["sessions"]["eligible"] == 0
    for name in ("parent", "child"):
        digest = paths.state_dir() / "garden" / "divisions" / f"{name}.md"
        assert "## Garden usage evidence" in digest.read_text(encoding="utf-8")
    stem = f"Claude heavyweight inheritance [child] claude/review policy={_SONNET}"
    for now, count, passes in [(1000, 2, 1), (1200, 3, 1), (8200, 4, 2)]:
        rows = garden_escalate.escalate("parent", [f"{stem} x{count}"], now=now)
        assert [(r.key, r.passes) for r in rows] == [(stem, passes)]
    assert not handoffs.list_handoffs("parent")
    assert len(handoffs.list_handoffs("child")) == 1
