"""Tests for passive PreToolUse ad-hoc shell command collection and garden scan."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import adhoc, hook

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("command", "expected_cat", "sig_part"),
    [
        (
            "curl -sSf -X POST http://100.91.221.97:8475/alerts/dismiss?x=1 && jq .",
            "http-call",
            "curl POST http://100.91.221.97:8475/alerts/dismiss",
        ),
        (
            "tools/upgrade/ship v3.4.2",
            "repo-script",
            "tools/upgrade/ship",
        ),
        (
            "rsync -a --delete ./out/ omarchy-basement:immich-upgrade/releases/v3.4.2/",
            "remote-op",
            "rsync omarchy-basement:immich-upgrade/releases",
        ),
        (
            "ssh omarchy-basement uptime",
            "remote-op",
            "ssh omarchy-basement",
        ),
        (
            "python3 -c 'import sys; print(1)'",
            "inline-script",
            "python3 -c",
        ),
        (
            "systemctl --user restart immich.service",
            "service-op",
            "systemctl restart immich.service",
        ),
        (
            "docker compose up -d",
            "service-op",
            "docker compose up",
        ),
    ],
)
def test_classify_identifies_ad_hoc_categories(
    command: str, expected_cat: str, sig_part: str
) -> None:
    hit = adhoc.classify(command)
    assert hit is not None
    assert hit.category == expected_cat
    assert sig_part in hit.signature


@pytest.mark.parametrize(
    "command",
    [
        "",
        "git status",
        "just ci",
        "uv run pytest",
        "systemctl --user status foo.service",
        "docker ps -a",
        "agent-ops status --json",
    ],
)
def test_classify_ignores_standard_deterministic_commands(command: str) -> None:
    assert adhoc.classify(command) is None


def test_redact_masks_auth_headers_and_tokens() -> None:
    raw = (
        "curl -H 'Authorization: Bearer secret123' -u alice:hunter2 "
        "https://api.example.com/v1?token=abc"
    )
    redacted = adhoc.redact(raw)
    assert "secret123" not in redacted
    assert "hunter2" not in redacted
    assert "abc" not in redacted
    assert "<REDACTED>" in redacted


def test_pre_tool_hook_records_per_repo_and_garden_scans_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo_a = tmp_path / "immich-config"
    (repo_a / ".git").mkdir(parents=True)
    repo_b = tmp_path / "other-repo"
    (repo_b / ".git").mkdir(parents=True)

    for ts, cmd in (
        (1000.0, "tools/upgrade/ship v3.4.1"),
        (4900.0, "tools/upgrade/ship v3.4.2"),
        (4950.0, "tools/upgrade/ship v3.4.3"),
        (4960.0, "curl -X POST http://100.91.221.97:8475/alerts/dismiss"),
    ):
        payload = {
            "conversationId": "s1",
            "cwd": str(repo_a),
            "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
        }
        _ = hook.handle("agy", "PreToolUse", payload, environ={}, now=ts)

    _ = adhoc.record_pre_tool(
        str(repo_b), "ssh omarchy-basement ls", host="agy", session_id="s2", now=4970.0
    )

    scoped = adhoc.scan_adhoc(cutoff=4500.0, repos=(repo_a,))
    assert len(scoped) == 2
    assert 'adhoc (immich-config): repo-script x2 "tools/upgrade/ship"' in scoped[0]
    assert f"(repo: {repo_a.resolve()})" in scoped[0]
    assert (
        'http-call x1 "curl POST http://100.91.221.97:8475/alerts/dismiss"' in scoped[1]
    )

    all_items = adhoc.scan_adhoc(cutoff=4500.0)
    assert any(
        "other-repo" in item and "ssh omarchy-basement" in item for item in all_items
    )


def test_extract_blocked_detail_names_owner_question() -> None:
    pane = "\n".join(
        [
            "● Bash(agent-ops handoff ack)",
            "─" * 20,
            " ☐ Agent Ops install",
            "│ May I install it on this machine?",
            "> 1. Yes, rehearse then install (Recommended)",
            "  2. Hold both",
            "Enter to select · ↑/↓ to navigate · Esc to cancel",
        ]
    )
    assert adhoc.extract_blocked_detail(pane) == "owner question: Agent Ops install"
    footer_only = "Enter to select · ↑/↓ to navigate · Esc to cancel"
    assert adhoc.extract_blocked_detail(footer_only) == "owner question"
