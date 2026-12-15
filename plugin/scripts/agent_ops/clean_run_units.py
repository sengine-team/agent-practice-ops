"""Hold live run worktree panes unless their unit is merged or completed and clean."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_idle, clean_receipt, clean_run_unit_state

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

_WORKTREES_DIR = ".worktrees"


def _live_run_target(
    raw_path: str, live_runs: frozenset[str]
) -> tuple[Path, str, str] | None:
    parts = Path(raw_path.removesuffix(" (deleted)")).parts
    try:
        idx = parts.index(_WORKTREES_DIR)
        entry = parts[idx + 1]
    except (ValueError, IndexError):
        return None
    wt = Path(*parts[: idx + 2])
    for rid in sorted(live_runs, key=len, reverse=True):
        prefix = f"run-{rid}"
        if entry == prefix:
            return wt, rid, ""
        if entry.startswith(f"{prefix}-"):
            return wt, rid, entry.removeprefix(f"{prefix}-")
    return None


def _is_ancestor(git: Runner, wt: Path, commit: str, target: str) -> bool:
    cmd = [
        "-C",
        str(wt),
        "--no-replace-objects",
        "merge-base",
        "--is-ancestor",
        commit,
        target,
    ]
    return git(cmd).returncode == 0


def _commits_landed(
    git: Runner, wt: Path, run_id: str, unit_id: str, state: tuple[str, str]
) -> bool:
    commit, target = state
    head_res = git(["-C", str(wt), "rev-parse", "--verify", "-q", "HEAD"])
    wt_head = head_res.stdout.strip() if head_res.returncode == 0 else ""
    if not wt_head or not _is_ancestor(git, wt, wt_head, target):
        return False
    if commit and not _is_ancestor(git, wt, commit, target):
        return False
    unit_ref = f"refs/heads/run/{run_id}/{unit_id}"
    show = git(["-C", str(wt), "show-ref", "--verify", "--quiet", unit_ref])
    if show.returncode == 1:
        return True
    return show.returncode == 0 and _is_ancestor(git, wt, unit_ref, target)


def _unit_hold_reason(
    ctx: clean_idle.IdleContext, git: Runner, wt: Path, run_id: str, unit_id: str
) -> str:
    if ctx.remote or not unit_id or unit_id == "integration":
        return "live run worktree"
    res = git(["-C", str(wt), "rev-parse", "--git-common-dir"])
    common_raw = res.stdout.strip() if res.returncode == 0 else ""
    if not common_raw:
        return "live run worktree"
    common = Path(common_raw)
    base = (common if common.is_absolute() else wt / common).resolve()
    state = clean_run_unit_state.unit_completion(
        ctx.state_dir, base / "agent-ops" / run_id, run_id, unit_id
    )
    if state is None or not _commits_landed(git, wt, run_id, unit_id, state):
        return "live run worktree"
    return (
        "uncommitted worktree changes"
        if clean_receipt.worktree_is_dirty(git, str(wt))
        else ""
    )


def live_run_hold_reason(
    ctx: clean_idle.IdleContext,
    git: Runner,
    pane: JsonObject,
    ag: JsonObject | None,
) -> str:
    """Return why a pane in a live run worktree stays open, or empty if safe to close."""
    for raw in clean_idle.pane_cwds(pane, ag):
        if (hit := _live_run_target(raw, ctx.live_runs)) is None:
            continue
        if not (ctx.remote or hit[0].is_dir()):
            continue
        if reason := _unit_hold_reason(ctx, git, *hit):
            return reason
    return ""
