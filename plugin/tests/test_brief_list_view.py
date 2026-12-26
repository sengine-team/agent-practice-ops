"""Focused tests for brief reconcile --apply and routine info work='history' emission."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    brief_records,
    briefs,
    cli,
    dispatch_queue_launch,
    dispatch_queue_store,
    dispatch_worker_brief,
    divisions,
)
from agent_ops.jsontypes import loads_object
from agent_ops.recipe_exec.records import Record
from agent_ops.recipe_exec.report import LiveReporter
from agent_ops.recipe_runner.core import GateBrief

if TYPE_CHECKING:
    import pytest


def test_reconcile_apply_promotes_routine_review_across_divisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("AGENT_OPS_DIVISION", raising=False)
    root = tmp_path / "agent-ops"
    (root / "briefs").mkdir(parents=True)
    base = brief_records.Brief(
        "b1", "alpha", "Queued dispatch started", "ok", "info", 1
    )
    _ = (root / "briefs/alpha.json").write_text(
        json.dumps(
            [
                base.to_dict(),
                replace(base, id="b-hold", summary="hold: manual check").to_dict(),
                replace(base, id="b-fail", title="gate: fail").to_dict(),
                replace(base, id="b-action", work="action").to_dict(),
                replace(base, id="b-dec", severity="decision").to_dict(),
            ]
        )
    )
    _ = (root / "briefs/beta.json").write_text(
        json.dumps(
            [
                replace(base, id="b2", division="beta", title="Scope report").to_dict(),
                replace(
                    base, id="b-link", division="beta", handoff_id="h-missing"
                ).to_dict(),
            ]
        )
    )

    assert cli.main(["brief", "reconcile", "--apply", "--json"]) == 0
    out = loads_object(capsys.readouterr().out)
    assert out is not None
    assert out["preview"] is False
    assert out["applied"] == 2
    assert out["divisions"] == {"alpha": ["b1"], "beta": ["b2"]}

    alpha = {b.id: b for b in briefs.list_briefs("alpha", state_dir=root)}
    beta = {b.id: b for b in briefs.list_briefs("beta", state_dir=root)}
    assert alpha["b1"].work == "history"
    assert alpha["b-hold"].work == ""
    assert alpha["b-fail"].work == ""
    assert alpha["b-action"].work == "action"
    assert alpha["b-dec"].work == ""
    assert beta["b2"].work == "history"
    assert beta["b-link"].work == ""


def test_routine_info_emitters_set_history_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    entry = dispatch_queue_store.QueuedDispatch(
        id="q-1",
        queued_at=1.0,
        repo=str(tmp_path / "repo"),
        task="test task",
        mode="build",
        division="tools",
    )
    started = dispatch_queue_launch.write_brief(entry, "Started", "ok", bad=False)
    failed = dispatch_queue_launch.write_brief(entry, "Failed", "boom", bad=True)
    assert started.work == "history"
    assert failed.work == ""

    rec = Record(
        id="r-1",
        division="tools",
        repo=str(tmp_path / "repo"),
        expected_sha="a" * 40,
        argv=("just", "ci"),
        timeout_s=60,
        status="passed",
        created=1.0,
        started=1.0,
        log_path="",
        brief_id="",
        dispatch_id="",
    )
    gate_id = LiveReporter().gate(rec, GateBrief(title="gate: pass", summary="ok"))
    gate = next(
        b
        for b in briefs.list_briefs("tools", state_dir=tmp_path / "agent-ops")
        if b.id == gate_id
    )
    assert gate.work == "history"

    div = divisions.Division(name="tools")
    inv = dispatch_worker_brief.worker_brief(
        dispatch_worker_brief.DispatchContext(
            repo=Path("/tmp/repo"),
            div=div,
            mode="investigate",
            dispatch_id="d-1",
            sidecar=None,
        ),
        "inspect",
        "codex",
    )
    bld = dispatch_worker_brief.worker_brief(
        dispatch_worker_brief.DispatchContext(
            repo=Path("/tmp/repo"),
            div=div,
            mode="build",
            dispatch_id="d-2",
            sidecar=None,
        ),
        "fix",
        "codex",
    )
    assert "--work history" in inv
    assert "--work history" not in bld
