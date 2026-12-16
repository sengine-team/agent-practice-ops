"""Deterministic Git patch-id landing checks pinned to an immutable commit OID."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import cleanup_proofs, cleanup_recheck
from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner

_DISPATCH_BRANCH = cleanup_proofs.DISPATCH_BRANCH


def _base_ref(base: str) -> str:
    return base if base.startswith("refs/remotes/") else f"refs/heads/{base}"


def is_patch_id_landed(git: Runner, repo: Path, tip_oid: str, base: str) -> bool:
    """True when every commit ahead of base up to ``tip_oid`` has a matching patch-id in base."""
    oid = cleanup_proofs.norm_oid(tip_oid)
    bref = _base_ref(base)
    rng = f"{bref}..{oid}"
    revs = git(["-C", str(repo), "rev-list", rng]) if oid else None
    commits = [c for c in revs.stdout.splitlines() if c.strip()] if revs else []
    if revs is None or revs.returncode != 0 or not commits:
        return False
    merges = git(["-C", str(repo), "rev-list", "--merges", "--max-count=1", rng])
    if merges.returncode != 0 or merges.stdout.strip():
        return False
    ch = git(["-C", str(repo), "cherry", bref, oid])
    lines = [ln for ln in ch.stdout.splitlines() if ln.strip()]
    return (
        ch.returncode == 0
        and len(lines) == len(commits)
        and all(ln.startswith("- ") for ln in lines)
    )


def is_clean_patch_landed(git: Runner, repo: Path, worktree: Path, branch: str) -> bool:
    """True when ``worktree`` is clean, on ``branch``, and every commit is patch-id landed."""
    st = (
        git(["--no-optional-locks", "-C", str(worktree), "status", "--porcelain"])
        if worktree.is_dir() and repo.is_dir() and branch.startswith(_DISPATCH_BRANCH)
        else None
    )
    if st is None or st.returncode != 0 or st.stdout.strip():
        return False
    tip = cleanup_recheck.verified_worktree_tip(git, repo, worktree, branch)
    if not tip:
        return False
    try:
        base = integration_branch(str(repo), git)
    except ValueError:
        return False
    return branch != base and is_patch_id_landed(git, repo, tip, base)
