"""Deterministically wake idle division desks when open ready work sits unexecuted."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from agent_ops import desk_idle, division_pause, divisions, handoffs, leader_load, wake
from agent_ops.commands import Runner, make_runner
from agent_ops.merge_hold_gate import ready_work_covered
from agent_ops.message_receipt_parse import bind_machine, offload_herdr_machines

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


READY_WORK_MARK = "Agent Ops ready-work check"
READY_WORK_COOLDOWN_S = 1800.0
_SLEEP_MARK = "Agent Ops desk sleep:"
_IDLE_DESK = frozenset({"idle", "done"})


def _peer_snapshots(herdr: Runner) -> list[desk_idle.Herdr]:
    return [
        desk_idle.Herdr.read(bind_machine(herdr, machine))
        for machine in dict.fromkeys(name for _, name in offload_herdr_machines())
    ]


def _format_wake_body(div_name: str, fp: str, gen: int, items: tuple[str, ...]) -> str:
    extra = f"; +{len(items) - 5} more" if len(items) > 5 else ""
    shown = "; ".join(items[:5]) + extra
    return (
        f"{READY_WORK_MARK} [{fp}] (check {gen}) for division `{div_name}`: {shown}. "
        "Review open handoffs, ready backlog and the division garden digest. "
        "Dispatch authorized ready work without waiting for the owner. "
        "Use a ticked run when the work calls for a time box. Respect holds, "
        "close completed handoffs and briefs, and continue until nothing is ready. "
        "If all listed work is waiting, surface the owner decision or park the plan. "
        f"To cover this check, use `ready-work:{div_name}:{fp}` as a line in the "
        "decision brief summary or as the hold key."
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
    if prior and moment - max(h.created for h in prior) < READY_WORK_COOLDOWN_S:
        return None
    return len(prior) + 1


def ready_work_wake(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    herdr_state: desk_idle.Herdr,
    scope: leader_load.ReadyScope,
    inbox: Sequence[handoffs.Handoff] = (),
) -> tuple[str, str] | None:
    """Return ``(wake_key, body)`` if ``div`` is idle with open ready work."""
    agents = herdr_state.agents
    name = divisions.agent_name(div)
    idle = any(
        a.get("name") == name and str(a.get("agent_status") or "").lower() in _IDLE_DESK
        for a in agents
    )
    if not idle or leader_load.running_workers(
        div, agents, herdr_state.workspace_ids()
    ):
        return None
    if any(
        h.delivered is None
        and scope.moment - h.created < READY_WORK_COOLDOWN_S
        and not h.message.startswith(_SLEEP_MARK)
        for h in inbox
    ):
        return None
    items = leader_load.ready_work_items(div, loaded, scope)
    if not items:
        return None
    fp = hashlib.sha256("\n".join(items).encode()).hexdigest()[:12]
    gen = _next_generation(inbox, fp, scope.moment)
    key = f"ready-work:{div.name}:{fp}"
    if gen is None or ready_work_covered(div.name, key, scope.root):
        return None
    return f"{key}:{gen}", _format_wake_body(div.name, fp, gen, items)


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
    runner = herdr or make_runner("herdr", seconds=5.0)
    snap = desk_idle.Herdr.read(runner)
    if not snap.agents:
        return []
    root = divisions.state_path()
    inboxes = _inbox_by_div(configured)
    scope = leader_load.ReadyScope(
        root,
        moment,
        grace_s=grace_s,
        obsolete=frozenset(wake.obsolete_decision_receipts(root)),
        activity=leader_load.load_activity_index(root, configured, snap.agents),
    )
    peers = _peer_snapshots(runner)
    woken: list[str] = []
    for div in targets:
        if any(
            leader_load.running_workers(div, peer.agents, peer.workspace_ids())
            for peer in peers
        ):
            continue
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
