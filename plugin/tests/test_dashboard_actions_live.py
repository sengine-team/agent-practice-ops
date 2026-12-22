"""Exercise the dashboard against the native hold ledger and landing lock."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from agent_ops import dashboard_actions as actions
from agent_ops import dispatch_worktree, merge_holds
from agent_ops._dashboard_action_holds import HoldStores
from agent_ops._dashboard_action_requests import Action, Receipt, StoredReceipt
from agent_ops.merge_holds_cli import note_detail

if TYPE_CHECKING:
    from pathlib import Path


def test_hold_release_contends_with_real_landing_and_replays(tmp_path: Path) -> None:
    repo, dispatch = tmp_path / "repo", "d-20261216-2110-f9ee"
    repo.mkdir()
    record = dispatch_worktree.DispatchWorktree(
        dispatch,
        "practice",
        str(repo),
        str(repo / "worktree"),
        f"dispatch/{dispatch}",
        "base",
        "worker",
        1,
    )
    dispatch_worktree.upsert_record(record, tmp_path)
    hold = merge_holds.add_hold(
        merge_holds.new_hold(dispatch, "owner review", "owner"), state_dir=tmp_path
    )
    live = actions.LiveStores(tmp_path)
    detail = live.detail("holds", hold.id)
    assert detail is not None
    payload = {
        "request_id": str(uuid4()),
        "kind": "hold.release",
        "target_id": hold.id,
        "expected_revision": detail["revision"],
        "input": {"note": "review complete"},
    }
    with (
        dispatch_worktree.dispatch_lock(repo, tmp_path),
        pytest.raises(actions.ActionError, match="Landing is in progress"),
    ):
        actions.apply(live, payload, actor="owner", now=100)
    assert merge_holds.load_holds(tmp_path)[0].released is None

    changed = note_detail(hold, "new scope", state_dir=tmp_path)
    with pytest.raises(actions.ActionError, match="target changed"):
        actions.apply(live, payload, actor="owner", now=100)
    detail = live.detail("holds", hold.id)
    assert detail is not None
    payload["expected_revision"] = detail["revision"]
    receipt = actions.apply(live, payload, actor="owner", now=100)
    restarted = actions.LiveStores(tmp_path)
    assert actions.apply(restarted, payload, actor="owner", now=200) == receipt
    assert (
        actions.lookup(restarted, receipt.request_id, actor="owner").receipt == receipt
    )
    (released,) = merge_holds.load_holds(tmp_path)
    assert (released.released, released.release_note, released.detail) == (
        100,
        "review complete",
        changed.detail,
    )


def test_add_hold_blocks_ready_dispatch_until_recorded_release(tmp_path: Path) -> None:
    from _worktree_merge_helpers import _feature_worktree, _git, _init_repo
    from agent_ops import briefs

    repo = tmp_path / "repo"
    _init_repo(repo, branch="master")
    record = _feature_worktree(repo, tmp_path, "d-proof", "worker")
    live = actions.LiveStores(tmp_path)
    assert live.detail("holds", record.dispatch_id) is None
    tip = _git(repo, "rev-parse", f"refs/heads/{record.branch}")
    _ = briefs.add_brief(
        briefs.BriefInput(
            record.division,
            "gate: pass",
            f"commit: {tip}",
            "info",
            repo.name,
            record.dispatch_id,
        ),
        state_dir=tmp_path,
    )
    detail = live.detail("holds", record.dispatch_id)
    assert detail is not None
    assert detail["allowed_actions"] == ["hold.add"]
    add = {
        "request_id": str(uuid4()),
        "kind": "hold.add",
        "target_id": record.dispatch_id,
        "expected_revision": detail["revision"],
        "input": {"reason": "owner review"},
    }
    held = actions.apply(live, add, actor="owner", now=100)
    pending = dispatch_worktree.integrate_dispatch(
        record, state_dir=tmp_path, agent_statuses={}
    )
    assert (pending.outcome, pending.brief_id) == ("pending", held.result_id)
    detail = live.detail("holds", held.result_id)
    assert detail is not None
    assert detail["allowed_actions"] == ["hold.release"]
    release = {
        "request_id": str(uuid4()),
        "kind": "hold.release",
        "target_id": held.result_id,
        "expected_revision": detail["revision"],
        "input": {"note": "Reviewed"},
    }
    _ = actions.apply(live, release, actor="owner", now=200)
    assert _git(repo, "rev-parse", "master") == record.base_commit
    assert (
        actions.apply(actions.LiveStores(tmp_path), add, actor="owner", now=300) == held
    )


def test_new_hold_cannot_replace_an_existing_id(tmp_path: Path) -> None:
    hold = merge_holds.add_hold(
        merge_holds.new_hold("d-1", "owner review", "owner"), state_dir=tmp_path
    )
    action = Action("r-1", "hold.add", "d-2", "rev", "reason", "owner review")
    receipt = Receipt(
        "r-1", "hold.add", "d-2", "2026-12-22T00:00:00+00:00", hold.id, "held"
    )
    with pytest.raises(OSError, match="collides with an existing hold"):
        HoldStores(tmp_path).save_hold(action, StoredReceipt("f", receipt))
    assert merge_holds.load_holds(tmp_path) == [hold]
