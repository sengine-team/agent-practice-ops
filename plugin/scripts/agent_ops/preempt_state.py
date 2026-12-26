"""Completion detection and live Herdr agent lookup for preemption triggers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import dispatch_launch, dispatch_worktree_store, divisions, runs
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.preempt_store import PreemptionRecord


def text_field(row: JsonObject, key: str) -> str:
    """Return a string field from ``row``, or empty when absent or non-string."""
    val = row.get(key)
    return val if isinstance(val, str) else ""


def read_launch(path: Path) -> JsonObject | None:
    """Read one ``dispatches/d-*.json`` object, or None when unreadable."""
    try:
        return loads_object(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None


def live_agent_names(
    herdr: Runner | None = None, *, machine: str = "local"
) -> set[str] | None:
    """Return live Herdr agent names, or None when Herdr is unavailable."""
    runner = make_runner("herdr", seconds=3.0) if herdr is None else herdr
    return dispatch_launch.live_agents(machine or "local", runner, {}, ignore_done=True)


def finished_dispatch_ids() -> frozenset[str]:
    """Return dispatch IDs that already have a terminal worktree status or worker brief."""
    state_dir = divisions.state_path()
    done = {
        rec.dispatch_id
        for rec in dispatch_worktree_store.load_worktrees(state_dir)
        if rec.status != "active"
    }
    done.update(
        brief.run_id
        for brief in dispatch_worktree_store.worker_reports(state_dir)
        if brief.run_id
    )
    return frozenset(done)


def is_dispatch_finished(dispatch_id: str, *, herdr: Runner | None = None) -> bool:
    """Whether ``dispatch_id`` has completed, failed, or disappeared."""
    if not dispatch_id:
        return False
    if dispatch_id in finished_dispatch_ids():
        return True
    launch_path = divisions.state_path() / "dispatches" / f"{dispatch_id}.json"
    row = read_launch(launch_path)
    if row is None or text_field(row, "agent_kind") == "failed":
        return True
    live = live_agent_names(herdr, machine=text_field(row, "machine"))
    agent = text_field(row, "agent")
    return live is not None and bool(agent) and agent not in live


def is_trigger_finished(
    record: PreemptionRecord,
    *,
    queued_ids: Collection[str] | None,
    herdr: Runner | None = None,
) -> bool:
    """Whether an automatic preemption's triggering work has completed or vanished."""
    if not record.trigger_id:
        return False
    if record.dispatch_id:
        return is_dispatch_finished(record.dispatch_id, herdr=herdr)
    if record.trigger_id.startswith("d-"):
        return is_dispatch_finished(record.trigger_id, herdr=herdr)
    if record.trigger_id.startswith("q-"):
        return queued_ids is not None and record.trigger_id not in queued_ids
    if record.trigger_id.startswith("r-"):
        run = runs.load_run(record.trigger_id)
        return run is None or run.status == "ended"
    return False
