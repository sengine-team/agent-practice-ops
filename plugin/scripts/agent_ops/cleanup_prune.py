"""Deterministic supersession, patch-id, and scoped abandonment auto-reap guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_patch_id,
    cleanup_proofs,
    cleanup_recheck,
    cleanup_stale_dirty,
)
from agent_ops.cleanup_patch_id import (
    is_clean_patch_landed as is_clean_patch_landed,
)
from agent_ops.cleanup_patch_id import (
    is_patch_id_landed as is_patch_id_landed,
)
from agent_ops.cleanup_recheck import pre_delete_refusal as pre_delete_refusal
from agent_ops.cleanup_stale_dirty import (
    ABANDONED_DIRTY_AGE_S as ABANDONED_DIRTY_AGE_S,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.cleanup_proofs import (
        AbandonmentProof,
        CleanupProofs,
        SupersessionProof,
    )
    from agent_ops.commands import Runner


@dataclass(frozen=True)
class WorktreeSubject:
    """Git coordinates and verified tip of one candidate worktree."""

    repo: Path
    worktree: Path
    kind: str
    ident: str
    branch: str
    base: str | None
    tip: str


@dataclass(frozen=True)
class ReapDecision:
    """Whether auto-reap is authorized and its pre-delete recheck guards."""

    allowed: bool = False
    dirty_cutoff: float | None = None
    superseded_tip: str = ""
    allowed_hold_ids: frozenset[str] = frozenset()


def _matches_scope(
    proof: SupersessionProof | AbandonmentProof, sub: WorktreeSubject
) -> bool:
    return (
        proof.repo == sub.repo.resolve()
        and proof.worktree == sub.worktree.resolve()
        and proof.branch == sub.branch
        and proof.tip == sub.tip.lower()
    )


def verify_superseded_worktree(
    git: Runner,
    proof: SupersessionProof,
    repo: Path,
    worktree: Path,
    branch: str,
) -> bool:
    """True when ``worktree`` matches ``proof``'s repo, tip, and has no newer dirty edits."""
    scope_ok = (
        proof.repo == repo.resolve()
        and proof.worktree == worktree.resolve()
        and proof.branch == branch
    )
    return (
        scope_ok
        and cleanup_recheck.worktree_tip_matches(git, repo, worktree, branch, proof.tip)
        and not cleanup_stale_dirty.has_newer_dirty_edits(
            git, worktree, proof.superseded_at
        )
    )


def can_auto_reap_clean(
    git: Runner, sub: WorktreeSubject, is_unmerged: bool, proofs: CleanupProofs
) -> ReapDecision:
    """Authorize reaping an unmerged clean dispatch worktree if superseded or patch-id landed."""
    if not (
        is_unmerged and sub.kind == "dispatch" and cleanup_proofs.norm_oid(sub.tip)
    ):
        return ReapDecision()
    proof = proofs.superseded.get(sub.ident)
    if proof is not None and (_matches_scope(proof, sub) or proof.hold_ids):
        ok = _matches_scope(
            proof, sub
        ) and not cleanup_stale_dirty.has_newer_dirty_edits(
            git, sub.worktree, proof.superseded_at
        )
        return (
            ReapDecision(True, proof.superseded_at, proof.tip, proof.hold_ids)
            if ok
            else ReapDecision()
        )
    landed = sub.base is not None and cleanup_patch_id.is_patch_id_landed(
        git, sub.repo, sub.tip, sub.base
    )
    return ReapDecision(True) if landed else ReapDecision()


def clean_reap_plan(
    git: Runner,
    sub: WorktreeSubject,
    state: tuple[str | None, bool, bool],
    proofs: CleanupProofs,
) -> tuple[str | None, bool, ReapDecision]:
    """Return ``(refusal, force_branch, decision)`` for a clean worktree."""
    refusal, is_unmerged, allow_force = state
    if refusal is None:
        proof = proofs.superseded.get(sub.ident) if sub.kind == "dispatch" else None
        if proof is None or not proof.hold_ids:
            return None, False, ReapDecision()
        if _matches_scope(proof, sub) and not cleanup_stale_dirty.has_newer_dirty_edits(
            git, sub.worktree, proof.superseded_at
        ):
            return (
                None,
                False,
                ReapDecision(True, proof.superseded_at, proof.tip, proof.hold_ids),
            )
        return f"{sub.ident}: merge hold", False, ReapDecision()
    dec = (
        can_auto_reap_clean(git, sub, is_unmerged, proofs)
        if allow_force
        else ReapDecision()
    )
    return (None, True, dec) if dec.allowed else (refusal, False, dec)


def can_auto_reap_dirty(
    git: Runner,
    sub: WorktreeSubject,
    flags: tuple[bool, bool],
    proofs: CleanupProofs,
    now: float,
) -> ReapDecision:
    """Authorize reaping a dirty dispatch worktree only with scoped supersession or abandonment."""
    is_merged, is_unmerged = flags
    if sub.kind != "dispatch" or not cleanup_proofs.norm_oid(sub.tip):
        return ReapDecision()
    sup = proofs.superseded.get(sub.ident) if (is_merged or is_unmerged) else None
    if (
        sup is not None
        and _matches_scope(sup, sub)
        and not cleanup_stale_dirty.has_newer_dirty_edits(
            git, sub.worktree, sup.superseded_at
        )
    ):
        return ReapDecision(True, sup.superseded_at, sup.tip, sup.hold_ids)
    ab = proofs.abandoned.get(sub.ident) if is_merged else None
    if (
        ab is not None
        and _matches_scope(ab, sub)
        and cleanup_stale_dirty.is_stale_dirty(
            git, sub.worktree, ab.created_at, ab.abandoned_at, now
        )
    ):
        return ReapDecision(True, ab.abandoned_at)
    return ReapDecision()
