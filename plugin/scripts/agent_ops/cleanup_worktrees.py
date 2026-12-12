"""Reap only merged, clean, inactive dispatch worktrees and their branches."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from agent_ops.commands import Runner

_PREFIX = "dispatch-"
_BRANCH = "dispatch/"


@dataclass(frozen=True)
class WorktreeCleanup:
    """Dispatch worktrees previewed or removed, plus refused candidates."""

    reaped: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()


def _git_ok(git: Runner, repo: Path, *args: str) -> bool:
    return git(["-C", str(repo), *args]).returncode == 0


def _porcelain_clean(git: Runner, worktree: Path) -> bool:
    result = git(["-C", str(worktree), "status", "--porcelain"])
    return result.returncode == 0 and not result.stdout.strip()


def _branch_name(git: Runner, worktree: Path) -> str:
    result = git(["-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"])
    return result.stdout.strip() if result.returncode == 0 else ""


def _merged(git: Runner, repo: Path, branch: str, base: str) -> bool:
    return _git_ok(git, repo, "merge-base", "--is-ancestor", branch, base)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _candidates(repo: Path) -> list[Path]:
    folder = repo / ".worktrees"
    if not folder.is_dir():
        return []
    return sorted(
        path
        for path in folder.iterdir()
        if path.is_dir() and not path.is_symlink() and path.name.startswith(_PREFIX)
    )


def _dispatch_id(worktree: Path) -> str:
    return worktree.name.removeprefix(_PREFIX)


def _branch_block(git: Runner, worktree: Path) -> str:
    branch = _branch_name(git, worktree)
    if branch.startswith(_BRANCH):
        return ""
    return "not a dispatch branch"


def _merge_block(git: Runner, repo: Path, worktree: Path) -> str:
    branch = _branch_name(git, worktree)
    try:
        base = integration_branch(str(repo), git)
    except ValueError:
        return "no integration branch"
    if _merged(git, repo, branch, base):
        return ""
    return "unmerged"


def _refuse_reason(
    repo: Path,
    worktree: Path,
    *,
    active_ids: frozenset[str],
    git: Runner,
    cwd: Path,
) -> str | None:
    dispatch_id = _dispatch_id(worktree)
    if dispatch_id in active_ids or _inside(cwd, worktree):
        return f"{dispatch_id}: active"
    if not _porcelain_clean(git, worktree):
        return f"{dispatch_id}: dirty"
    reason = _branch_block(git, worktree) or _merge_block(git, repo, worktree)
    return f"{dispatch_id}: {reason}" if reason else None


def _reap(git: Runner, repo: Path, worktree: Path, branch: str) -> bool:
    removed = git(["-C", str(repo), "worktree", "remove", str(worktree)])
    if removed.returncode != 0:
        return False
    _ = git(["-C", str(repo), "branch", "-d", branch])
    return True


def reap_dispatch_worktrees(
    repos: tuple[Path, ...],
    *,
    apply: bool,
    active_ids: frozenset[str],
    git: Runner,
    cwd: Path | None = None,
) -> WorktreeCleanup:
    """Preview or remove merged, clean, inactive ``dispatch/*`` worktrees."""
    here = Path.cwd() if cwd is None else cwd
    reaped: list[str] = []
    refused: list[str] = []
    for repo in repos:
        if not repo.is_dir():
            continue
        for worktree in _candidates(repo):
            reason = _refuse_reason(
                repo, worktree, active_ids=active_ids, git=git, cwd=here
            )
            dispatch_id = _dispatch_id(worktree)
            if reason is not None:
                refused.append(reason)
                continue
            if apply and not _reap(git, repo, worktree, _branch_name(git, worktree)):
                refused.append(f"{dispatch_id}: remove failed")
                continue
            reaped.append(dispatch_id)
    return WorktreeCleanup(tuple(reaped), tuple(refused))
