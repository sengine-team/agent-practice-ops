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
            "curl -sSf -X POST http://192.0.2.10:8475/alerts/dismiss?x=1 && jq .",
            "http-call",
            "curl POST http://192.0.2.10:8475/alerts/dismiss",
        ),
        (
            "tools/upgrade/ship v3.4.2",
            "repo-script",
            "tools/upgrade/ship",
        ),
        (
            "rsync -a --delete ./out/ server:photos-upgrade/releases/v3.4.2/",
            "remote-op",
            "rsync server:photos-upgrade/releases",
        ),
        (
            "ssh server uptime",
            "remote-op",
            "ssh server",
        ),
        (
            "python3 -c 'import sys; print(1)'",
            "inline-script",
            "python3 -c",
        ),
        (
            "systemctl --user restart photos.service",
            "service-op",
            "systemctl restart photos.service",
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


def test_classify_preserves_multiline_inline_script_signatures() -> None:
    first = (
        'cd ~/.local/state/agent-ops; python3 -c "\n'
        "import json\n"
        "d = json.load(open('briefs/agent-practice.json'))\n"
        "print(len(d))\n"
        '"'
    )
    second = (
        'python3 -c "\n'
        "import tomllib\n"
        "d = tomllib.load(open('agent-practice-sprawl.toml', 'rb'))\n"
        '"'
    )
    hit_a = adhoc.classify(first)
    hit_b = adhoc.classify(second)
    assert hit_a is not None
    assert hit_b is not None
    assert hit_a.category == "inline-script"
    assert hit_b.category == "inline-script"
    assert hit_a.signature != 'python3 -c "'
    assert hit_b.signature != 'python3 -c "'
    assert "import json" in hit_a.signature
    assert "import tomllib" in hit_b.signature
    assert hit_a.signature != hit_b.signature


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
    repo_a = tmp_path / "photos-config"
    (repo_a / ".git").mkdir(parents=True)
    repo_b = tmp_path / "other-repo"
    (repo_b / ".git").mkdir(parents=True)

    for ts, cmd in (
        (1000.0, "tools/upgrade/ship v3.4.1"),
        (4900.0, "tools/upgrade/ship v3.4.2"),
        (4950.0, "tools/upgrade/ship v3.4.3"),
        (4960.0, "curl -X POST http://192.0.2.10:8475/alerts/dismiss"),
    ):
        payload = {
            "conversationId": "s1",
            "cwd": str(repo_a),
            "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
        }
        _ = hook.handle("agy", "PreToolUse", payload, environ={}, now=ts)

    _ = adhoc.record_pre_tool(
        str(repo_b), "ssh server ls", host="agy", session_id="s2", now=4970.0
    )

    scoped = adhoc.scan_adhoc(cutoff=4500.0, repos=(repo_a,))
    assert len(scoped) == 2
    assert 'adhoc (photos-config): repo-script x2 "tools/upgrade/ship"' in scoped[0]
    assert f"(repo: {repo_a.resolve()})" in scoped[0]
    assert 'http-call x1 "curl POST http://192.0.2.10:8475/alerts/dismiss"' in scoped[1]

    all_items = adhoc.scan_adhoc(cutoff=4500.0)
    assert any("other-repo" in item and "ssh server" in item for item in all_items)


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


def test_extract_blocked_detail_recognizes_antigravity_owner_question() -> None:
    pane = (
        "Question 1/1: Approve the live install?\n"
        "> 1. Approve\n"
        "  2. Hold\n"
        "  3. Write-in...\n"
        "  ↑/↓ Navigate · enter Select · esc Skip\n"
        "esc to cancel"
    )
    assert adhoc.extract_blocked_detail(pane) == "owner question"
    help_line = "Keyboard: ↑/↓ Navigate  enter Select  esc Close"
    want = f"last line: {' '.join(help_line.split())}"
    assert adhoc.extract_blocked_detail(help_line) == want


def test_extract_blocked_detail_names_the_approval_prompt() -> None:
    pane = "Do you want to proceed?\n$ curl -H 'Authorization: Bearer abc123'\n"
    detail = adhoc.extract_blocked_detail(pane)

    assert detail.startswith("approval prompt: curl")
    assert "abc123" not in detail
    assert adhoc.extract_blocked_detail("Reason: none\n") == "Reason: none"
