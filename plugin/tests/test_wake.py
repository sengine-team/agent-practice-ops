"""Tests for shared Herdr state-gated pointer wake transport and stuck-handoff scan."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import handoffs_deliver, wake
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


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


def test_wake_sleeping_starts_oversee_without_prompt(tmp_path: Path) -> None:
    herdr_calls: list[list[str]] = []
    ops_calls: list[list[str]] = []

    def fake_ops(args: Sequence[str]) -> CommandResult:
        ops_calls.append(list(args))
        return CommandResult(0, "", "")

    opts = wake.WakeOptions(
        state_dir=tmp_path,
        herdr=_herdr_stub([], herdr_calls),
        ops_runner=fake_ops,
    )
    res = wake.wake_agent(
        "ovr-pd",
        "Check mirror",
        division="pdomain",
        wake_if_sleeping=True,
        opts=opts,
    )
    assert res.outcome == "started"
    assert res.agent == "ovr-pd"
    assert ops_calls == [["oversee", "pdomain"]]
    assert not any(c[:2] == ["agent", "prompt"] for c in herdr_calls)

    sleeping = wake.wake_agent(
        "oversee",
        "Digest ready",
        wake_if_sleeping=False,
        opts=opts,
    )
    assert sleeping.outcome == "sleeping"
    assert ops_calls == [["oversee", "pdomain"]]


def test_wake_sleeping_start_failure_returns_failed(tmp_path: Path) -> None:
    herdr_calls: list[list[str]] = []

    def fail_ops(_args: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "boom")

    res = wake.wake_agent(
        "oversee",
        "Digest",
        wake_if_sleeping=True,
        opts=wake.WakeOptions(
            state_dir=tmp_path,
            herdr=_herdr_stub([], herdr_calls),
            ops_runner=fail_ops,
        ),
    )
    assert res.outcome == "failed"
    assert "boom" in res.detail


def test_wake_idle_and_done_write_pointer_and_prompt(tmp_path: Path) -> None:
    for status in ("idle", "done"):
        herdr_calls: list[list[str]] = []
        ops_calls: list[list[str]] = []
        agents: list[dict[str, object]] = [
            {"name": "ovr-pd", "agent_status": status, "pane_id": "w1:p1"}
        ]
        res = wake.wake_agent(
            "ovr-pd",
            f"Body for {status}",
            division="pdomain",
            opts=wake.WakeOptions(
                state_dir=tmp_path,
                herdr=_herdr_stub(agents, herdr_calls),
                ops_runner=lambda a, bag=ops_calls: (
                    bag.append(list(a)) or CommandResult(0, "", "")
                ),
            ),
        )
        assert res.outcome == "prompted"
        assert res.status == status
        assert res.prompt_path is not None
        assert res.prompt_path == tmp_path / "prompts" / "wake-ovr-pd.md"
        assert res.prompt_path.read_text(encoding="utf-8") == f"Body for {status}\n"
        assert ops_calls == []
        prompt_cmd = next(c for c in herdr_calls if c[:2] == ["agent", "prompt"])
        assert prompt_cmd == [
            "agent",
            "prompt",
            "ovr-pd",
            f"Read {res.prompt_path} and follow it.",
        ]


def test_wake_working_blocked_and_failures(tmp_path: Path) -> None:
    working_calls: list[list[str]] = []
    working = wake.wake_agent(
        "ovr-pd",
        "Body",
        opts=wake.WakeOptions(
            state_dir=tmp_path,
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
            state_dir=tmp_path,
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
        opts=wake.WakeOptions(state_dir=tmp_path, herdr=_herdr_stub([], [], list_rc=1)),
    )
    assert list_fail.outcome == "failed"

    prompt_fail = wake.wake_agent(
        "ovr-pd",
        "Body",
        opts=wake.WakeOptions(
            state_dir=tmp_path,
            herdr=_herdr_stub(
                [{"name": "ovr-pd", "agent_status": "idle"}], [], prompt_rc=1
            ),
        ),
    )
    assert prompt_fail.outcome == "failed"


def test_wake_custom_transport_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    recorded: list[tuple[str, str]] = []

    class FakeTransport:
        def list_agents(self) -> list[JsonObject] | None:
            return [JsonObject(name="oversee", agent_status="idle")]

        def start_oversee(self, division: str | None) -> CommandResult:
            return CommandResult(0, division or "", "")

        def prompt_agent(self, agent: str, pointer: str) -> CommandResult:
            recorded.append((agent, pointer))
            return CommandResult(0, "", "")

    res = wake.wake_agent(
        "oversee",
        "Hello via custom seam",
        opts=wake.WakeOptions(transport=FakeTransport()),
    )
    assert res.outcome == "prompted"
    assert res.prompt_path == tmp_path / "prompts" / "wake-oversee.md"
    assert recorded == [("oversee", f"Read {res.prompt_path} and follow it.")]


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
    herdr = _herdr_stub([{"name": "oversee", "agent_status": "idle"}], [])
    delivered, failed = handoffs_deliver.deliver_pending(
        now=5000.0, herdr=herdr, ops_runner=herdr
    )
    assert not failed
    assert [item.id for item in delivered] == ["h-old", "h-fresh", "h-live-dialog"]
