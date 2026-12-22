"""Unfinished work a division leader holds: it blocks sleep and rotation without a handoff note."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_ops import division_status_collect, divisions, handoffs, rotate_policy
from agent_ops.division_status_collect import division_runs

ReadyScope = division_status_collect.ReadyScope
load_activity_index = division_status_collect.load_activity_index
ready_work_items = division_status_collect.ready_work_items

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.jsontypes import JsonObject

_FINISHED_WORKER = frozenset({"", "idle", "done", "exited", "stopped", "unknown"})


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


def running_workers(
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


_running_workers = running_workers


def collect_load(
    div: divisions.Division | None,
    loaded: Mapping[str, divisions.Division],
    agents: Sequence[JsonObject],
    ws_ids: Mapping[str, str],
) -> LeaderLoad:
    """Return the open work ``div``'s leader would drop if its session ended now."""
    if div is None:
        return LeaderLoad()
    delivered = tuple(
        h.id
        for h in handoffs.list_handoffs(div.name)
        if h.delivered is not None
        and h.done is None
        and not h.id.startswith("h-message-")
    )
    return LeaderLoad(
        delivered,
        _running_workers(div, agents, ws_ids),
        tuple(division_runs(loaded, agents).get(div.name, ())),
    )


def division_paused(name: str) -> bool:
    """Whether ``name`` is currently listed in ``paused-divisions.json``."""
    if not name:
        return False
    rows = divisions.read_json_list(divisions.state_path() / "paused-divisions.json")
    return any(row.get("division") == name for row in rows)


def paused_skip(div: divisions.Division | None, label: str = "") -> str:
    """Return a skip line when ``div`` is paused, else ``""``."""
    if div is None or not division_paused(div.name):
        return ""
    return f"skipped {label or divisions.workspace_label(div.tag)} (paused)"


def rotate_labels(
    configured: Mapping[str, divisions.Division], division: str | None = None
) -> list[tuple[str | None, str]]:
    if division:
        m = divisions.find_division(division, configured)
        tag = division if m is None else m.tag
        return [(tag, divisions.workspace_label(tag))]
    rest = ((d.tag, divisions.workspace_label(d.tag)) for d in configured.values())
    return [(None, "oversee"), *rest]


class _Lead(Protocol):
    @property
    def status(self) -> str: ...


class HerdrView(Protocol):
    """The Herdr snapshot parts a pause notice reads."""

    @property
    def agents(self) -> list[JsonObject]: ...
    def workspace_ids(self) -> dict[str, str]: ...
    def leader(
        self, div: divisions.Division, configured: Mapping[str, divisions.Division]
    ) -> _Lead | None: ...


def pause_notice(
    target: str,
    body: str,
    herdr: HerdrView,
    send: Callable[[str, str, str], bool],
) -> str:
    """Tell a paused division's lead to settle, unless the lead is idle and has no work."""
    loaded = divisions.load_divisions()
    div = divisions.find_desk(target, loaded)
    if div is None:
        return ""
    leader = herdr.leader(div, loaded)
    load = collect_load(div, loaded, herdr.agents, herdr.workspace_ids())
    lead_busy = leader is not None and leader.status not in rotate_policy.ROTATABLE
    if not (lead_busy or load.dispatches or load.runs):
        return ""
    key = f"division-paused:{time.time_ns()}"
    return "sent" if send(div.name, key, body) else "failed: not queued"
