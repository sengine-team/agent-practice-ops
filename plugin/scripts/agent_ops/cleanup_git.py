"""Git porcelain inspection and guarded branch deletion."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops.cleanup_tmp import path_busy as path_busy
from agent_ops.cleanup_tmp import proc_cwds as proc_cwds
from agent_ops.dispatch_worktree_finish import holds_nested_repo as holds_nested_repo
from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner

from agent_ops.cleanup_worktree_parse import WtMeta as WtMeta
from agent_ops.cleanup_worktree_parse import parse_worktrees as _parse_worktrees

DISPATCH_PREFIX = "dispatch-"
RUN_PREFIX = "run-"
DISPATCH_BRANCH = "dispatch/"
RUN_BRANCH = "run/"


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


def _no_managed_branches(git: Runner, repo: Path, include_runs: bool) -> bool:
    refs = ["refs/heads/dispatch", *(["refs/heads/run"] if include_runs else [])]
    probe = git(["-C", str(repo), "for-each-ref", "--count=1", *refs])
    return probe.returncode == 0 and not probe.stdout.strip()


def repo_info(
    git: Runner, repo: Path, *, include_runs: bool, idle_scan: bool = False
) -> RepoInfo | None:
    res = git(["-C", str(repo), "worktree", "list", "--porcelain"])
    if res.returncode != 0:
        return None
    metas = _parse_worktrees(res.stdout)
    by_path = {m.path: m for m in metas}
    checked_out = frozenset(m.branch for m in metas if m.branch and not m.prunable)
    prefixes = (DISPATCH_PREFIX, RUN_PREFIX) if include_runs else (DISPATCH_PREFIX,)
    has_prunable = any(m.prunable and m.path.name.startswith(prefixes) for m in metas)
    if idle_scan and _no_managed_branches(git, repo, include_runs):
        # Keep prunable worktree metadata, even if no managed branch remains.
        return RepoInfo(repo, None, "", by_path, checked_out, has_prunable)
    try:
        base: str | None = integration_branch(str(repo), git)
    except ValueError:
        base = None
    cur = git(["-C", str(repo), "symbolic-ref", "--quiet", "--short", "HEAD"])
    current = cur.stdout.strip() if cur.returncode == 0 else ""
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


def _archive_branch(git: Runner, repo: Path, branch: str, oid: str) -> bool:
    ref = f"refs/archive/cleanup/{branch}/{oid}"
    existing = rev_oid(git, repo, ref)
    if existing:
        return existing == oid
    new = git(["-C", str(repo), "update-ref", ref, oid, "0" * len(oid)])
    return new.returncode == 0 and rev_oid(git, repo, ref) == oid


def delete_merged_branch(
    git: Runner,
    info: RepoInfo,
    branch: str,
    *,
    guard: BranchDeleteGuard = _DEFAULT_GUARD,
) -> bool:
    from agent_ops import merge_holds

    if merge_holds.fenced(branch):
        return False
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
        not guard.force_branch or _archive_branch(git, info.repo, branch, oid)
    ) and (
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
    from agent_ops import dispatch_worktree_finish, merge_holds

    if merge_holds.fenced(branch):
        return False
    # Forced or not, no removal may destroy an ignored file nobody has saved.
    if dispatch_worktree_finish.scan_ignored(worktree, git)[0]:
        return False
    if guard.force_branch:
        oid = guard.expected_oid
        if (
            not guard.allow_branch_delete()
            or rev_oid(git, info.repo, f"refs/heads/{branch}") != oid
            or not _archive_branch(git, info.repo, branch, oid)
        ):
            return False
    rm_flag = ("--force",) * guard.force_worktree
    show = ["-c", "status.showUntrackedFiles=normal", "-C", str(info.repo)]
    removed = git([*show, "worktree", "remove", *rm_flag, str(worktree)])
    if removed.returncode != 0:
        return False
    return delete_merged_branch(
        git,
        replace(info, checked_out=info.checked_out - {branch}),
        branch,
        guard=guard,
    )
