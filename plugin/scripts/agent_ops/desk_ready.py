from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import (
    desk_capacity,
    desk_idle,
    desk_rearm,
    desk_wake,
    division_pause,
    divisions,
    handoffs,
    leader_load,
    review_backpressure,
    wake,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.merge_hold_gate import ready_work_keys
from agent_ops.ready_work_evidence import deferrals, released_ready_work_keys

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence


from agent_ops.desk_ready_snapshot import CHECK_PREFIX as _CHECK_PREFIX
from agent_ops.desk_ready_snapshot import READY_WORK_MARK as READY_WORK_MARK
from agent_ops.desk_ready_snapshot import checked_items as checked_items
from agent_ops.desk_ready_snapshot import exact_snapshot as exact_snapshot
from agent_ops.desk_ready_snapshot import format_wake_body as _format_wake_body
from agent_ops.desk_ready_snapshot import item_id as _item_id
from agent_ops.desk_ready_snapshot import snapshot_items as snapshot_items

REANNOUNCE_COOLDOWN_S = 1800.0


def _fingerprint(items: tuple[str, ...]) -> str:
    ids = sorted({_item_id(item) for item in items})
    return hashlib.sha256("\n".join(ids).encode()).hexdigest()[:12]


def _announcements(
    division: str,
    checks: Iterable[tuple[float, str, str]],
    holds: set[str],
) -> tuple[set[str], dict[str, float], str]:
    """Parse each notice once and retain just the latest evidence for each item."""
    held: set[str] = set()
    latest: dict[str, float] = {}
    last = (0.0, "")
    for since, receipt, body in checks:
        members = checked_items(body, division)
        if not members:
            continue
        last = max(last, (since, receipt))
        fingerprint = body[len(_CHECK_PREFIX) :].partition("]")[0]
        if f"ready-work:{division}:{fingerprint}" in holds:
            held.update(members)
        for item in members:
            latest[item] = max(since, latest.get(item, 0))
    return held, latest, last[1]


def _item_ready(
    seen: float | None, rearm: float, last_busy: float, moment: float
) -> bool:
    if seen is None or rearm > seen:
        return True
    return last_busy > seen and (moment - seen) >= REANNOUNCE_COOLDOWN_S


def _cooled_busy(
    candidate_ids: Sequence[str],
    latest: Mapping[str, float],
    last_busy: float,
    moment: float,
) -> float:
    return (
        last_busy
        if any(
            n in latest and moment - latest[n] >= REANNOUNCE_COOLDOWN_S
            for n in candidate_ids
        )
        else 0.0
    )


def _with_released_holds(
    division: str,
    checks: Sequence[tuple[float, str, str]],
    released_keys: set[str],
    reconsider: Mapping[str, float],
) -> dict[str, float]:
    merged = dict(reconsider)
    for since, _, body in checks:
        check_fp = body[len(_CHECK_PREFIX) :].partition("]")[0]
        if f"ready-work:{division}:{check_fp}" not in released_keys:
            continue
        for member in checked_items(body, division):
            merged[member] = max(merged.get(member, 0.0), since + 1.0)
    return merged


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
    checks = tuple(desk_capacity.ready_checks(inbox, archive, _CHECK_PREFIX))
    held, latest, _ = _announcements(div.name, checks, holds)
    if f"ready-work:{div.name}:{_fingerprint(items)}" in holds:
        return False
    deferred = deferrals(div.name, scope.root)
    candidates = tuple(
        i
        for i in items
        if _item_id(i) not in held and _item_id(i) not in deferred.waiting
    )
    if not candidates:
        return False
    fp = _fingerprint(candidates)
    key = f"ready-work:{div.name}:{fp}"
    if key in holds:
        return False
    reconsider = _with_released_holds(
        div.name,
        checks,
        released_ready_work_keys(div.name, scope.root),
        deferred.reconsider,
    )
    candidate_ids = tuple(map(_item_id, candidates))
    if not any(
        _item_ready(latest.get(n), reconsider.get(n, 0.0), last_busy, scope.moment)
        for n in candidate_ids
    ):
        return False
    rearm_epoch = max((reconsider.get(n, 0.0) for n in candidate_ids), default=0.0)
    wake_epoch = int(
        max(rearm_epoch, _cooled_busy(candidate_ids, latest, last_busy, scope.moment))
    )
    dedupe_key = f"{key}:epoch:{wake_epoch}" if wake_epoch > 0 else key
    opts = wake.WakeOptions(key=dedupe_key, now=scope.moment, pointer=True)
    review = review_backpressure.check_backpressure(
        div.name, state_dir=scope.root, now=scope.moment
    )
    body = _format_wake_body(div.name, fp, candidates, review)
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
    desk_wake.record_activity(configured, snap, moment)
    desk_rearm.return_stale_leaders(configured, snap.agents, moment)
    targets = _targets(division, configured)
    if not targets:
        return []
    root = divisions.state_path()
    inboxes = desk_capacity.ready_inboxes(configured)
    scope = leader_load.ReadyScope(
        root,
        moment,
        grace_s=grace_s,
        obsolete=frozenset(wake.obsolete_decision_receipts(root)),
        activity=leader_load.load_activity_index(root, configured, snap.agents),
    )
    machines = (
        [snap, *desk_capacity.ready_peer_snapshots(runner)] if snap.agents else []
    )
    owed = desk_rearm.owed_divisions(configured)
    statuses = {
        str(row.get("name") or ""): str(row.get("agent_status") or "unknown").lower()
        for row in snap.agents
    }
    woken: list[str] = []
    for div in targets:
        agent, inbox = divisions.agent_name(div), inboxes.get(div.name, ())
        status = statuses.get(agent, "")
        last_busy = desk_capacity.ready_capacity_epoch(div, machines, moment)
        if status and status not in desk_idle.RESTING:
            continue
        unread = desk_rearm.rearm_unread(div.name, agent, inbox, owed=div.name in owed)
        if unread or not status:
            continue
        if _wake_ready_work(div, configured, scope, inbox, last_busy):
            woken.append(div.name)
    return woken
