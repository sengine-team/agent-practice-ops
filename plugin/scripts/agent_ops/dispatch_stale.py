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
type Probe = tuple[Runner, dict[bool, Cache], list[str] | None]
type EntryCtx = tuple[set[str], Path, Runner, dict[str, str], Probe]


def finished(
    row: JsonObject, worktree: DispatchWorktree | None, reported: bool
) -> bool:
    # A failed launch that still names an agent left its pane open; check it is gone.
    if row.get("agent_kind") == "failed" and not row.get("agent"):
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
    prefix = ["-C", str(repo)]
    show = git([*prefix, "show-ref", "--verify", "--quiet", branch_ref])
    if not target_ref or show.returncode not in (0, 1):
        return False
    ancestor = [*prefix, "merge-base", "--is-ancestor"]
    if show.returncode == 0 and git([*ancestor, branch_ref, target_ref]).returncode:
        return False
    wt_path = Path(wt.worktree)
    if not wt_path.exists():
        return True
    head_sha = clean_head(wt_path, git)
    if not head_sha or (require_advanced and head_sha == wt.base_commit):
        return False
    return git([*ancestor, head_sha, target_ref]).returncode == 0


def clean_head(wt_path: Path, git: Runner) -> str:
    """Return the worktree HEAD when the worktree is clean, else empty."""
    dirty = git(["-C", str(wt_path), "status", "--porcelain"])
    head = git(["-C", str(wt_path), "rev-parse", "--verify", "--quiet", "HEAD"])
    if dirty.returncode != 0 or dirty.stdout.strip() or head.returncode != 0:
        return ""
    return head.stdout.strip()


# Launch records gained a "machine" field at d-20261212-2031. An older record
# not listed in the offload return statuses was launched on this machine.
_MACHINE_FIELD_SINCE = "d-20261212-2031"


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _agent_and_machine(
    ident: str, row: JsonObject, wt: DispatchWorktree | None, *, local_only: bool
) -> tuple[str, str]:
    agent = _text(row.get("agent")) or _text(getattr(wt, "agent", ""))
    pre_field = (
        "machine" not in row and "d-20000101" <= ident[:15] < _MACHINE_FIELD_SINCE
    )
    legacy = (wt is not None) if not row else pre_field
    return agent, _text(row.get("machine")) or (
        "local" if local_only and legacy else ""
    )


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
    if wt is not None and clean_head(Path(wt.worktree), git) not in untouched:
        if wt_mode == "missing" and Path(wt.worktree).exists():
            return err
        if not _branch_landed(wt, repo, git, require_advanced=wt_mode == "advanced"):
            return err
    agent, mach = _agent_and_machine(ident, row, wt, local_only=ident not in remote)
    if not agent or not mach:
        return err
    herdr, caches, notes = probe
    ignore_done = all((wt is None, remote.get(ident) == "closed", mach != "local"))
    live = dispatch_launch.live_agents(
        mach, herdr, caches[ignore_done], ignore_done=ignore_done
    )
    if live is None or agent in live:
        return err
    if notes is not None:
        notes.append(
            f"ignoring stale dispatch {ident} (agent {agent} inactive on {mach})"
        )
    return ""


def supersedes_ok(
    matches: list[str], supersedes: tuple[str, ...], known: set[str]
) -> bool:
    """Require every overlap, or preserve explicit replacement of known stale work."""
    named = set(supersedes)
    return named == set(matches) if matches else named <= known
