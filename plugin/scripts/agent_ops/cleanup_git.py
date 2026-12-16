"""Git porcelain inspection and guarded branch deletion."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.cleanup_tmp import path_busy as path_busy
from agent_ops.cleanup_tmp import proc_cwds as proc_cwds
from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner

DISPATCH_PREFIX = "dispatch-"
RUN_PREFIX = "run-"
DISPATCH_BRANCH = "dispatch/"
RUN_BRANCH = "run/"


@dataclass(frozen=True)
class WtMeta:
    """Metadata parsed from ``git worktree list --porcelain``."""

    path: Path
    branch: str
    is_primary: bool
    detached: bool
    locked: bool
    prunable: bool


@dataclass(frozen=True)
class RepoInfo:
    """Cached per-repository integration branch, primary HEAD, and worktrees."""

    repo: Path
    base: str | None
    current_branch: str
    worktrees: Mapping[Path, WtMeta]
    checked_out: frozenset[str]
    has_prunable_managed: bool
    extra_bases: tuple[str, ...] = ()


def branch_name(git: Runner, worktree: Path) -> str:
    res = git(["-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"])
    return res.stdout.strip() if res.returncode == 0 else ""


def rev_oid(git: Runner, path: Path, rev: str) -> str:
    res = git(["-C", str(path), "rev-parse", "--verify", "-q", rev])
    return res.stdout.strip().lower() if res.returncode == 0 else ""


def is_ancestor(git: Runner, repo: Path, revision: str, bases: tuple[str, ...]) -> bool:
    return any(
        git(
            [
                "-C",
                str(repo),
                "merge-base",
                "--is-ancestor",
                revision,
                base if base.startswith("refs/remotes/") else f"refs/heads/{base}",
            ]
        ).returncode
        == 0
        for base in bases
    )


def is_merged(
    git: Runner, repo: Path, branch: str, base: str, *extra_bases: str
) -> bool:
    return is_ancestor(git, repo, f"refs/heads/{branch}", (base, *extra_bases))


def _is_managed_name(name: str, *, include_runs: bool) -> bool:
    return name.startswith(DISPATCH_PREFIX) or (
        include_runs and name.startswith(RUN_PREFIX)
    )


def _parse_block(block: str, *, is_primary: bool) -> WtMeta | None:
    raw_path, branch = "", ""
    detached, locked, prunable = False, False, False
    for line in block.splitlines():
        if line.startswith("worktree "):
            raw_path = line.removeprefix("worktree ").strip()
        elif line.startswith("branch "):
            branch = line.removeprefix("branch ").strip().removeprefix("refs/heads/")
        elif line == "detached":
            detached = True
        elif line == "locked" or line.startswith("locked "):
            locked = True
        elif line == "prunable" or line.startswith("prunable "):
            prunable = True
    return (
        WtMeta(Path(raw_path).resolve(), branch, is_primary, detached, locked, prunable)
        if raw_path
        else None
    )


def repo_info(git: Runner, repo: Path, *, include_runs: bool) -> RepoInfo | None:
    res = git(["-C", str(repo), "worktree", "list", "--porcelain"])
    if res.returncode != 0:
        return None
    try:
        base: str | None = integration_branch(str(repo), git)
    except ValueError:
        base = None
    cur = git(["-C", str(repo), "symbolic-ref", "--quiet", "--short", "HEAD"])
    current = cur.stdout.strip() if cur.returncode == 0 else ""
    blocks = [b for b in res.stdout.split("\n\n") if b.strip()]
    metas = tuple(
        m
        for idx, block in enumerate(blocks)
        if (m := _parse_block(block, is_primary=idx == 0)) is not None
    )
    by_path = {m.path: m for m in metas}
    checked_out = frozenset(m.branch for m in metas if m.branch and not m.prunable)
    has_prunable = any(
        m.prunable and _is_managed_name(m.path.name, include_runs=include_runs)
        for m in metas
    )
    return RepoInfo(repo, base, current, by_path, checked_out, has_prunable)


def _allow_branch_delete() -> bool:
    return True


@dataclass(frozen=True)
class BranchDeleteGuard:
    """Force flags, expected OID, and pre-delete hold check for branch removal."""

    force_worktree: bool = False
    force_branch: bool = False
    expected_oid: str = ""
    allow_branch_delete: Callable[[], bool] = _allow_branch_delete


_DEFAULT_GUARD = BranchDeleteGuard()


def delete_merged_branch(
    git: Runner,
    info: RepoInfo,
    branch: str,
    *,
    guard: BranchDeleteGuard = _DEFAULT_GUARD,
) -> bool:
    protected = {info.base, info.current_branch, *info.extra_bases, *info.checked_out}
    if not info.base or branch in protected:
        return False
    oid = rev_oid(git, info.repo, f"refs/heads/{branch}")
    want = guard.expected_oid.strip().lower()
    if not oid or (want and oid != want):
        return False
    if not guard.force_branch and not is_ancestor(
        git, info.repo, oid, (info.base, *info.extra_bases)
    ):
        return False
    listed = git(["-C", str(info.repo), "worktree", "list", "--porcelain"])
    if (
        listed.returncode != 0
        or f"branch refs/heads/{branch}" in listed.stdout.splitlines()
        or not guard.allow_branch_delete()
    ):
        return False
    return (
        git(
            ["-C", str(info.repo), "update-ref", "-d", f"refs/heads/{branch}", oid]
        ).returncode
        == 0
    )


def remove_worktree_and_branch(
    git: Runner,
    info: RepoInfo,
    worktree: Path,
    branch: str,
    *,
    guard: BranchDeleteGuard = _DEFAULT_GUARD,
) -> bool:
    rm_flag = ("--force",) if guard.force_worktree else ()
    removed = git(["-C", str(info.repo), "worktree", "remove", *rm_flag, str(worktree)])
    if removed.returncode != 0:
        return False
    return delete_merged_branch(
        git,
        replace(info, checked_out=info.checked_out - {branch}),
        branch,
        guard=guard,
    )
