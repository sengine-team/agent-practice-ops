"""Git checks and removals for ``agent-ops host-clean``, run on this host only."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_branches, cleanup_git

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_ops.commands import Runner
    from agent_ops.host_clean_config import HostCleanReport, HostCleanRunners

_BASE = "master"
_EXTRA_BASES = ("main", "refs/remotes/origin/master", "refs/remotes/origin/main")


def git_out(git: Runner, repo: Path, *args: str) -> str | None:
    """Stripped stdout of ``git -C repo args``, or None when git fails."""
    done = git(["-C", str(repo), *args])
    return done.stdout.strip() if done.returncode == 0 else None


def branch_for(workspace: Path) -> str:
    """The ``dispatch/<id>`` branch a ``dispatch-<id>`` workspace should be on."""
    return f"dispatch/{workspace.name.removeprefix('dispatch-')}"


def _repo_info(git: Runner, clone: Path) -> cleanup_git.RepoInfo | None:
    info = cleanup_git.repo_info(git, clone, include_runs=False)
    return None if info is None else replace(info, base=_BASE, extra_bases=_EXTRA_BASES)


def clone_of(git: Runner, workspace: Path, warm: Path | None) -> Path | None:
    common = git_out(
        git, workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    if not common or Path(common).name != ".git":
        return None
    clone = Path(common).parent
    return clone if warm is None or warm.resolve() in clone.resolve().parents else None


def workspace_hold(
    git: Runner, workspace: Path, clone: Path, ages: tuple[float, float]
) -> str:
    """Why ``workspace`` stays, apart from a live process; empty when removable."""
    now, hours = ages
    status = git_out(git, workspace, "status", "--porcelain")
    if status is None:
        return "git status failed"
    if status or cleanup_git.holds_nested_repo(workspace):
        return "dirty" if status else "holds a nested repository"
    head = git_out(git, workspace, "rev-parse", "--abbrev-ref", "HEAD")
    if head != branch_for(workspace):
        return f"on {head or 'an unknown HEAD'}, not {branch_for(workspace)}"
    if not cleanup_git.is_merged(
        git, clone, branch_for(workspace), _BASE, *_EXTRA_BASES
    ):
        return "unmerged"
    if (now - workspace.stat().st_mtime) / 3600.0 < hours:
        return f"younger than {hours:g}h"
    return cleanup_branches.scan_ignored(workspace, git)[0]


def remove_workspace(
    run: HostCleanRunners, clone: Path, ws: Path, rep: HostCleanReport
) -> None:
    dropped = cleanup_branches.scan_ignored(ws, run.git)[1]
    if not rep.dry_run:
        # A host's showUntrackedFiles setting must not hide a file from git.
        show = ["-c", "status.showUntrackedFiles=normal", "-C", str(clone)]
        done = run.git([*show, "worktree", "remove", str(ws)])
        if done.returncode != 0:
            rep.errors.append(
                f"{ws}: {done.stderr.strip() or 'worktree remove failed'}"
            )
            return
        info = _repo_info(run.git, clone)
        if info is None or not cleanup_git.delete_merged_branch(
            run.git, info, branch_for(ws)
        ):
            rep.errors.append(f"{clone}: could not delete {branch_for(ws)}")
    note = f"; ignored files in {dropped} go with it" if dropped else ""
    rep.removed.append(f"{ws} ({clone.name}{note})")


def prune_leftovers(
    run: HostCleanRunners,
    clone: Path,
    rep: HostCleanReport,
    scope: cleanup_branches.BranchPruneScope,
) -> None:
    info = _repo_info(run.git, clone)
    if info is None:
        rep.errors.append(f"{clone}: could not list worktrees")
        return
    prefix = f"{clone.name}:"
    rep.branches.extend(
        f"{prefix} {item.removeprefix(prefix)}"
        for item in cleanup_branches.prune_leftover_branches(
            info, run.git, scope, errors=rep.errors
        )
    )


def prune_records(run: HostCleanRunners, clone: Path, rep: HostCleanReport) -> None:
    flags = ("--dry-run", "-v") if rep.dry_run else ("-v",)
    done = run.git(["-C", str(clone), "worktree", "prune", *flags])
    said = [ln for ln in done.stderr.splitlines() if ln.startswith("Removing ")]
    if done.returncode != 0:
        rep.errors.append(f"{clone}: git worktree prune failed")
    elif said:
        rep.pruned.append(f"{clone.name}: {len(said)} stale record(s)")


def fetch_clones(
    run: HostCleanRunners, clones: Iterable[Path], rep: HostCleanReport
) -> None:
    fetch = run.fetch
    if fetch is None:
        return
    for clone in clones:
        done = fetch(
            ["-C", str(clone), "fetch", "--quiet", "--no-tags", "--prune", "origin"]
        )
        if done.returncode != 0:
            rep.notes.append(f"{clone.name}: fetch failed, merge checks use local refs")
