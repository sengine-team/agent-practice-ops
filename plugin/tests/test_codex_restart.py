"""Prove restart checks using saved session and hook fixtures only."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import codex_hook_evidence, codex_restart
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import Runner


@pytest.mark.parametrize(
    "case",
    [
        "pass",
        "old-pane",
        "old-tab",
        "same-process",
        "stale-event",
        "other-bundle",
        "missing",
        "duplicate",
        "other-model",
        "failed",
        "old-launch",
        "stale-identity",
    ],
)
def test_restart_proof(tmp_path: Path, case: str) -> None:
    before = tmp_path / "inventory"
    logs = tmp_path / "events"
    row = JsonObject(
        pane="p1",
        tab="t1",
        process=20,
        model="model",
        effort="high",
        cwd="/repo",
        session="thread",
        workspace="w1",
        status="deferred",
    )
    _ = before.write_text(
        json.dumps({"host": "tower", "captured": 100, "sessions": [row]})
    )
    row.update(
        bound=case != "stale-identity",
        pane="p1" if case == "old-pane" else "p2",
        tab="t1" if case == "old-tab" else "t2",
        process=20 if case == "same-process" else 21,
        started=80 if case == "old-launch" else 110,
        model="other" if case == "other-model" else "model",
    )
    current = JsonObject(
        host="tower",
        captured=150,
        sessions=[]
        if case == "missing"
        else [row, row]
        if case == "duplicate"
        else [row],
    )
    market = "other" if case == "other-bundle" else "market"
    hook = {
        "startedAt": 105 if case == "stale-event" else 120,
        "source": "plugin",
        "sourcePath": f"/cache/{market}/agent-ops/version/hooks/hooks.json",
        "status": "failed" if case == "failed" else "completed",
    }
    _ = logs.write_text(
        json.dumps(
            {"method": "hook/completed", "params": {"threadId": "thread", "run": hook}}
        )
    )
    receipt = codex_restart.verify(
        before, logs, current, "a" * 40, ("market", "version")
    )
    assert receipt["checks"] == {"codex_restarted": case == "pass"}


def test_inventory_preserves_busy_sessions_without_screen_text() -> None:
    from agent_ops.commands import CommandResult

    def run(args: Sequence[str]) -> CommandResult:
        if args[0] == "agent":
            data = {
                "agents": [
                    {
                        "agent": "codex",
                        "agent_status": "working",
                        "pane_id": "p",
                        "agent_session": {"value": "thread"},
                    }
                ]
            }
        elif args[1] == "list":
            data = {"panes": [{"pane_id": "p", "tab_id": "tab", "workspace_id": "w"}]}
        else:
            data = {"process_info": {}}
        return CommandResult(0, json.dumps({"result": data}))

    def blocked(_run: Runner, _pane: str) -> str:
        raise ValueError("private draft")

    inventory = codex_restart.inventory(run, 100, blocked, lambda _argv: ([], {}))
    saved = json.dumps(inventory)
    assert "thread" in saved
    assert "deferred" in saved
    assert "private draft" not in saved


def test_inherited_herdr_identity() -> None:
    raw = b"HERDR_PANE_ID=p2\0HERDR_WORKSPACE_ID=w1\0HERDR_TAB_ID=t2\0"
    assert codex_hook_evidence.matches_environment(raw, "p2", "t2", "w1")
    for bad in (
        b"",
        raw.replace(b"p2", b"p1"),
        raw.replace(b"t2", b"t1"),
        raw.replace(b"w1", b"w2"),
        raw + raw,
    ):
        assert not codex_hook_evidence.matches_environment(bad, "p2", "t2", "w1")
