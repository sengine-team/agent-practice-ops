"""Git porcelain inspection, `/proc` cwd scan, and guarded branch deletion."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from collections.abc import Mapping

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


def branch_name(git: Runner, worktree: Path) -> str:
    res = git(["-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"])
    return res.stdout.strip() if res.returncode == 0 else ""


def _head_oid(git: Runner, repo: Path, branch: str) -> str:
    res = git(["-C", str(repo), "rev-parse", "--verify", "-q", f"refs/heads/{branch}"])
    return res.stdout.strip() if res.returncode == 0 else ""


def is_merged(git: Runner, repo: Path, branch: str, base: str) -> bool:
    return (
        git(
            [
                "-C",
                str(repo),
                "merge-base",
                "--is-ancestor",
                f"refs/heads/{branch}",
                f"refs/heads/{base}",
            ]
        ).returncode
        == 0
    )


def proc_cwds() -> tuple[Path, ...] | None:
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    found: set[Path] = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            found.add((entry / "cwd").readlink().resolve())
        except OSError:
            continue
    return tuple(found)


def path_busy(worktree: Path, busy_cwds: tuple[Path, ...] | None) -> bool:
    if busy_cwds is None:
        return True
    try:
        target = worktree.resolve()
    except OSError:
        return True
    return any(candidate.is_relative_to(target) for candidate in busy_cwds)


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


def delete_merged_branch(git: Runner, info: RepoInfo, branch: str) -> bool:
    protected = {info.base, info.current_branch}
    if not info.base or branch in protected:
        return False
    oid = _head_oid(git, info.repo, branch)
    if not oid:
        return False
    merged = git(
        [
            "-C",
            str(info.repo),
            "merge-base",
            "--is-ancestor",
            oid,
            f"refs/heads/{info.base}",
        ]
    )
    if merged.returncode != 0:
        return False
    if git(["-C", str(info.repo), "branch", "-d", branch]).returncode == 0:
        return True
    return (
        git(
            ["-C", str(info.repo), "update-ref", "-d", f"refs/heads/{branch}", oid]
        ).returncode
        == 0
    )


def remove_worktree_and_branch(
    git: Runner, info: RepoInfo, worktree: Path, branch: str
) -> bool:
    removed = git(["-C", str(info.repo), "worktree", "remove", str(worktree)])
    return removed.returncode == 0 and delete_merged_branch(git, info, branch)
