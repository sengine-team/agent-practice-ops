"""Pre-delete hold, tip, and dirty-edit rechecks for worktrees and leftover branches."""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

from agent_ops import cleanup_proofs, cleanup_stale_dirty, merge_holds

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.cleanup_proofs import SupersessionProof
    from agent_ops.cleanup_prune import ReapDecision, WorktreeSubject
    from agent_ops.commands import Runner


def rev_oid(git: Runner, path: Path, rev: str) -> str:
    """Resolve ``rev`` in ``path`` to a normalized full commit OID, or empty string."""
    res = git(["-C", str(path), "rev-parse", "--verify", "-q", rev])
    return cleanup_proofs.norm_oid(res.stdout) if res.returncode == 0 else ""


def verified_worktree_tip(git: Runner, repo: Path, worktree: Path, branch: str) -> str:
    """Return the verified commit OID when worktree HEAD matches ``refs/heads/<branch>``."""
    head = git(["-C", str(worktree), "symbolic-ref", "--quiet", "--short", "HEAD"])
    if head.returncode != 0 or head.stdout.strip() != branch:
        return ""
    tip = rev_oid(git, worktree, "HEAD")
    return tip if tip and tip == rev_oid(git, repo, f"refs/heads/{branch}") else ""


def holds_still_allow(
    state: Path | None,
    ident: str,
    branch: str,
    *,
    superseded_tip: str = "",
    allowed_hold_ids: frozenset[str] = frozenset(),
) -> bool:
    """Reload active merge holds from disk immediately before deleting."""
    if state is None:
        return True
    try:
        holds = merge_holds.load_holds(state)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return False
    keys = {k for k in (ident, branch) if k}
    for hold in holds:
        if hold.released is not None or hold.key not in keys:
            continue
        info = cleanup_proofs.superseded_hold_info(hold) if superseded_tip else None
        if info is None or info[1] != superseded_tip or hold.id not in allowed_hold_ids:
            return False
    return True


def worktree_tip_matches(
    git: Runner, repo: Path, worktree: Path, branch: str, expected_tip: str
) -> bool:
    """True when ``worktree`` is on ``branch`` and HEAD and branch equal ``expected_tip``."""
    want = cleanup_proofs.norm_oid(expected_tip)
    head = (
        git(["-C", str(worktree), "symbolic-ref", "--quiet", "--short", "HEAD"])
        if want and worktree.is_dir() and repo.is_dir()
        else None
    )
    return (
        head is not None
        and head.returncode == 0
        and head.stdout.strip() == branch
        and rev_oid(git, worktree, "HEAD") == want
        and rev_oid(git, repo, f"refs/heads/{branch}") == want
    )


def pre_delete_refusal(
    git: Runner,
    state_dir: Path | None,
    sub: WorktreeSubject,
    decision: ReapDecision,
) -> str | None:
    """Recheck active holds, dirty timestamps, and verified tip immediately before delete."""
    if not holds_still_allow(
        state_dir,
        sub.ident,
        sub.branch,
        superseded_tip=decision.superseded_tip,
        allowed_hold_ids=decision.allowed_hold_ids,
    ):
        return f"{sub.ident}: merge hold"
    cutoff = decision.dirty_cutoff
    if cutoff is not None and cleanup_stale_dirty.has_newer_dirty_edits(
        git, sub.worktree, cutoff
    ):
        return f"{sub.ident}: dirty"
    if not worktree_tip_matches(git, sub.repo, sub.worktree, sub.branch, sub.tip):
        return f"{sub.ident}: tip changed"
    return None


def branch_hold_checker(
    state_dir: Path | None, sub: WorktreeSubject, decision: ReapDecision
) -> Callable[[], bool]:
    """Return a disk-reloading hold predicate checked right before branch deletion."""
    return functools.partial(
        holds_still_allow,
        state_dir,
        sub.ident,
        sub.branch,
        superseded_tip=decision.superseded_tip,
        allowed_hold_ids=decision.allowed_hold_ids,
    )


def remove_failure_reason(
    sub: WorktreeSubject, allow_branch: Callable[[], bool]
) -> str:
    """Format refusal reason when worktree/branch removal stops on a hold or error."""
    return f"{sub.ident}: {'remove failed' if allow_branch() else 'merge hold'}"


def branch_force_decision(
    repo: Path,
    branch: str,
    did: str,
    tip: str,
    superseded_proofs: Mapping[str, SupersessionProof],
) -> tuple[bool, str, frozenset[str]]:
    """Return ``(allowed, superseded_tip, allowed_hold_ids)`` for a superseded branch."""
    proof = superseded_proofs.get(did)
    ok = (
        proof is not None
        and proof.repo == repo.resolve()
        and proof.branch == branch
        and proof.tip == tip
    )
    return (
        (True, proof.tip, proof.hold_ids)
        if ok and proof is not None
        else (False, "", frozenset())
    )


def merged_branch_hold_guard(
    repo: Path,
    branch: str,
    did: str,
    tip: str,
    superseded_proofs: Mapping[str, SupersessionProof],
) -> tuple[bool, str, frozenset[str]]:
    """Return ``(allowed, superseded_tip, allowed_hold_ids)`` for a merged leftover branch."""
    proof = superseded_proofs.get(did) if did else None
    if proof is None or not proof.hold_ids:
        return True, "", frozenset()
    return branch_force_decision(repo, branch, did, tip, superseded_proofs)
