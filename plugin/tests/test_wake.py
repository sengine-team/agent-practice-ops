"""Tests for shared Herdr state-gated pointer wake transport and stuck-handoff scan."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import handoffs_deliver, wake
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _herdr_stub(
    agents: list[dict[str, object]],
    calls: list[list[str]],
    *,
    list_rc: int = 0,
    prompt_rc: int = 0,
):
    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        if cmd[:2] == ["agent", "list"]:
            if list_rc != 0:
                return CommandResult(list_rc, "", "herdr offline")
            return CommandResult(0, json.dumps({"result": {"agents": agents}}), "")
        if cmd[:2] == ["agent", "prompt"]:
            return CommandResult(prompt_rc, "ok" if prompt_rc == 0 else "", "err")
        return CommandResult(0, "", "")

    return run


@pytest.mark.parametrize(
    ("status", "focused"),
    [("idle", True), ("done", False), ("working", False), ("drafting", False)],
)
def test_legacy_wake_never_calls_pty(
    tmp_path: Path, status: str, *, focused: bool
) -> None:
    calls: list[list[str]] = []
    agents = [
        {
            "name": "ovr-ap",
            "pane_id": "wH2:p2E",
            "agent_status": status,
            "focused": focused,
        }
    ]
    result = wake.wake_agent(
        "ovr-ap",
        "Keep queued",
        opts=wake.WakeOptions(herdr=_herdr_stub(agents, calls)),
    )
    assert result.outcome == "deferred"
    assert calls == [["agent", "list"]]
    assert not (tmp_path / "prompts").exists()


def test_wake_sleeping_desk_defers_without_automatic_start(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    opts = wake.WakeOptions(herdr=_herdr_stub([], calls))
    for allow, expected in ((True, "deferred"), (False, "sleeping")):
        result = wake.wake_agent("oversee", "Digest", wake_if_sleeping=allow, opts=opts)
        assert result.outcome == expected
    assert calls == [["agent", "list"], ["agent", "list"]]


def test_wake_working_blocked_and_failures(tmp_path: Path) -> None:
    working_calls: list[list[str]] = []
    working = wake.wake_agent(
        "ovr-pd",
        "Body",
        opts=wake.WakeOptions(
            herdr=_herdr_stub(
                [{"name": "ovr-pd", "agent_status": "working"}], working_calls
            ),
        ),
    )
    assert working.outcome == "deferred"
    assert working.status == "working"
    assert working_calls == [["agent", "list"]]

    blocked_calls: list[list[str]] = []
    blocked = wake.wake_agent(
        "ovr-pd",
        "Body",
        opts=wake.WakeOptions(
            herdr=_herdr_stub(
                [{"name": "ovr-pd", "agent_status": "blocked"}], blocked_calls
            ),
        ),
    )
    assert blocked.outcome == "blocked"
    assert blocked.status == "blocked"
    assert blocked_calls == [["agent", "list"]]

    list_fail = wake.wake_agent(
        "ovr-pd",
        "Body",
        opts=wake.WakeOptions(herdr=_herdr_stub([], [], list_rc=1)),
    )
    assert list_fail.outcome == "deferred"


def test_scan_and_delivery_skip_obsolete_decision_handoffs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert wake.scan_stuck_handoffs(state, now=5000.0) == []
    folder = state / "handoffs"
    folder.mkdir(parents=True)
    defaults = {"division": "oversee", "message": "m", "created": 1000.0}
    entries = [
        {"id": "h-old", "title": "Stuck mirror"},
        {"id": "h-fresh", "title": "Fresh task", "created": 4000.0},
        {"id": "h-delivered", "title": "No action", "delivered": 3200.0},
        {"id": "h-recent", "title": "Delivered recently", "delivered": 3201.0},
        {
            "id": "h-linked",
            "title": "Run started",
            "delivered": 1100.0,
            "runs": ["r-linked"],
        },
        {"id": "h-done", "title": "Finished", "delivered": 1100.0, "done": 1200.0},
        {"id": "h-old-dialog", "title": "Superseded dialog"},
        {"id": "h-cleared-primary-review", "title": "Cleared question review"},
        {"id": "h-live-dialog", "title": "Visible dialog"},
        {"id": "h-cleared-review", "title": "Cleared question recovery"},
        {"id": "h-cleared-stale", "title": "Cleared stale dialog"},
        {"id": "h-cleared-stale-legacy", "title": "Cleared legacy stale dialog"},
    ]
    (folder / "oversee.json").write_text(
        json.dumps([defaults | entry for entry in entries])
    )
    (folder / "broken.json").write_text("{not-json")
    (state / "decisions.json").write_text(
        json.dumps(
            [
                {"kind": "unknown", "cleared": 1100.0, "route_receipt": "h-old-dialog"},
                {
                    "kind": "question",
                    "cleared": 1200.0,
                    "route_receipt": "h-old",
                    "review_receipt": "h-cleared-primary-review",
                    "review-recovery-parent_receipt": "h-cleared-review",
                    "stale-oversee_receipt": "h-cleared-stale",
                    "stale_receipt": "h-cleared-stale-legacy",
                },
                {
                    "kind": "question",
                    "active": False,
                    "cleared": None,
                    "review-recovery-oversee_receipt": "h-live-dialog",
                },
            ]
        )
    )
    assert wake.scan_stuck_handoffs(state, now=5000.0) == [
        "handoff: stuck >30m [oversee] h-old — Stuck mirror",
        "handoff: delivered without action for 30m [oversee] h-delivered — No action",
        "handoff: stuck >30m [oversee] h-live-dialog — Visible dialog",
    ]

    monkeypatch.setattr(
        wake,
        "wake_agent",
        lambda target, *_a, **_kw: wake.WakeResult("prompted", target),
    )
    delivered, failed = handoffs_deliver.deliver_pending(now=5000.0)
    assert not failed
    assert [item.id for item in delivered] == ["h-old", "h-fresh", "h-live-dialog"]
