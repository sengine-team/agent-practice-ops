"""Deterministically wake idle division desks when open ready work sits unexecuted."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from agent_ops import division_pause, divisions, handoffs, leader_load, wake
from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

READY_WORK_MARK = "Agent Ops ready-work check"
READY_WORK_COOLDOWN_S = 1800.0
MAX_READY_NUDGES = 3
_SLEEP_MARK = "Agent Ops desk sleep:"
_IDLE_DESK = frozenset({"", "idle", "done", "exited", "stopped"})


def _herdr_snapshot(runner: Runner) -> tuple[list[JsonObject], dict[str, str]] | None:
    tables: list[list[JsonObject]] = []
    for kind in ("agent", "workspace"):
        res = runner([kind, "list"])
        if res.returncode != 0:
            return None
        data = loads_object(res.stdout) or JsonObject()
        result = data.get("result")
        rows = result.get(f"{kind}s") if isinstance(result, JsonObject) else None
        if not is_list(rows):
            return None
        tables.append([r for r in rows if isinstance(r, JsonObject)])
    ws_ids = {
        str(r["label"]): str(r["workspace_id"])
        for r in tables[1]
        if isinstance(r.get("label"), str) and isinstance(r.get("workspace_id"), str)
    }
    return tables[0], ws_ids


def _format_wake_body(div_name: str, fp: str, gen: int, items: tuple[str, ...]) -> str:
    extra = f"; +{len(items) - 5} more" if len(items) > 5 else ""
    shown = "; ".join(items[:5]) + extra
    return (
        f"{READY_WORK_MARK} [{fp}] ({gen}/{MAX_READY_NUDGES}) for division `{div_name}`: "
        f"open ready work with zero active dispatches or runs — {shown}. "
        "Start executing now without waiting for the owner: dispatch workers "
        "(`agent-ops dispatch <repo> ... --mode build`) or start a ticked run "
        "(`agent-ops start ...`), or close/resolve completed handoffs/briefs if "
        "nothing ready remains."
    )


def _inbox_by_div(
    configured: Mapping[str, divisions.Division],
) -> dict[str, list[handoffs.Handoff]]:
    grouped: dict[str, list[handoffs.Handoff]] = {}
    for item in handoffs.list_handoffs(include_done=True):
        if item.inbox:
            desk = divisions.find_desk(item.division.removeprefix("agent:"), configured)
            grouped.setdefault(desk.name if desk else item.division, []).append(item)
    return grouped


def _next_generation(
    seen: Sequence[handoffs.Handoff], fp: str, moment: float
) -> int | None:
    prior = [
        h
        for h in seen
        if h.message.startswith(READY_WORK_MARK) and f"[{fp}]" in h.message
    ]
    if len(prior) >= MAX_READY_NUDGES:
        return None
    if prior and moment - max(h.created for h in prior) < READY_WORK_COOLDOWN_S:
        return None
    return len(prior) + 1


def ready_work_wake(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    herdr_state: tuple[Sequence[JsonObject], Mapping[str, str]],
    scope: leader_load.ReadyScope,
    inbox: Sequence[handoffs.Handoff] = (),
) -> tuple[str, str] | None:
    """Return ``(wake_key, body)`` if ``div`` is idle with open ready work."""
    agents, ws_ids = herdr_state
    name = divisions.agent_name(div)
    busy = any(
        a.get("name") == name
        and str(a.get("agent_status") or "").lower() not in _IDLE_DESK
        for a in agents
    )
    if busy or leader_load.running_workers(div, agents, ws_ids):
        return None
    if any(
        h.delivered is None and not h.message.startswith(_SLEEP_MARK) for h in inbox
    ):
        return None
    items = leader_load.ready_work_items(div, loaded, scope)
    if not items:
        return None
    fp = hashlib.sha256("\n".join(items).encode()).hexdigest()[:12]
    gen = _next_generation(inbox, fp, scope.moment)
    if gen is None:
        return None
    return f"ready-work:{div.name}:{fp}:{gen}", _format_wake_body(
        div.name, fp, gen, items
    )


def wake_idle_ready(
    division: str,
    moment: float,
    *,
    herdr: Runner | None = None,
    grace_s: float = 300.0,
    skip: bool = False,
) -> list[str]:
    """Wake idle non-paused division desks that have open ready work and zero active work."""
    if skip:
        return []
    configured, paused = divisions.load_divisions(), division_pause.paused()
    found = divisions.find_desk(division, configured) if division else None
    raw = [found] if found else ([] if division else list(configured.values()))
    targets = [d for d in raw if d.name not in paused]
    if not targets:
        return []
    snap = _herdr_snapshot(herdr or make_runner("herdr", seconds=5.0))
    if snap is None:
        return []
    root = divisions.state_path()
    inboxes = _inbox_by_div(configured)
    scope = leader_load.ReadyScope(
        root,
        moment,
        grace_s=grace_s,
        obsolete=frozenset(wake.obsolete_decision_receipts(root)),
        activity=leader_load.load_activity_index(root, configured, moment),
    )
    woken: list[str] = []
    for div in targets:
        planned = ready_work_wake(
            div, configured, snap, scope, inboxes.get(div.name, ())
        )
        if planned is None:
            continue
        opts = wake.WakeOptions(key=planned[0], now=moment, pointer=True)
        res = wake.wake_agent(
            divisions.agent_name(div), planned[1], division=div.name, opts=opts
        )
        if res.outcome == "queued":
            woken.append(div.name)
    return woken
