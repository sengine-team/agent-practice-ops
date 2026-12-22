"""Close finite runs after their approved work has landed and claims have cleared."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import claims, gitrun, ledger, plan_report, units
from agent_ops.integration import integration_branch
from agent_ops.runs import locked_run, log_event
from agent_ops.tiers import is_read_only_mode

if TYPE_CHECKING:
    from agent_ops.declare import Run


def _published_batch_member(folder: Path, run_id: str, merge: str) -> bool:
    published = False
    batch = folder.parent / "verification-batch" / "master"
    for event in reversed(ledger.read(batch)):
        if event.kind in ("published", "reverted"):
            published = event.kind == "published"
        if (
            event.kind == "member-published"
            and event.fields.get("dispatch") == run_id
            and event.fields.get("commit") == merge
        ):
            return published
    return False


def _landing_pending(repo: Path, run_id: str, plan: units.Units) -> bool:
    if all(is_read_only_mode(row.mode) for row in plan.units):
        return False
    primary = str(units.main_checkout(repo))
    target = gitrun.run_git(primary, "symbolic-ref", "-q", "HEAD")
    if not target or target.startswith(f"refs/heads/run/{run_id}/"):
        return True
    tip = f"refs/heads/{integration_branch(run_id)}"
    landed = tip
    if (folder := units.units_dir(repo, run_id)) is not None:
        latest = next(
            (
                row
                for row in reversed(ledger.read(folder))
                if row.kind in ("batch-registered", "batch-published")
            ),
            None,
        )
        if latest is not None:
            landed_merge = latest.fields.get("commit")
            if (
                latest.kind != "batch-published"
                or latest.fields.get("candidate")
                != (gitrun.run_git(primary, "rev-parse", tip) or "").strip()
                or not isinstance(landed_merge, str)
                or not _published_batch_member(folder, run_id, landed_merge)
            ):
                return True
            landed = landed_merge
    found = gitrun.run_git_result(
        primary, "merge-base", "--is-ancestor", landed, target.strip()
    )
    return found is None or found.returncode != 0


def offer_completed_run(repo: Path, run_id: str, folder: Path, now: float) -> None:
    """Record the exact integration tip a completed run can offer for landing."""
    tip = gitrun.run_git(
        str(repo), "rev-parse", "--verify", f"refs/heads/{integration_branch(run_id)}"
    )
    if not tip:
        return
    candidate = tip.strip()
    if not any(
        row.kind == "landing-ready" and row.fields.get("candidate") == candidate
        for row in ledger.read(folder)
    ):
        ledger.append(folder, "landing-ready", now, candidate=candidate)


def completion_status(
    run: Run,
    state: units.PlanState,
    merged: frozenset[str],
    now: float,
    *,
    external: frozenset[str] = frozenset(),
) -> tuple[str, str]:
    """Return the display status and why finished work is still open."""
    if (
        not run.units_repo
        or run.status != "running"
        or not state.finite_work_finished(merged, external=external)
    ):
        return run.status, ""
    if external:
        return "complete", "external landings recorded; awaiting manual end"
    assert state.units is not None
    repo = Path(run.units_repo)
    if _landing_pending(repo, run.id, state.units):
        return (
            "complete, awaiting landing",
            "all approved units finished, awaiting landing in the primary checkout",
        )
    live = claims.live_units(repo, run.id, now) - merged
    if live:
        return "complete", f"waiting for active claims: {', '.join(sorted(live))}"
    if now < run.deadline and run.draining_since is None:
        return "complete", "all approved units finished, awaiting tick"
    return "complete", ""


def close_finished(
    run: Run,
    state: units.PlanState,
    merged: frozenset[str],
    now: float,
    *,
    dry_run: bool,
) -> bool:
    """Close a run whose approved units are known to be finished."""
    assert run.units_repo is not None
    assert state.units is not None
    repo = Path(run.units_repo)
    if (
        _landing_pending(repo, run.id, state.units)
        or claims.live_units(repo, run.id, now) - merged
    ):
        return False
    if dry_run:
        return True
    plan_report.reconcile(repo, run.id, state, merged, now)
    with locked_run(run.id) as saved:
        if (
            saved is None
            or saved.status != "running"
            or saved.draining_since is not None
            or saved.deadline <= now
            or units.plan_state(repo, run.id) != state
        ):
            return False
        saved.status = "ended"
    log_event("end", run=run.id, by="tick", reason="approved units finished")
    return True
