from __future__ import annotations

import hashlib
from itertools import chain
from typing import TYPE_CHECKING

from agent_ops import (
    desk_idle,
    desk_rearm,
    division_pause,
    divisions,
    handoffs,
    leader_load,
    wake,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.merge_hold_gate import ready_work_covered
from agent_ops.message_receipt_parse import bind_machine, offload_herdr_machines

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


READY_WORK_MARK = "Agent Ops ready-work check"
_CHECK_PREFIX = f"{READY_WORK_MARK} ["


def _peer_snapshots(herdr: Runner) -> list[desk_idle.Herdr]:
    return [
        desk_idle.Herdr.read(bind_machine(herdr, machine))
        for machine in dict.fromkeys(name for _, name in offload_herdr_machines())
    ]


def _format_wake_body(div_name: str, fp: str, items: tuple[str, ...]) -> str:
    extra = f"; +{len(items) - 5} more" if len(items) > 5 else ""
    shown = "; ".join(items[:5]) + extra
    return (
        f"{_CHECK_PREFIX}{fp}] for division `{div_name}`: {shown}. "
        "Review open handoffs, ready backlog and the division garden digest. "
        "Dispatch authorized ready work without waiting for the owner. Dispatch independent work in parallel "
        "this turn as RAM and quota allow. Serialize only tasks that edit the same files "
        "or depend on an unmerged prerequisite. "
        "Use a time-boxed batch only if the owner requests one. Respect holds, "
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
        if item.inbox and not desk_idle.is_sleep_request(item):
            desk = divisions.find_desk(item.division.removeprefix("agent:"), configured)
            grouped.setdefault(desk.name if desk else item.division, []).append(item)
    return grouped


def _capacity_epoch(
    div: divisions.Division, peers: Sequence[desk_idle.Herdr], moment: float
) -> float | None:
    """Record occupied capacity and return the last busy observation once free."""
    mark = wake.pointer_mark(div.name).with_suffix(".ready-busy")
    if any(
        leader_load.running_workers(div, p.agents, p.workspace_ids()) for p in peers
    ):
        divisions.atomic_write(mark, str(moment))
        return None
    try:
        return float(mark.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0.0


def _latest_check(
    inbox: Sequence[handoffs.Handoff], archive: Path
) -> tuple[float, str, str]:
    live = ((h.created, h.id, h.message) for h in inbox)
    archived = (
        (float(created), receipt, message)
        for row in divisions.read_json_lines(archive)
        if isinstance(created := row.get("created"), (int, float))
        and isinstance(receipt := row.get("id"), str)
        and isinstance(message := row.get("message"), str)
    )
    return max(
        (c for c in chain(live, archived) if c[2].startswith(_CHECK_PREFIX)),
        default=(0.0, "", ""),
    )


def _wake_ready_work(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: leader_load.ReadyScope,
    inbox: Sequence[handoffs.Handoff],
    last_busy: float,
) -> bool:
    items = leader_load.ready_work_items(div, loaded, scope)
    if not items:
        return False
    fp = hashlib.sha256("\n".join(items).encode()).hexdigest()[:12]
    key = f"ready-work:{div.name}:{fp}"
    if ready_work_covered(div.name, key, scope.root):
        return False
    stem = handoffs.division_file(div.name, inbox=True, state_dir=scope.root).stem
    archive = scope.root / "archive" / "handoffs" / f"inbox-{stem}.jsonl"
    created, receipt, message = _latest_check(inbox, archive)
    if message.startswith(f"{_CHECK_PREFIX}{fp}] ") and created >= last_busy:
        return False
    opts = wake.WakeOptions(
        key=f"{key}:after:{receipt}", now=scope.moment, pointer=True
    )
    body = _format_wake_body(div.name, fp, items)
    result = wake.wake_agent(
        divisions.agent_name(div), body, division=div.name, opts=opts
    )
    return result.outcome == "queued"


def _targets(
    division: str, configured: Mapping[str, divisions.Division]
) -> list[divisions.Division]:
    paused = division_pause.paused()
    found = divisions.find_desk(division, configured)
    return [
        d
        for d in configured.values()
        if d.name not in paused and (not division or d == found)
    ]


def wake_idle_ready(
    division: str,
    moment: float,
    *,
    herdr: Runner | None = None,
    grace_s: float = 300.0,
) -> list[str]:
    configured = divisions.load_divisions()
    runner = herdr or make_runner("herdr", seconds=5.0)
    snap = desk_idle.Herdr.read(runner)
    desk_rearm.return_stale_leaders(configured, snap.agents, moment)
    targets = _targets(division, configured)
    if not targets:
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
    machines = [snap, *_peer_snapshots(runner)] if snap.agents else []
    owed = desk_rearm.owed_divisions(configured)
    statuses = {
        str(row.get("name") or ""): str(row.get("agent_status") or "unknown").lower()
        for row in snap.agents
    }
    woken: list[str] = []
    for div in targets:
        agent, inbox = divisions.agent_name(div), inboxes.get(div.name, ())
        status = statuses.get(agent, "")
        last_busy = _capacity_epoch(div, machines, moment)
        if status and status not in desk_idle.RESTING:
            continue
        unread = desk_rearm.rearm_unread(div.name, agent, inbox, owed=div.name in owed)
        if unread or not status or last_busy is None:
            continue
        if _wake_ready_work(div, configured, scope, inbox, last_busy):
            woken.append(div.name)
    return woken
