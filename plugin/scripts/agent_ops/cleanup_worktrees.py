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
    reaped: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ReapPass:
    apply: bool
    active_ids: frozenset[str]
    git: Runner
    cwd: Path


def _branch(git: Runner, worktree: Path) -> str:
    result = git(["-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"])
    return result.stdout.strip() if result.returncode == 0 else ""


def _merged(git: Runner, repo: Path, branch: str, base: str) -> bool:
    return (
        git(["-C", str(repo), "merge-base", "--is-ancestor", branch, base]).returncode
        == 0
    )


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _cwd_busy(worktree: Path) -> bool:
    proc = Path("/proc")
    if not proc.is_dir():
        return True
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if _inside((entry / "cwd").readlink(), worktree):
                return True
        except OSError:
            continue
    return False


def _refuse(
    repo: Path, worktree: Path, active_ids: frozenset[str], git: Runner, cwd: Path
) -> str | None:
    dispatch_id = worktree.name.removeprefix(_PREFIX)
    if dispatch_id in active_ids or _inside(cwd, worktree) or _cwd_busy(worktree):
        return f"{dispatch_id}: active"
    status = git(["-C", str(worktree), "status", "--porcelain"])
    if status.returncode != 0 or status.stdout.strip():
        return f"{dispatch_id}: dirty"
    branch = _branch(git, worktree)
    if not branch.startswith(_BRANCH):
        return f"{dispatch_id}: not a dispatch branch"
    try:
        base = integration_branch(str(repo), git)
    except ValueError:
        return f"{dispatch_id}: no integration branch"
    return None if _merged(git, repo, branch, base) else f"{dispatch_id}: unmerged"


def _reap(git: Runner, repo: Path, worktree: Path, branch: str) -> bool:
    if git(["-C", str(repo), "worktree", "remove", str(worktree)]).returncode != 0:
        return False
    if git(["-C", str(repo), "branch", "-d", branch]).returncode == 0:
        return True
    try:
        base = integration_branch(str(repo), git)
    except ValueError:
        return False
    return (
        _merged(git, repo, branch, base)
        and git(["-C", str(repo), "branch", "-D", branch]).returncode == 0
    )


def _candidate(
    repo: Path, worktree: Path, ctx: _ReapPass
) -> tuple[str | None, str | None]:
    if (
        not worktree.is_dir()
        or worktree.is_symlink()
        or not worktree.name.startswith(_PREFIX)
    ):
        return None, None
    dispatch_id = worktree.name.removeprefix(_PREFIX)
    reason = _refuse(repo, worktree, ctx.active_ids, ctx.git, ctx.cwd)
    if reason is not None:
        return None, reason
    if ctx.apply and not _reap(ctx.git, repo, worktree, _branch(ctx.git, worktree)):
        return None, f"{dispatch_id}: remove failed"
    return dispatch_id, None


def reap_dispatch_worktrees(
    repos: tuple[Path, ...],
    *,
    apply: bool,
    active_ids: frozenset[str],
    git: Runner,
    cwd: Path | None = None,
) -> WorktreeCleanup:
    ctx = _ReapPass(apply, active_ids, git, Path.cwd() if cwd is None else cwd)
    reaped: list[str] = []
    refused: list[str] = []
    for repo in repos:
        folder = repo / ".worktrees"
        if not repo.is_dir() or not folder.is_dir():
            continue
        for worktree in sorted(folder.iterdir()):
            kept, reason = _candidate(repo, worktree, ctx)
            if kept is not None:
                reaped.append(kept)
            elif reason is not None:
                refused.append(reason)
    return WorktreeCleanup(tuple(reaped), tuple(refused))
