"""Dispatch conflicts."""

from __future__ import annotations

import time
from pathlib import Path

from agent_ops import dispatch_worktree_gate as _gate
from agent_ops.commands import Runner, make_runner

_CONFLICT_WINDOW_S = 72 * 3600


def scan_conflicts(
    state_dir: Path | None = None,
    *,
    now: float | None = None,
    git: Runner | None = None,
) -> list[str]:
    """Return garden findings for unresolved build-dispatch merge conflicts."""
    git_run = make_runner("git") if git is None else git
    conflicts = _gate.unresolved_conflicts(state_dir, git_run)
    cutoff = (time.time() if now is None else now) - _CONFLICT_WINDOW_S
    older = [r for r in conflicts if r.created_at < cutoff]
    findings = [
        f"dispatch-worktree: conflict in {Path(r.repo).name or r.repo} ({r.branch}: {', '.join(r.conflict_files) or 'unknown'})"
        for r in conflicts
        if r.created_at >= cutoff
    ]
    if older:
        oldest = min(older, key=lambda r: (r.created_at, r.dispatch_id)).dispatch_id
        repos = len({r.repo for r in older})
        findings.append(
            f"dispatch-worktree: {len(older)} conflict record(s) older than 3d in {repos} repo(s), oldest {oldest}; see agent-ops cleanup"
        )
    return findings
