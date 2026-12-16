"""Lead hold when a single dispatch diff touches a protected verification path."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import merge_hold_gate
from agent_ops.config_guard import config_guard_for
from agent_ops.dispatch_worktree_target import gate_readiness

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

_PROTECTED = "protected-config"


def _protected_paths(
    repo: str, target: str, oid: str, git_run: Runner
) -> tuple[str, ...] | None:
    """Protected paths in the merge, or None when Git cannot list the diff."""
    listed = git_run(
        [
            "-C",
            repo,
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
            f"refs/heads/{target}...{oid}",
        ]
    )
    if listed.returncode != 0:
        return None
    guard = config_guard_for(Path(repo), ())
    changed = [name for name in listed.stdout.split("\0") if name]
    return tuple(sorted(path for path in changed if guard.denies(path)))


def _stored(
    rec: DispatchWorktree, state_dir: Path | None
) -> merge_hold_gate.Hold | None:
    return next(
        (
            hold
            for hold in merge_hold_gate.load_holds(state_dir)
            if (hold.key, hold.reason, hold.source)
            == (rec.dispatch_id, _PROTECTED, "config-guard")
        ),
        None,
    )


def _unlisted(
    existing: merge_hold_gate.Hold | None,
) -> tuple[str, str]:
    if existing is not None and existing.released is None:
        return existing.describe(), existing.id
    return "could not list the diff", "diff"


def _ensure(
    rec: DispatchWorktree,
    detail: str,
    existing: merge_hold_gate.Hold | None,
    state_dir: Path | None,
) -> merge_hold_gate.Hold:
    if existing is None:
        return merge_hold_gate.add_hold(
            merge_hold_gate.new_hold(
                rec.dispatch_id,
                _PROTECTED,
                "lead",
                source="config-guard",
                detail=detail,
            ),
            state_dir=state_dir,
        )
    return merge_hold_gate.note_detail(existing, detail, state_dir=state_dir)


def _pending(
    rec: DispatchWorktree, paths: tuple[str, ...] | None, state_dir: Path | None
) -> tuple[str, str] | None:
    existing = _stored(rec, state_dir)
    if paths is None:
        return _unlisted(existing)
    if existing is not None and existing.released is not None:
        return None
    detail = ", ".join(paths)
    if existing is None and not detail:
        return None
    hold = _ensure(rec, detail, existing, state_dir)
    if hold.released is not None:
        return None
    return hold.describe(), hold.id


def before_other_refusals(
    rec: DispatchWorktree,
    target: str,
    oid: str,
    git_run: Runner,
    state_dir: Path | None,
) -> IntegrateResult | None:
    """Refresh an open protected hold from ``oid``, then apply the gate brief.

    A missing or released hold is left as it is. When the diff cannot be listed,
    the stored detail stays and the merge stays pending.
    """
    try:
        existing = _stored(rec, state_dir)
    except merge_hold_gate.HoldStoreError as exc:
        return rec.result("pending", str(exc), brief_id="store")
    if existing is not None and existing.released is None:
        paths = _protected_paths(rec.repo, target, oid, git_run)
        if paths is None:
            return rec.result("pending", existing.describe(), brief_id=existing.id)
        try:
            _ = merge_hold_gate.note_detail(
                existing, ", ".join(paths), state_dir=state_dir
            )
        except merge_hold_gate.HoldStoreError as exc:
            return rec.result("pending", str(exc), brief_id="store")
    return gate_readiness(rec, state_dir)


def protected_refusal(
    rec: DispatchWorktree,
    target: str,
    oid: str,
    git_run: Runner,
    state_dir: Path | None,
) -> IntegrateResult | None:
    """Open one lead hold when the diff touches a protected verification path.

    A diff Git cannot list stays pending and writes no hold. An open hold's detail
    follows the denied paths on each tick. A released hold stays released.
    """
    paths = _protected_paths(rec.repo, target, oid, git_run)
    try:
        pending = _pending(rec, paths, state_dir)
    except merge_hold_gate.HoldStoreError as exc:
        return rec.result("pending", str(exc), brief_id="store")
    if pending is None:
        return None
    detail, brief_id = pending
    return rec.result("pending", detail, brief_id=brief_id)
