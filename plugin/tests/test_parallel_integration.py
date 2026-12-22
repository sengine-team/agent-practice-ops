"""Integration concurrency and branch protection."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _unit_integration_helpers import git
from _worktree_merge_helpers import (
    _commit_file,
    _feature_worktree,
    _file_result,
    _init_repo,
    _integrate,
    _setup_env,
)
from agent_ops import (
    dispatch_worktree,
    merge_holds,
    verification_batch,
    verification_batch_checks,
)
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from agent_ops.verification_scratch import Scratch


def test_pipeline_waits_for_batch_and_requires_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import pipeline_git

    repo = tmp_path / "repo"
    state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    rec = _feature_worktree(repo, state, "d-rev", "review", "added.txt")
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    initial = batch.tip()
    tip = git(repo, "rev-parse", rec.branch)
    opts = pipeline_git.LandOptions(commit=tip, target_branch="master", state_dir=state)
    with batch.lease():
        assert "owns the target" in pipeline_git.fast_forward_land(rec, opts).detail
    member = verification_batch.Member(rec.dispatch_id, initial, tip)
    batch.record_member("planned", member)
    assert "pending" in pipeline_git.fast_forward_land(rec, opts).detail
    batch.record_member("cancelled", member)

    def fail(
        argv: list[str], scratch: Scratch, _timeout: float
    ) -> tuple[int, str, float]:
        assert git(scratch.checkout, "rev-parse", "HEAD") == tip
        return int(argv == ["just", "ci"]), "fixture", 0.0

    monkeypatch.setattr(verification_batch_checks, "command", fail)
    result = pipeline_git.fast_forward_land(rec, opts)
    assert "Full verification failed" in result.detail
    assert batch.tip() == initial


def test_independent_repositories_overlap_and_keep_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Barrier

    from agent_ops import dispatch_worktree_integration as integration
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

    barrier = Barrier(2, timeout=3)

    def run(group: list[DispatchWorktree], *_args: object) -> list[IntegrateResult]:
        _ = barrier.wait()
        return [r.result("pending") for r in group]

    monkeypatch.setattr(integration, "integrate_group", run)
    records = [
        DispatchWorktree(
            f"d-{i}",
            "ops",
            str(tmp_path / str(i % 2)),
            "wt",
            "branch",
            "base",
            "agent",
            0,
        )
        for i in range(3)
    ]
    rows = integration.integrate_pass(records, {}, None, tmp_path)
    assert [r.dispatch_id for r in rows] == ["d-0", "d-2", "d-1"]


def test_preview_releases_lock_and_rechecks_new_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import verification_cli

    repo = tmp_path / "repo"
    state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    rec = _feature_worktree(repo, state, "d-held", "builder", "unit.txt")
    _ = _file_result(repo, rec.dispatch_id)
    initial = git(repo, "rev-parse", "HEAD")

    def check(
        _req: verification_cli.EvidenceRequest,
    ) -> verification_cli.EvidenceOutcome:
        with dispatch_worktree.dispatch_lock(repo, state, fail_fast=True):
            _ = merge_holds.add_hold(
                merge_holds.new_hold(rec.dispatch_id, "review", "lead"), state_dir=state
            )
        return verification_cli.EvidenceOutcome("pass", "ok", "scope passed")

    monkeypatch.setattr(verification_cli, "run_merge_evidence", check)
    (result,) = _integrate(state)
    assert result.outcome == "pending"
    assert git(repo, "rev-parse", "HEAD") == initial
