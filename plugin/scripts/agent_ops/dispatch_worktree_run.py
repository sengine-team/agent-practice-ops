"""Register an approved completed run in the standalone batch queue."""

from __future__ import annotations

import sys
from pathlib import Path

from agent_ops import (
    briefs,
    division_pause,
    divisions,
    divisions_match,
    ledger,
    verification_batch,
)
from agent_ops import dispatch_worktree_store as _store
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree_store import DispatchWorktree, dispatch_lock
from agent_ops.dispatch_worktree_target import commit_refusal, gate_readiness
from agent_ops.integration import (
    INTEGRATION_FILE,
    IntegrationError,
    integrator_worktree,
    recorded_base,
)
from agent_ops.integration import integration_branch as run_branch
from agent_ops.runs import all_runs


def is_completed_run(rec: DispatchWorktree) -> bool:
    return rec.branch == f"run/{rec.dispatch_id}/integration"


def register_completed_run(repo: Path, run_id: str, now: float) -> None:
    """Register a completed integration tip only with an exact landing brief."""
    git = make_runner("git")
    with dispatch_lock(repo):
        batch = verification_batch.tracked_batch(repo, "master", git)
        if batch is None or not verification_batch.enabled(batch):
            return
        folder = batch.folder.parents[1] / run_id
        base = recorded_base(folder / INTEGRATION_FILE)
        if base is None or _store.find_worktree(run_id) is not None:
            return
        division = divisions_match.resolve_division(repo, divisions.load_divisions())
        rec = DispatchWorktree(
            run_id,
            division.name,
            str(repo),
            str(integrator_worktree(repo, run_id)),
            run_branch(run_id),
            base,
            "",
            now,
        )
        code, tip = batch.run("rev-parse", "--verify", f"refs/heads/{rec.branch}")
        if code or gate_readiness(rec, None) or commit_refusal(rec, tip, None):
            return
        if not any(
            row.kind == "landing-ready" and row.fields.get("candidate") == tip
            for row in ledger.read(folder)
        ):
            return
        _store.require_launch_state(division.name)
        ledger.append(folder, "batch-registered", now, candidate=tip)
        _store.upsert_record(rec)


def register_ready_runs(now: float) -> None:
    for run in division_pause.unpaused(all_runs()):
        if run.status == "running" and run.units_repo and run.deadline > now:
            try:
                register_completed_run(Path(run.units_repo), run.id, now)
            except divisions.StateReadError as exc:
                briefs.report_unreadable(exc)
            except (IntegrationError, OSError, ValueError) as exc:
                _report(run.id, exc)


def _report(run_id: str, error: Exception) -> None:
    summary = f"{run_id}: {error}"
    _ = sys.stderr.write(f"agent-ops: batch registration failed for {summary}\n")
    item = briefs.BriefInput(
        divisions.OVERSEE_DIVISION,
        f"Run {run_id} could not be registered for its batch",
        summary,
        severity="blocker",
    )
    try:
        _ = briefs.add_brief(item, reuse_open=True)
    except divisions.StateReadError as exc:
        briefs.report_unreadable(exc)
