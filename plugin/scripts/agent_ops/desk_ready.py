from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import (
    desk_idle,
    desk_rearm,
    desk_sleep,
    division_pause,
    divisions,
    handoffs,
    leader_load,
    wake,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import is_list, loads_object
from agent_ops.merge_hold_gate import ready_work_keys

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


READY_WORK_MARK = "Agent Ops ready-work check"
_CHECK_PREFIX = f"{READY_WORK_MARK} ["
_ITEM_IDS_MARK = "\nReady item IDs: "


def _fingerprint(items: tuple[str, ...]) -> str:
    return hashlib.sha256("\n".join(items).encode()).hexdigest()[:12]


def _item_id(item: str) -> str:
    if item.startswith(("handoff ", "blocker ", "brief ")):
        return item.partition(": ")[0]
    return item


def snapshot_items(message: str) -> set[str]:
    body, mark, payload = message.partition(_ITEM_IDS_MARK)
    if mark:
        data = loads_object(payload)
        ids = data.get("items") if data is not None else None
        return (
            {item for item in ids if isinstance(item, str)} if is_list(ids) else set()
        )
    # Older notices retained only the displayed items.
    _, _, shown = body.partition("`: ")
    shown, _, _ = shown.partition(". Review open handoffs,")
    return {_item_id(item) for item in shown.split("; ")} - {""}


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
        f"{_ITEM_IDS_MARK}{json.dumps({'items': [_item_id(item) for item in items]})}"
    )


def _uncovered(
    division: str,
    items: tuple[str, ...],
    checks: Sequence[tuple[float, str, str]],
    holds: set[str],
) -> tuple[str, ...]:
    prefix = f"ready-work:{division}:"
    if prefix + _fingerprint(items) in holds:
        return ()
    held = {
        item
        for _, _, message in checks
        if prefix + message[len(_CHECK_PREFIX) :].partition("]")[0] in holds
        for item in snapshot_items(message)
    }
    return tuple(item for item in items if _item_id(item) not in held)


def _already_announced(
    items: tuple[str, ...], checks: Sequence[tuple[float, str, str]], last_busy: float
) -> bool:
    seen = set[str]().union(
        *(snapshot_items(body) for since, _, body in checks if since >= last_busy)
    )
    return {_item_id(item) for item in items} <= seen


def _wake_ready_work(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: leader_load.ReadyScope,
    inbox: Sequence[handoffs.Handoff],
    last_busy: float,
) -> bool:
    holds = ready_work_keys(div.name, scope.root)
    items = tuple(
        item
        for item in leader_load.ready_work_items(
            div, loaded, replace(scope, held=frozenset(holds))
        )
        if not wake.is_garden_escalation(_item_id(item).removeprefix("handoff "))
    )
    stem = handoffs.division_file(div.name, inbox=True, state_dir=scope.root).stem
    archive = scope.root / "archive" / "handoffs" / f"inbox-{stem}.jsonl"
    checks = list(desk_idle.ready_checks(inbox, archive, _CHECK_PREFIX))
    candidates = _uncovered(div.name, items, checks, holds)
    if not candidates:
        return False
    fp = _fingerprint(candidates)
    key = f"ready-work:{div.name}:{fp}"
    created, receipt, message = max(checks, default=(0.0, "", ""))
    if key in holds or _already_announced(candidates, checks, last_busy):
        return False
    if created >= last_busy and message.startswith(f"{_CHECK_PREFIX}{fp}] "):
        return False
    receipt_key = f"{key}:after:{receipt}"
    opts = wake.WakeOptions(key=receipt_key, now=scope.moment, pointer=True)
    body = _format_wake_body(div.name, fp, candidates)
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
    inboxes = desk_sleep.ready_inboxes(configured)
    scope = leader_load.ReadyScope(
        root,
        moment,
        grace_s=grace_s,
        obsolete=frozenset(wake.obsolete_decision_receipts(root)),
        activity=leader_load.load_activity_index(root, configured, snap.agents),
    )
    machines = [snap, *desk_sleep.ready_peer_snapshots(runner)] if snap.agents else []
    owed = desk_rearm.owed_divisions(configured)
    statuses = {
        str(row.get("name") or ""): str(row.get("agent_status") or "unknown").lower()
        for row in snap.agents
    }
    woken: list[str] = []
    for div in targets:
        agent, inbox = divisions.agent_name(div), inboxes.get(div.name, ())
        status = statuses.get(agent, "")
        last_busy = desk_sleep.ready_capacity_epoch(div, machines, moment)
        if status and status not in desk_idle.RESTING:
            continue
        unread = desk_rearm.rearm_unread(div.name, agent, inbox, owed=div.name in owed)
        if unread or not status:
            continue
        if _wake_ready_work(div, configured, scope, inbox, last_busy):
            woken.append(div.name)
    return woken
