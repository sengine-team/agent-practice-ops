"""Scoped merge verification evidence for dispatch worktrees."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, Unpack

from agent_ops import briefs

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult
    from agent_ops.verification_batch import Batch


class _Verification(TypedDict, total=False):
    batch: Batch | None
    force_full: bool


def tiered_evidence(
    rec: DispatchWorktree,
    revisions: tuple[str, str],
    git_run: Runner,
    state_dir: Path | None,
    **verification: Unpack[_Verification],
) -> IntegrateResult | None:
    """Run scoped merge evidence when enrolled; return a blocking result or None."""
    if unknown := verification.keys() - _Verification.__annotations__.keys():
        raise TypeError(f"Unexpected verification options: {sorted(unknown)}")
    batch = verification.get("batch")
    target, oid = revisions
    target_ref = f"refs/heads/{target}"
    target_sha = git_run(
        ["-C", rec.repo, "rev-parse", "--verify", "-q", target_ref]
    ).stdout.strip()
    base_sha = git_run(["-C", rec.repo, "merge-base", target_ref, oid]).stdout.strip()
    if not target_sha or not base_sha:
        return rec.result("deferred", "cannot resolve verification target or base")
    from agent_ops import verification_cli

    with batch.checking() if batch is not None else nullcontext():
        out = verification_cli.run_merge_evidence(
            verification_cli.EvidenceRequest(
                repo=Path(rec.repo),
                base=base_sha,
                target=target_sha,
                candidate=oid,
                run_id=rec.dispatch_id,
                state_dir=state_dir,
                force_full=verification.get("force_full", False),
            )
        )
    if batch is not None and batch.tip() != target_sha:
        return rec.result("deferred", "target branch moved during verification")
    if out.status == "not-enrolled":
        return None
    if out.status == "hold":
        return rec.result("pending", out.detail)
    sev = "info" if out.status == "pass" else "blocker"
    verb = "pass" if out.status == "pass" else "fail"
    brief = briefs.add_brief(
        briefs.BriefInput(
            rec.division,
            f"gate: {verb} {rec.dispatch_id}",
            f"commit: {oid}\n{out.summary}",
            sev,
            Path(rec.repo).name,
            rec.dispatch_id,
            work="history" if sev == "info" else "",
        ),
        state_dir=state_dir,
    )
    if out.status != "pass":
        return rec.result("failed", out.detail, brief_id=brief.id)
    return _target_check(rec, git_run, target_ref, target_sha)


def _target_check(
    rec: DispatchWorktree, git_run: Runner, target_ref: str, target_sha: str
) -> IntegrateResult | None:
    now_sha = git_run(
        ["-C", rec.repo, "rev-parse", "--verify", "-q", target_ref]
    ).stdout.strip()
    if now_sha != target_sha:
        return rec.result("deferred", "target branch moved during verification")
    return None
