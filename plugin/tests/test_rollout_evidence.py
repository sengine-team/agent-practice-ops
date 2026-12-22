"""Keep source, rollout, and Codex restart evidence tied to one live target."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    codex_restart,
    handoff_rollout,
    handoffs,
    release_receipts,
    release_rollout,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


def test_handoff_rollout_rejects_undeclared_host_and_bad_history() -> None:
    handoff = handoffs.add_handoff(
        handoffs.HandoffInput("ops", "Deploy", "Deploy", live_hosts=("tower",))
    )
    revision = "a" * 40
    with pytest.raises(handoff_rollout.RolloutError, match="not required"):
        _ = handoff_rollout.record(handoff, "other", "merged", revision, "receipt")
    malformed = replace(handoff, rollout=("tower installed not-a-revision receipt",))
    assert handoff_rollout.progress(malformed, "tower") == ("", "")


def test_restart_proof_rejects_invalid_current_identity(tmp_path: Path) -> None:
    before = tmp_path / "before.json"
    events = tmp_path / "events.jsonl"
    previous = JsonObject(
        host="tower",
        captured=10,
        sessions=[
            JsonObject(
                session="thread",
                pane="old-pane",
                tab="old-tab",
                process=1,
                model="model",
                effort="high",
                cwd="/repo",
                workspace="workspace",
            )
        ],
    )
    _ = before.write_text(json.dumps(previous), encoding="utf-8")
    _ = events.write_text("", encoding="utf-8")
    current = JsonObject(
        host="tower",
        captured=20,
        sessions=[
            JsonObject(
                session="thread",
                pane="new-pane",
                tab="new-tab",
                process=True,
                model="model",
                effort="high",
                cwd="/repo",
                workspace="workspace",
                started=15,
            )
        ],
    )
    receipt = codex_restart.verify(before, events, current, "a" * 40, ("market", "v"))
    assert receipt["checks"] == {"codex_restarted": False}
    with pytest.raises(ValueError, match="inventory"):
        _ = codex_restart.verify(
            before,
            events,
            JsonObject(captured=20, sessions=[]),
            "a" * 40,
            ("market", "v"),
        )


@pytest.mark.parametrize("shared", ["pane", "process", "tab"])
def test_restart_proof_rejects_shared_replacement_identity(
    tmp_path: Path, shared: str
) -> None:
    before = tmp_path / "before.json"
    events = tmp_path / "events.jsonl"
    originals = [
        JsonObject(
            session=session,
            pane=f"old-{session}",
            tab=f"old-tab-{session}",
            process=position,
            model="model",
            effort="high",
            cwd="/repo",
            workspace="workspace",
        )
        for position, session in enumerate(("one", "two"), start=1)
    ]
    _ = before.write_text(
        json.dumps(JsonObject(host="tower", captured=10, sessions=originals)),
        encoding="utf-8",
    )
    events_rows = [
        JsonObject(
            method="hook/completed",
            params=JsonObject(
                threadId=session,
                run=JsonObject(
                    startedAt=15,
                    source="plugin",
                    status="completed",
                    sourcePath="/cache/market/agent-ops/v/hooks/hooks.json",
                ),
            ),
        )
        for session in ("one", "two")
    ]
    _ = events.write_text(
        "".join(f"{json.dumps(row)}\n" for row in events_rows), encoding="utf-8"
    )
    current = JsonObject(
        host="tower",
        captured=20,
        sessions=[
            JsonObject(
                session=session,
                pane="shared-pane" if shared == "pane" else f"new-pane-{session}",
                tab="shared-tab" if shared == "tab" else f"new-tab-{session}",
                bound=True,
                process=99 if shared == "process" else 10 + position,
                model="model",
                effort="high",
                cwd="/repo",
                workspace="workspace",
                started=12,
            )
            for position, session in enumerate(("one", "two"), start=1)
        ],
    )
    receipt = codex_restart.verify(before, events, current, "a" * 40, ("market", "v"))
    assert receipt["checks"] == {"codex_restarted": False}
    assert all(
        row["deferred"] == f"replacement {shared} shared" for row in receipt["sessions"]
    )


def test_hook_events_ignore_out_of_order_success_after_failure(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"

    def event(moment: int, status: str) -> str:
        return json.dumps(
            {
                "method": "hook/completed",
                "params": {
                    "threadId": "thread",
                    "run": {
                        "startedAt": moment,
                        "source": "plugin",
                        "status": status,
                        "sourcePath": "/cache/market/agent-ops/v/hooks/hooks.json",
                    },
                },
            }
        )

    _ = events.write_text(event(15, "completed") + "\n", encoding="utf-8")
    assert codex_restart._events(events, 10, 20, "market", "v") == {"thread": 15}
    _ = events.write_text(
        "\n".join((event(15, "completed"), event(18, "failed"), event(16, "completed")))
        + "\n",
        encoding="utf-8",
    )
    assert codex_restart._events(events, 10, 20, "market", "v") == {}


def test_failed_post_install_check_records_broken_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = next(iter(release_receipts.profiles()))
    scope = JsonObject(
        operation="install",
        commit="a" * 40,
        digest="digest",
        candidate_receipt="candidate",
        contract="contract",
    )

    def reply(_host: str, data: JsonObject) -> JsonObject:
        return JsonObject(
            result="verified",
            sequence=data["sequence"],
            candidate_receipt="candidate",
            contract="contract",
            approval="owner",
            activation="active",
            resolution="resolved",
            live_receipt="receipt",
        )

    monkeypatch.setattr(release_rollout, "request", reply)
    pending = release_rollout._activate(tmp_path, host, scope, "owner")
    with pytest.raises(ValueError, match="deployment broken"):
        pending.finish(lambda _host, _sha: False)
    rows = release_receipts.read(tmp_path, sync=True)
    assert [row["result"] for row in rows] == ["pending", "broken"]
    assert rows[-1]["failure"] == "post-install drift"
