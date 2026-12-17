"""Replay bounded Garden usage evidence and its normal reporting path."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    garden,
    garden_cli,
    garden_escalate,
    garden_usage_signals_io,
    handoffs,
    paths,
    token_usage,
)
from agent_ops.garden_usage_signals import Session, Window
from agent_ops.garden_usage_signals_io import collect
from agent_ops.garden_usage_signals_render import append_markdown, report_to_dict

if TYPE_CHECKING:
    from pathlib import Path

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


@pytest.mark.parametrize("oversized", [False, True])
def test_archived_claude_parent_and_child_usage_evidence(
    tmp_path: Path, oversized: bool
) -> None:
    zstd = shutil.which("zstd")
    if zstd is None:
        pytest.skip("requires zstd")
    parent = tmp_path / "session.jsonl"
    child = tmp_path / parent.stem / "subagents" / "agent-one.jsonl"
    _write(parent, _spawn("one"), _result("one", provenance="inherit"))
    _write(child, {"type": "assistant", "message": {"model": _OPUS}})
    if oversized:
        with parent.open("ab") as stream:
            _ = stream.write(b"x" * (4 * 1024 * 1024 + 1))
    live = collect(
        [_session(parent)], Window(100, 200), config_path=tmp_path / "absent"
    )
    assert live.sessions[0].children[0].status == (
        "unknown" if oversized else "verified"
    )
    for path in (parent, child):
        target = path.with_suffix(".jsonl.zst")
        _ = subprocess.run([zstd, "-q", "-o", str(target), str(path)], check=True)
        path.unlink()
    for path in (parent, parent.with_suffix(".jsonl.zst")):
        session = replace(_session(parent), transcript_path=str(path))
        archived = collect([session], Window(100, 200), config_path=tmp_path / "absent")
        assert archived == live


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
    unlinked = _request("")
    del unlinked["requestId"]
    mismatched = _request("native-id")
    mismatched["requestId"] = "provider-id"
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
        unlinked,
        mismatched,
    )
    assert Window.timestamp(1_797_467_370_000) == 1_797_467_370
    before = token_usage.parse_transcript(path, host="claude")
    report = collect(
        [_session(path)], Window(100, 200), config_path=tmp_path / "absent"
    )
    assert report_to_dict(report)["request_coverage"] == {
        "eligible": 8,
        "observed": 3,
        "unknown": 5,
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


def test_prompt_inventory_requires_an_in_window_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    prompt = tmp_path / "CLAUDE.md"
    _ = prompt.write_text("secret", encoding="utf-8")
    path = tmp_path / "session.jsonl"
    cfg = tmp_path / "absent"
    undated = _attachment("undated", prompt, "secret", stamp=None)
    _write(path, undated)
    report = collect([_session(path)], Window(100, 200), config_path=cfg)
    assert f"{prompt} (global), 6 bytes, loaded unknown" in append_markdown("", report)
    assert report_to_dict(report)["load_coverage"] == {
        "eligible": 1,
        "observed": 0,
        "unknown": 1,
    }
    _write(path, undated, _attachment("dated", prompt, None))
    report = collect([_session(path)], Window(100, 200), config_path=cfg)
    assert f"{prompt} (global), 6 bytes, loaded observed" in append_markdown("", report)
    assert all(row.tokens is None for row in report.sessions[0].loads)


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


@pytest.mark.parametrize(
    ("owner", "scan_division"),
    [
        ("child", None),
        ("parent", None),
        ("child", "parent"),
        ("parent", "parent"),
        ("child", "child"),
    ],
)
def test_escalation_links_only_recipient_usage_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
    scan_division: str | None,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cfg = paths.config_file()
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text(
        '[divisions.parent]\nshort = "p"\n[divisions.child]\nshort = "c"\nparent = "parent"\n'
        '[divisions.sibling]\nshort = "s"\nparent = "parent"\n'
        f'[garden_usage_signals.claude_lighter_models]\nreview = "{_SONNET}"\n',
        encoding="utf-8",
    )
    path = tmp_path / f"{owner}-session.jsonl"
    _write(
        path,
        _spawn("one"),
        _result("one", provenance="inherit"),
        _spawn("two"),
        _result("two", provenance="inherit"),
    )
    for identity in ("one", "two"):
        trace = tmp_path / path.stem / "subagents" / f"agent-{identity}.jsonl"
        _write(trace, {"type": "assistant", "message": {"model": _OPUS}})
    report = collect([_session(path, owner)], Window(100, 200), config_path=cfg)
    report = replace(
        report,
        sessions=(
            *report.sessions,
            Session("sibling-session", "sibling", "claude", True),
        ),
    )
    monkeypatch.setattr(garden, "default_repos", lambda _now: ())
    monkeypatch.setattr(garden_usage_signals_io, "collect", lambda *_a, **_kw: report)
    findings = report.findings()[owner]
    _ = garden_escalate.escalate("parent", findings, now=time.time() - 7200)
    digest = garden_escalate.escalate_path("parent", "md")
    prior_evidence = "# Existing evidence for parent\n"
    _ = digest.write_text(prior_evidence, encoding="utf-8")

    parser = argparse.ArgumentParser()
    garden_cli.configure_parser(parser)
    args = ["--escalate", "parent", "--since", "2h"]
    if scan_division is not None:
        args.extend(("--division", scan_division))
    assert garden_cli.cmd_garden_args(parser.parse_args(args)) == 0
    (item,) = handoffs.list_handoffs(owner)
    target = (
        digest
        if owner == "parent"
        else digest.parent / "escalation-evidence" / "from-parent" / f"{owner}.md"
    )
    assert f"Digest: {target}" in item.message
    evidence = target.read_text(encoding="utf-8")
    assert f"{owner}-session" in evidence
    assert "sibling-session" not in evidence
    parent_evidence = digest.read_text(encoding="utf-8")
    assert "sibling-session" not in parent_evidence
    assert (parent_evidence == prior_evidence) == (scan_division == "child")
    full_report = digest.parent / "escalation-reports" / digest.name
    assert ("sibling-session" in full_report.read_text(encoding="utf-8")) == (
        scan_division != "child"
    )


@pytest.mark.parametrize("prior_digest", [None, "# Existing parent digest\n"])
def test_child_scan_links_current_parent_ttff_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prior_digest: str | None
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cfg = paths.config_file()
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text(
        '[divisions.parent]\nshort = "p"\n[divisions.child]\nshort = "c"\nparent = "parent"\n',
        encoding="utf-8",
    )
    now = time.time()
    run_id = "d-ttff"
    _write(
        paths.state_dir() / "dispatches" / f"{run_id}.json",
        {"dispatch_id": run_id, "created_at": now - 120},
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "child", "gate: fail lint", "Lint failed.", "blocker", run_id=run_id
        ),
        now=now - 90,
    )
    report = collect([], Window(now - 7200, now), config_path=cfg)
    report = replace(
        report, sessions=(Session("child-session", "child", "claude", True),)
    )
    monkeypatch.setattr(garden, "default_repos", lambda _now: ())
    monkeypatch.setattr(garden_usage_signals_io, "collect", lambda *_a, **_kw: report)
    finding = "loop-health: TTFF p50=30s p90=30s (n=1, 7d)"
    _ = garden_escalate.escalate("parent", [finding], now=now - 7200)
    digest = garden_escalate.escalate_path("parent", "md")
    if prior_digest is not None:
        _ = digest.write_text(prior_digest, encoding="utf-8")

    parser = argparse.ArgumentParser()
    garden_cli.configure_parser(parser)
    args = parser.parse_args(
        ["--division", "child", "--escalate", "parent", "--since", "2h"]
    )
    assert garden_cli.cmd_garden_args(args) == 0
    (item,) = handoffs.list_handoffs("parent")
    path = digest.parent / "escalation-evidence" / "from-parent" / "parent.md"
    assert f"Digest: {path}" in item.message
    evidence = path.read_text(encoding="utf-8")
    assert finding in evidence
    assert "child-session" not in evidence
    assert "Lint failed." not in evidence
    full_report = digest.parent / "escalation-reports" / digest.name
    assert "child-session" in full_report.read_text(encoding="utf-8")
    assert (
        digest.read_text(encoding="utf-8") if digest.exists() else None
    ) == prior_digest
