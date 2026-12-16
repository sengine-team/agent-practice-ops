"""State-file pending-review counter for ``agent_ops.review_backpressure``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Mapping

_REVIEW_SEVERITIES = frozenset({"decision", "blocker"})
_UNMERGED_STATUSES = frozenset({"active", "conflict"})


def is_dict(raw: object) -> TypeGuard[dict[str, object]]:
    return isinstance(raw, dict)


def _is_list(raw: object) -> TypeGuard[list[object]]:
    return isinstance(raw, list)


def _resolve_state_path(state_dir: Path | None) -> Path:
    if state_dir is not None:
        return state_dir
    if direct := os.environ.get("AGENT_OPS_STATE_DIR", "").strip():
        return Path(direct).expanduser()
    root = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(root).expanduser() if root else Path.home() / ".local" / "state"
    return base / "agent-ops"


def _read_rows(path: Path) -> list[dict[str, object]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    return [row for row in raw if is_dict(row)] if _is_list(raw) else []


def _is_manual_result(row: Mapping[str, object]) -> bool:
    run_id, summary = row.get("run_id"), row.get("summary")
    if not (isinstance(run_id, str) and run_id.strip() and isinstance(summary, str)):
        return False
    hb = (
        f"Worker {run_id} ended a turn without filing a manual brief. "
        "Completion is unconfirmed."
    )
    return summary != hb and not summary.startswith(
        f"Worker {run_id} stopped without filing a manual brief;"
    )


def _division_briefs(root: Path, division: str) -> list[dict[str, object]]:
    folder = root / "briefs"
    if not folder.is_dir():
        return []
    return [
        row
        for path in sorted(folder.glob("*.json"))
        for row in _read_rows(path)
        if row.get("division") == division
    ]


def _unmerged_worktrees(root: Path, division: str) -> list[tuple[str, object]]:
    return [
        (did, row.get("status", "active"))
        for row in _read_rows(root / "dispatch-worktrees.json")
        if row.get("division") == division
        and row.get("status", "active") in _UNMERGED_STATUSES
        and isinstance(did := row.get("dispatch_id"), str)
    ]


def read_pending_counts(
    division: str, state_dir: Path | None = None
) -> tuple[int, int, int]:
    """Return ``(done_unmerged, in_flight, open_review_briefs)`` for ``division``."""
    root = _resolve_state_path(state_dir)
    brief_rows = _division_briefs(root, division)
    reported = {
        run_id
        for row in brief_rows
        if _is_manual_result(row) and isinstance(run_id := row.get("run_id"), str)
    }
    unmerged = _unmerged_worktrees(root, division)
    counted_ids = {did for did, _ in unmerged}
    done = sum(1 for did, status in unmerged if status == "conflict" or did in reported)
    open_briefs = sum(
        1
        for row in brief_rows
        if row.get("resolved") is None
        and row.get("severity") in _REVIEW_SEVERITIES
        and row.get("run_id") not in counted_ids
    )
    return done, len(unmerged) - done, open_briefs
