"""Unfinished work a division leader holds: it blocks sleep and rotation without a handoff note."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs
from agent_ops.division_status_collect import collect_runs

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.jsontypes import JsonObject

_FINISHED_WORKER = frozenset({"", "done", "exited", "stopped", "unknown"})


@dataclass(frozen=True)
class LeaderLoad:
    """Delivered handoffs, live dispatch workers, and active runs owned by one leader."""

    handoffs: tuple[str, ...] = ()
    dispatches: tuple[str, ...] = ()
    runs: tuple[str, ...] = ()

    @property
    def busy(self) -> bool:
        return bool(self.handoffs or self.dispatches or self.runs)

    def describe(self) -> str:
        parts = (
            (len(self.handoffs), "delivered handoff(s)"),
            (len(self.dispatches), "running dispatch(es)"),
            (len(self.runs), "active run(s)"),
        )
        return ", ".join(f"{n} {what}" for n, what in parts if n) or "no open work"


def _running_workers(
    div: divisions.Division,
    agents: Sequence[JsonObject],
    ws_ids: Mapping[str, str],
) -> tuple[str, ...]:
    workspaces = {
        ws_ids[label]
        for label in divisions.worker_workspace_labels(div)
        if label in ws_ids
    }
    return tuple(
        str(a.get("name") or a.get("pane_id") or "worker")
        for a in agents
        if str(a.get("workspace_id") or "") in workspaces
        and str(a.get("agent_status") or "").lower() not in _FINISHED_WORKER
    )


def collect_load(
    div: divisions.Division | None,
    loaded: Mapping[str, divisions.Division],
    agents: Sequence[JsonObject],
    ws_ids: Mapping[str, str],
    *,
    now: float | None = None,
) -> LeaderLoad:
    """Return the open work ``div``'s leader would drop if its session ended now."""
    if div is None:
        return LeaderLoad()
    moment = time.time() if now is None else now
    delivered = tuple(
        h.id
        for h in handoffs.list_handoffs(div.name)
        if h.delivered is not None
        and h.done is None
        and not h.id.startswith("h-message-")
    )
    active, _, _ = collect_runs(divisions.state_path(), loaded, moment)
    return LeaderLoad(
        delivered,
        _running_workers(div, agents, ws_ids),
        tuple(active.get(div.name, ())),
    )
