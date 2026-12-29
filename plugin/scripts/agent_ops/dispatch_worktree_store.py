"""Persistence, worker briefs, and Herdr status parsing for build worktrees."""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, dispatch_registry, divisions

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

from agent_ops.dispatch_worktree_codec import DispatchWorktree as DispatchWorktree
from agent_ops.dispatch_worktree_codec import IntegrateOutcome as IntegrateOutcome
from agent_ops.dispatch_worktree_codec import IntegrateResult as IntegrateResult
from agent_ops.dispatch_worktree_codec import RecoveryRequest as RecoveryRequest
from agent_ops.dispatch_worktree_codec import WorktreeStatus as WorktreeStatus
from agent_ops.dispatch_worktree_codec import decode as _decode
from agent_ops.dispatch_worktree_codec import str_field as _str_field

_STORE_FILENAME = "dispatch-worktrees.json"

RECOVERY_SCOPE = "existing-module-fix"
report_unreadable = briefs.report_unreadable
require_readable = briefs.require_readable


def is_integration_blocker(brief: briefs.Brief) -> bool:
    return brief.is_integration_blocker


def worker_reports(
    state_dir: Path | None, division: str | None = None
) -> list[briefs.Brief]:
    """Return manually filed worker results, newest first."""
    rows = briefs.list_briefs(
        division, include_resolved=True, include_archived=True, state_dir=state_dir
    )
    return [b for b in rows if b.is_worker_result and not is_integration_blocker(b)]


def state_root(state_dir: Path | None = None) -> Path:
    """Resolve the effective Agent Ops state directory for worktree records."""
    if state_dir is not None:
        return state_dir
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    return Path(direct).expanduser() if direct else divisions.state_path()


def _store_path(state_dir: Path | None = None) -> Path:
    return state_root(state_dir) / _STORE_FILENAME


_registry = dispatch_registry.Registry(_decode)


def require_launch_state(division: str = "", state_dir: Path | None = None) -> None:
    """Raise before an action that could not record or report itself afterwards."""
    _ = divisions.read_json_list_strict(_store_path(state_dir))
    # The offload_return module's store, which this module may not import.
    root = divisions.state_path() if state_dir is None else state_dir
    _ = divisions.read_json_list_strict(root / "offload-returns.json")
    # Read after the pane starts.
    _ = divisions.read_json_list_strict(
        state_root(state_dir) / "interactive-sessions.json"
    )
    if division:
        briefs.require_readable(division, state_dir)


def records_problem(state_dir: Path | None = None) -> str:
    """Why the worktree records cannot be updated now, reported, or ``""``."""
    try:
        _ = divisions.read_json_list_strict(_store_path(state_dir))
    except divisions.StateReadError as exc:
        report_unreadable(exc)
        return str(exc)
    return ""


def load_worktrees(state_dir: Path | None = None) -> list[DispatchWorktree]:
    """Return an independent list of immutable records for the latest generation."""
    path = _store_path(state_dir)
    try:
        return list(_registry.snapshot(path).records)
    except (OSError, ValueError, RecursionError, OverflowError):
        if not path.is_file():
            return []
        return [
            item
            for row in divisions.read_json_list(path)
            if (item := _decode(row)) is not None
        ]


def find_worktree(
    dispatch: str, state_dir: Path | None = None
) -> DispatchWorktree | None:
    """Match the first decoded row, preserving load_worktrees ordering."""
    try:
        return _registry.snapshot(_store_path(state_dir)).by_id.get(dispatch)
    except (OSError, ValueError, RecursionError, OverflowError):
        return next(
            (r for r in load_worktrees(state_dir) if r.dispatch_id == dispatch), None
        )


def upsert_record(record: DispatchWorktree, state_dir: Path | None = None) -> None:
    """Atomically upsert ``record`` in ``dispatch-worktrees.json``."""
    from agent_ops import merge_holds

    merge_holds.require_pickup(record.dispatch_id)
    target = _store_path(state_dir)
    with divisions.file_lock(target):
        fields = asdict(record)
        kept: list[JsonObject] = []
        for row in divisions.read_json_list_strict(target):
            if row.get("dispatch_id") == record.dispatch_id:
                fields = {**row, **fields}
            else:
                kept.append(row)
        divisions.write_json_list(target, [*kept, fields])


def goal_text(task: str, limit: int = 120) -> str:
    """Return the task's first sentence, capped at ``limit`` characters."""
    text = " ".join(task.split())
    match = re.search(r"[.!?](\s|$)", text)
    first = text[: match.start() + 1] if match else text
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


def finish_records(
    ids: str | frozenset[str],
    status: WorktreeStatus,
    state_dir: Path | None,
    *,
    landed: str = "",
) -> None:
    """Set the terminal status on existing active or conflicted rows."""
    if not ids:
        return
    keys = frozenset({ids}) if isinstance(ids, str) else ids
    merged: set[str] = set()

    def matches(row: JsonObject) -> bool:
        did = _str_field(row, "dispatch_id")
        if did not in keys or row.get("status", "active") not in ("active", "conflict"):
            return False
        merged.add(did)
        return True

    divisions.patch_json_list(
        _store_path(state_dir),
        matches,
        {"status": status, "ended_at": time.time()}
        | ({"landed_commit": landed} if landed else {}),
    )
    if status == "merged" and merged:
        from agent_ops.brief_audit_store import after_merge

        after_merge(state_root(state_dir), frozenset(merged))


def live_agent_statuses(herdr_run: Runner) -> dict[str, str] | None:
    """Return ``{agent_name: status}`` from ``herdr agent list``, or None on error."""
    res = herdr_run(["agent", "list"])
    if res.returncode != 0:
        return None
    return {
        who: raw.lower() if isinstance(raw := row.get("agent_status"), str) else ""
        for row in divisions.live_agents(res)
        if isinstance(who := row.get("name"), str) and who
    }


@contextmanager
def dispatch_lock(
    repo: Path,
    state_dir: Path | None = None,
    *,
    fail_fast: bool = False,
    shared: bool = False,
    admission: bool = False,
) -> Generator[None]:
    """Serialize dispatch launch and landing decisions for one repository."""
    state = state_root(state_dir)
    key = hashlib.sha256(str(repo.resolve()).encode()).hexdigest()
    prefix = "admit" if admission else "dispatch"
    path = state / "locks" / f"{prefix}-{key}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        flags = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (
            fcntl.LOCK_NB if fail_fast else 0
        )
        fcntl.flock(handle.fileno(), flags)
        yield


def build_lifecycles(state_dir: Path | None = None) -> Callable[[str, str, float], str]:
    """Share the current generation with readers while enforcing observation limits."""
    path = _store_path(state_dir)
    return lambda dispatch, worktree, deadline: _registry.lifecycle(
        path, dispatch, worktree, deadline
    )


def build_lifecycle(dispatch: str, worktree: str, deadline: float) -> str:
    """Resolve one dispatch against the current registry generation."""
    return build_lifecycles()(dispatch, worktree, deadline)
