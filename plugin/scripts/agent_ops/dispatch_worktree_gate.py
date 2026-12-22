"""Lead hold when a single dispatch diff touches a protected verification path."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, build_reports, merge_hold_gate, verification_batch
from agent_ops.config_guard import config_guard_for
from agent_ops.dispatch_worktree_churn import diff_paths as _diff_paths
from agent_ops.dispatch_worktree_churn import refresh_open_churn
from agent_ops.dispatch_worktree_store import load_worktrees, state_root
from agent_ops.dispatch_worktree_target import gate_readiness

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

_PROTECTED = "protected-config"


def _protected_paths(
    repo: str, target: str, oid: str, git_run: Runner
) -> tuple[str, ...] | None:
    """Protected paths in the merge, or None when Git cannot list the diff."""
    changed = _diff_paths(repo, target, oid, git_run)
    if changed is None:
        return None
    guard = config_guard_for(Path(repo), ())
    return tuple(sorted(path for path in changed if guard.denies(path)))


def _stored(
    rec: DispatchWorktree, state_dir: Path | None
) -> merge_hold_gate.Hold | None:
    found = (
        hold
        for hold in merge_hold_gate.load_holds(state_dir)
        if (hold.key, hold.reason, hold.source)
        == (rec.dispatch_id, _PROTECTED, "config-guard")
    )
    # A tier correction leaves the released original ahead of its open replacement.
    return min(found, key=lambda hold: hold.released is not None, default=None)


def _unlisted(existing: merge_hold_gate.Hold | None) -> tuple[str, str]:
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
    """Refresh open protected and path-churn holds from ``oid``, then the gate brief.

    A missing or released hold is left as it is. When the diff cannot be listed,
    the stored detail stays and the merge stays pending.
    """
    try:
        existing = _stored(rec, state_dir)
        listed = _diff_paths(rec.repo, target, oid, git_run)
        if listed is not None:
            build_reports.observe(rec, oid, git_run, state_dir)
        if existing is not None and existing.released is None:
            if listed is None:
                return rec.result("pending", existing.describe(), brief_id=existing.id)
            guard = config_guard_for(Path(rec.repo), ())
            denied = ", ".join(sorted(p for p in listed if guard.denies(p)))
            _ = merge_hold_gate.note_detail(existing, denied, state_dir=state_dir)
        stalled = refresh_open_churn(rec, listed, state_dir)
        if stalled is not None:
            return stalled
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
    return rec.result("pending", pending[0], brief_id=pending[1])


def _conflict_gone(rec: DispatchWorktree, git_run: Runner) -> bool:
    if Path(rec.worktree).exists() or not (Path(rec.repo) / ".git").exists():
        return False
    target = f"refs/heads/{rec.branch}"
    ref = git_run(["-C", rec.repo, "for-each-ref", "--format=%(refname)", target])
    return ref.returncode == 0 and target not in ref.stdout.splitlines()


def unresolved_conflicts(
    state_dir: Path | None, git_run: Runner
) -> list[DispatchWorktree]:
    """Return conflict records whose brief is unresolved and branch/worktree exists."""
    root = state_root(state_dir)
    raw = [r for r in load_worktrees(root) if r.status == "conflict"]
    rows: list[briefs.Brief] = []
    if any(r.brief_id for r in raw):
        rows = briefs.list_briefs(
            include_resolved=True, include_archived=True, state_dir=root
        )
    resolved = {b.id for b in rows if b.resolved is not None}
    return [
        r for r in raw if r.brief_id not in resolved and not _conflict_gone(r, git_run)
    ]


def merge_hold_refusal(
    rec: DispatchWorktree,
    target: str,
    git: Runner,
    state_dir: Path | None,
    *,
    tip: str = "",
) -> merge_hold_gate.Hold | None:
    """Return the open hold for the final merge of ``rec`` into ``target``."""
    keys = (rec.dispatch_id, rec.branch)
    diff = (f"refs/heads/{target}", tip or f"refs/heads/{rec.branch}")
    return merge_hold_gate.refusal(keys, rec.repo, diff, git, state_dir=state_dir)


def pipeline_hold_refusal(
    rec: DispatchWorktree, target: str, git: Runner, state_dir: Path | None, reason: str
) -> merge_hold_gate.Hold | None:
    batch = verification_batch.tracked_batch(Path(rec.repo), target, git)
    if batch is not None and batch.pending():
        return merge_hold_gate.Hold(
            "batch",
            rec.dispatch_id,
            "batch",
            "lead",
            0.0,
            "verification",
            "Integration target has a pending verification batch.",
        )
    keys, diff = (
        (rec.dispatch_id, rec.branch),
        (f"refs/heads/{target}", f"refs/heads/{rec.branch}"),
    )
    return merge_hold_gate.refusal_for((keys, rec.repo, diff, reason), git, state_dir)
