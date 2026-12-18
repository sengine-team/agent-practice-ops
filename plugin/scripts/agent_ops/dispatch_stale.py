"""Verify whether an incomplete or leftover dispatch record is provably stale."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops import dispatch_worktree

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

type Cache = dict[str, set[str] | None]
type Probe = tuple[Runner, Cache, list[str] | None]
type EntryCtx = tuple[set[str], Path, Runner, dict[str, str], Probe]


def finished(
    row: JsonObject, worktree: DispatchWorktree | None, reported: bool
) -> bool:
    if row.get("agent_kind") == "failed":
        return True
    if worktree is not None:
        return worktree.status in {"merged", "reaped"}
    mode = row.get("mode")
    return mode in ("review", "investigate") or (
        reported
        and (mode == "garden" or (mode == "release" and row.get("machine") == "local"))
    )


def _target_ref(repo: Path, git: Runner) -> str:
    try:
        return f"refs/heads/{dispatch_worktree.integration_branch(str(repo), git)}"
    except ValueError:
        head = git(["-C", str(repo), "symbolic-ref", "--quiet", "HEAD"])
        ref = head.stdout.strip() if head.returncode == 0 else ""
        if ref.startswith("refs/heads/") and not ref.startswith("refs/heads/dispatch/"):
            return ref
        return ""


def _branch_landed(
    wt: DispatchWorktree, repo: Path, git: Runner, *, require_advanced: bool = False
) -> bool:
    target_ref = _target_ref(repo, git)
    branch_ref = f"refs/heads/{wt.branch}"
    show = git(["-C", str(repo), "show-ref", "--verify", "--quiet", branch_ref])
    if (
        not target_ref
        or show.returncode not in (0, 1)
        or (
            show.returncode == 0
            and git(
                ["-C", str(repo), "merge-base", "--is-ancestor", branch_ref, target_ref]
            ).returncode
            != 0
        )
    ):
        return False
    wt_path = Path(wt.worktree)
    if not wt_path.exists():
        return True
    head_sha = _clean_head(wt_path, git)
    if not head_sha or (require_advanced and head_sha == wt.base_commit):
        return False
    return (
        git(
            ["-C", str(repo), "merge-base", "--is-ancestor", head_sha, target_ref]
        ).returncode
        == 0
    )


def _clean_head(wt_path: Path, git: Runner) -> str:
    """Return the worktree HEAD when the worktree is clean, else empty."""
    dirty = git(["-C", str(wt_path), "status", "--porcelain"])
    head = git(["-C", str(wt_path), "rev-parse", "--verify", "--quiet", "HEAD"])
    if dirty.returncode != 0 or dirty.stdout.strip() or head.returncode != 0:
        return ""
    return head.stdout.strip()


def _agent_and_machine(
    row: JsonObject, wt: DispatchWorktree | None, *, local_only: bool
) -> tuple[str, str]:
    raw_agent = row.get("agent")
    agent = (
        raw_agent
        if isinstance(raw_agent, str) and raw_agent.strip()
        else (wt.agent.strip() if wt else "")
    )
    raw_mach = row.get("machine")
    if isinstance(raw_mach, str) and raw_mach.strip():
        return agent, raw_mach.strip()
    if wt is not None and not row and local_only:
        return agent, "local"
    return agent, ""


def stale_or_error(
    ident: str,
    row: JsonObject,
    wt: DispatchWorktree | None,
    ctx: EntryCtx,
    *,
    wt_mode: Literal["missing", "landed", "advanced"] = "missing",
) -> str:
    """Return empty string when record is provably stale, else fail-closed error."""
    from agent_ops import dispatch_launch

    _wanted, repo, git, remote, probe = ctx
    err = f"Cannot verify dispatch {ident}; task or launch evidence is incomplete"
    if remote.get(ident) == "active":
        return err
    # A clean worktree still at its base commit holds no work; only the agent matters.
    untouched = {wt.base_commit} - {""} if wt is not None else set[str]()
    if wt is not None and _clean_head(Path(wt.worktree), git) not in untouched:
        if wt_mode == "missing" and Path(wt.worktree).exists():
            return err
        if not _branch_landed(wt, repo, git, require_advanced=wt_mode == "advanced"):
            return err
    agent, mach = _agent_and_machine(row, wt, local_only=ident not in remote)
    if not agent or not mach:
        return err
    herdr, cache, notes = probe
    live = dispatch_launch.live_agents(mach, herdr, cache)
    if live is None or agent in live:
        return err
    if notes is not None:
        notes.append(
            f"ignoring stale dispatch {ident} (agent {agent} absent on {mach})"
        )
    return ""


def supersedes_ok(matches: list[str], supersedes: str, known: set[str]) -> bool:
    """Accept the sole named overlap, or a named dispatch that proved stale."""
    sole = [supersedes][: bool(supersedes)]
    return matches == sole or (not matches and supersedes in known)
