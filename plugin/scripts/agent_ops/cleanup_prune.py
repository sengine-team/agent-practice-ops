"""Deterministic patch-id landing and dirty-worktree auto-reap guards."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_stale_dirty
from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from agent_ops import dispatch_worktree
    from agent_ops.commands import Runner

_DISPATCH_BRANCH = "dispatch/"


def _base_ref(base: str) -> str:
    return base if base.startswith("refs/remotes/") else f"refs/heads/{base}"


def is_patch_id_landed(git: Runner, repo: Path, branch: str, base: str) -> bool:
    """True when every commit ahead of base is non-merge with a matching patch-id in base."""
    bref, href = _base_ref(base), f"refs/heads/{branch}"
    rng = f"{bref}..{href}"
    revs = git(["-C", str(repo), "rev-list", rng])
    commits = [c for c in revs.stdout.splitlines() if c.strip()]
    if revs.returncode != 0 or not commits:
        return False
    merges = git(["-C", str(repo), "rev-list", "--merges", "--max-count=1", rng])
    if merges.returncode != 0 or merges.stdout.strip():
        return False
    ch = git(["-C", str(repo), "cherry", bref, href])
    lines = [ln for ln in ch.stdout.splitlines() if ln.strip()]
    return (
        ch.returncode == 0
        and len(lines) == len(commits)
        and all(ln.startswith("- ") for ln in lines)
    )


def is_clean_patch_landed(git: Runner, repo: Path, worktree: Path, branch: str) -> bool:
    """True when ``worktree`` is clean, on ``branch``, and every commit is patch-id landed."""
    if not (
        worktree.is_dir() and repo.is_dir() and branch.startswith(_DISPATCH_BRANCH)
    ):
        return False
    head = git(["-C", str(worktree), "symbolic-ref", "--quiet", "--short", "HEAD"])
    if head.returncode != 0 or head.stdout.strip() != branch:
        return False
    st = git(["--no-optional-locks", "-C", str(worktree), "status", "--porcelain"])
    if st.returncode != 0 or st.stdout.strip():
        return False
    try:
        base = integration_branch(str(repo), git)
    except ValueError:
        return False
    return branch != base and is_patch_id_landed(git, repo, branch, base)


def can_auto_reap_clean(
    git: Runner,
    repo: Path,
    branch: str,
    base: str | None,
    target: tuple[str, str, bool, frozenset[str]],
) -> bool:
    """True when an unmerged clean worktree is superseded-merged or patch-id landed."""
    kind, ident, is_unmerged, sup_merged = target
    if not is_unmerged:
        return False
    return (kind == "dispatch" and ident in sup_merged) or (
        base is not None and is_patch_id_landed(git, repo, branch, base)
    )


def can_auto_reap_dirty(
    git: Runner,
    worktree: Path,
    created_at: float | None,
    now: float,
    target: tuple[str, str, bool, bool, frozenset[str]],
) -> bool:
    """True when a dirty worktree is superseded-merged or >48h with zero commits ahead."""
    kind, ident, is_merged, is_unmerged, sup_merged = target
    if kind == "dispatch" and ident in sup_merged and (is_merged or is_unmerged):
        return True
    return is_merged and cleanup_stale_dirty.is_stale_dirty(
        git, worktree, created_at, now
    )


def filter_superseded_cwds(
    sup_merged: frozenset[str],
    rec: dispatch_worktree.DispatchWorktree | None,
    did: str,
    pane_cwds: tuple[str, ...],
) -> tuple[str, ...]:
    """Omit a superseded-merged dispatch's worktree from dirty-pane reporting."""
    eff = rec.dispatch_id if rec else did
    if not (eff and eff in sup_merged and rec and rec.worktree):
        return (*pane_cwds, rec.worktree if rec else "")
    root = Path(rec.worktree).resolve()
    return tuple(c for c in pane_cwds if not Path(c).resolve().is_relative_to(root))
