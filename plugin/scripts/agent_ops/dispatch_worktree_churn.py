"""Lead hold when a merge touches a path that already conflicted twice."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import merge_hold_gate
from agent_ops.dispatch_worktree_store import load_worktrees

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

_CHURN = "path-churn"
_CHURN_WINDOW_S = 7 * 86400.0
_CHURN_MIN = 2


def diff_paths(
    repo: str, target: str, oid: str, git_run: Runner
) -> tuple[str, ...] | None:
    """Paths in the three-dot merge, or None when Git cannot list them."""
    args = ["-C", repo, "diff", "--name-only", "--no-renames", "-z"]
    listed = git_run([*args, f"refs/heads/{target}...{oid}"])
    if listed.returncode != 0:
        return None
    return tuple(name for name in listed.stdout.split("\0") if name)


def repeated_conflict_paths(
    records: Sequence[DispatchWorktree],
    *,
    repo: str,
    now: float,
    exclude: str,
) -> dict[str, int]:
    """Paths with at least two conflict records for ``repo`` inside seven days."""
    root = str(Path(repo).resolve())
    counts: dict[str, int] = {}
    for rec in records:
        if rec.dispatch_id == exclude or str(Path(rec.repo).resolve()) != root:
            continue
        age = now - rec.created_at
        if not 0 <= age <= _CHURN_WINDOW_S:
            continue
        for path in dict.fromkeys(p for p in rec.conflict_files if p):
            counts[path] = counts.get(path, 0) + 1
    return {path: n for path, n in counts.items() if n >= _CHURN_MIN}


def _churn_hold(
    rec: DispatchWorktree, state_dir: Path | None
) -> merge_hold_gate.Hold | None:
    found = (
        hold
        for hold in merge_hold_gate.load_holds(state_dir)
        if (hold.key, hold.reason, hold.source) == (rec.dispatch_id, _CHURN, _CHURN)
    )
    # A tier correction leaves the released original ahead of its open replacement.
    return min(found, key=lambda hold: hold.released is not None, default=None)


def _churn_detail(changed: Sequence[str], counts: Mapping[str, int]) -> str:
    hits = sorted(path for path in changed if path in counts)
    return ", ".join(f"{path} ({counts[path]} in 7d)" for path in hits)


def _open_churn(
    rec: DispatchWorktree,
    detail: str,
    existing: merge_hold_gate.Hold | None,
    state_dir: Path | None,
) -> merge_hold_gate.Hold | None:
    if existing is not None and existing.released is not None:
        return None
    if existing is None and not detail:
        return None
    if existing is None:
        return merge_hold_gate.add_hold(
            merge_hold_gate.new_hold(
                rec.dispatch_id, _CHURN, "lead", source=_CHURN, detail=detail
            ),
            state_dir=state_dir,
        )
    if existing.detail != detail:
        return merge_hold_gate.note_detail(existing, detail, state_dir=state_dir)
    return existing


def refresh_open_churn(
    rec: DispatchWorktree,
    listed: tuple[str, ...] | None,
    state_dir: Path | None,
) -> IntegrateResult | None:
    """Refresh an open path-churn hold, or leave a missing one alone.

    An unlistable diff keeps the stored detail and stays pending. A later diff
    that no longer touches a hot path clears the stored paths and stays pending.
    """
    existing = _churn_hold(rec, state_dir)
    if existing is None or existing.released is not None:
        return None
    if listed is None:
        return rec.result("pending", existing.describe(), brief_id=existing.id)
    counts = repeated_conflict_paths(
        load_worktrees(state_dir),
        repo=rec.repo,
        now=time.time(),
        exclude=rec.dispatch_id,
    )
    detail = _churn_detail(listed, counts)
    if existing.detail != detail:
        _ = merge_hold_gate.note_detail(existing, detail, state_dir=state_dir)
    return None


def churn_refusal(
    rec: DispatchWorktree,
    target: str,
    oid: str,
    git_run: Runner,
    state_dir: Path | None,
) -> IntegrateResult | None:
    """Hold a merge that touches a path with two or more conflicts in seven days.

    A released hold stays released. A diff Git cannot list leaves an open hold
    pending and writes no new hold.
    """
    try:
        existing = _churn_hold(rec, state_dir)
    except merge_hold_gate.HoldStoreError as exc:
        return rec.result("pending", str(exc), brief_id="store")
    changed = diff_paths(rec.repo, target, oid, git_run)
    if changed is None:
        if existing is not None and existing.released is None:
            return rec.result("pending", existing.describe(), brief_id=existing.id)
        return None
    counts = repeated_conflict_paths(
        load_worktrees(state_dir),
        repo=rec.repo,
        now=time.time(),
        exclude=rec.dispatch_id,
    )
    try:
        hold = _open_churn(rec, _churn_detail(changed, counts), existing, state_dir)
    except merge_hold_gate.HoldStoreError as exc:
        return rec.result("pending", str(exc), brief_id="store")
    if hold is None or hold.released is not None:
        return None
    return rec.result("pending", hold.describe(), brief_id=hold.id)
