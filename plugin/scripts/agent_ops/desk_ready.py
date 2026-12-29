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
from agent_ops.ready_work_evidence import (
    deferrals,
    ready_work_keys,
    released_ready_work_keys,
)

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
DEFERRAL_REWAKE_COOLDOWN_S = 1800.0
IDLE_RENUDGE_COOLDOWN_S = 7200.0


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
    seen: float | None,
    rearm: float,
    cap: desk_capacity.CapacityState,
    moment: float,
    *,
    released_rearm: float = 0.0,
) -> bool:
    if seen is None or released_rearm > seen:
        return True
    elapsed = moment - seen
    return any(
        (
            all((rearm > seen, elapsed >= DEFERRAL_REWAKE_COOLDOWN_S)),
            all((cap.last_busy > seen, elapsed >= REANNOUNCE_COOLDOWN_S)),
            all((not cap.running, elapsed >= IDLE_RENUDGE_COOLDOWN_S)),
        )
    )


def _with_released_holds(
    division: str,
    checks: Sequence[tuple[float, str, str]],
    released_keys: Mapping[str, float],
    reconsider: Mapping[str, float],
) -> dict[str, float]:
    merged = dict(reconsider)
    for since, _, body in checks:
        check_fp = body[len(_CHECK_PREFIX) :].partition("]")[0]
        released_at = released_keys.get(f"ready-work:{division}:{check_fp}", 0.0)
        if released_at <= since:
            continue
        for member in checked_items(body, division):
            merged[member] = max(merged.get(member, 0.0), released_at)
    return merged


def _ready_items(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: leader_load.ReadyScope,
    holds: set[str],
) -> tuple[str, ...]:
    raw = leader_load.ready_work_items(
        div, loaded, replace(scope, held=frozenset(holds))
    )
    return tuple(
        i
        for i in raw
        if not wake.is_garden_escalation(_item_id(i).removeprefix("handoff "))
    )


def _wake_ready_work(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: leader_load.ReadyScope,
    inbox: Sequence[handoffs.Handoff],
    cap: desk_capacity.CapacityState,
) -> bool:
    holds = ready_work_keys(div.name, scope.root)
    items = _ready_items(div, loaded, scope, holds)
    stem = handoffs.division_file(div.name, inbox=True, state_dir=scope.root).stem
    archive = scope.root / "archive" / "handoffs" / f"inbox-{stem}.jsonl"
    checks = tuple(desk_capacity.ready_checks(inbox, archive, _CHECK_PREFIX))
    held, latest, _ = _announcements(div.name, checks, holds)
    if f"ready-work:{div.name}:{_fingerprint(items)}" in holds:
        return False
    deferred = deferrals(div.name, scope.root, moment=scope.moment)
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
    released = _with_released_holds(
        div.name,
        checks,
        released_ready_work_keys(div.name, scope.root),
        deferred.resolved,
    )
    reconsider = deferred.reconsider
    candidate_ids = tuple(map(_item_id, candidates))
    if not any(
        _item_ready(
            latest.get(n),
            reconsider.get(n, 0.0),
            cap,
            scope.moment,
            released_rearm=released.get(n, 0.0),
        )
        for n in candidate_ids
    ):
        return False
    rearm_epoch = max(
        (max(released.get(n, 0.0), reconsider.get(n, 0.0)) for n in candidate_ids),
        default=0.0,
    )
    max_elapsed = max(
        (scope.moment - latest.get(n, scope.moment) for n in candidate_ids), default=0.0
    )
    renudge_ready = all((not cap.running, max_elapsed >= IDLE_RENUDGE_COOLDOWN_S))
    idle_bucket = (
        int(scope.moment // IDLE_RENUDGE_COOLDOWN_S)
        * int(IDLE_RENUDGE_COOLDOWN_S)
        * int(renudge_ready)
    )
    busy_epoch = (0.0, cap.last_busy)[max_elapsed >= REANNOUNCE_COOLDOWN_S]
    wake_epoch = int(max(rearm_epoch, busy_epoch, float(idle_bucket)))
    dedupe_key = (key, f"{key}:epoch:{wake_epoch}")[wake_epoch > 0]
    opts = wake.WakeOptions(key=dedupe_key, now=scope.moment, pointer=True)
    review = review_backpressure.check_backpressure(
        div.name, state_dir=scope.root, now=scope.moment
    )
    body = _format_wake_body(div.name, fp, candidates, review)
    result = wake.wake_agent(
        divisions.agent_name(div), body, division=div.name, opts=opts
    )
    return result.outcome == "queued"


def _retire_superseded_ready_notices(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: leader_load.ReadyScope,
    inbox: Sequence[handoffs.Handoff],
) -> tuple[handoffs.Handoff, ...]:
    newest = (0.0, "")
    unread: list[handoffs.Handoff] = []
    for h in inbox:
        if READY_WORK_MARK not in h.message:
            continue
        newest = max(newest, (h.created, h.id))
        if all((h.delivered is None, h.done is None)):
            unread.append(h)
    if not unread:
        return tuple(inbox)
    ready = set(
        map(
            _item_id,
            _ready_items(div, loaded, scope, ready_work_keys(div.name, scope.root)),
        )
    )
    retired: set[str] = set()
    for notice in unread:
        members = checked_items(notice.message, div.name)
        if any(
            (
                (notice.created, notice.id) < newest,
                all((members, not (members & ready))),
            )
        ):
            _ = handoffs.mark_done(notice.id, now=scope.moment)
            retired.add(notice.id)
    return tuple((h, replace(h, done=scope.moment))[h.id in retired] for h in inbox)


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
    paused, found = division_pause.paused(), divisions.find_desk(division, configured)
    targets = [
        d
        for d in configured.values()
        if all((d.name not in paused, any((not division, d == found))))
    ]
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
        str(row.get("name") or ""): (
            "idle"
            if (
                row.get("agent_status"),
                row.get("background_working"),
                row.get("interactive_ready"),
            )
            == ("working", True, True)
            else str(row.get("agent_status") or "unknown").lower()
        )
        for row in snap.agents
    }
    woken: list[str] = []
    with divisions.deferred_unreadable() as item:
        for div in targets:
            agent, inbox = divisions.agent_name(div), inboxes.get(div.name, ())
            status = statuses.get(agent, "")
            cap = desk_capacity.ready_capacity_state(div, machines, moment)
            if all((status, status not in desk_idle.RESTING)):
                continue
            with item():
                inbox = _retire_superseded_ready_notices(div, configured, scope, inbox)
                unread = desk_rearm.rearm_unread(
                    div.name, agent, inbox, owed=div.name in owed, moment=moment
                )
                if any((unread, not status)):
                    continue
                if _wake_ready_work(div, configured, scope, inbox, cap):
                    woken.append(div.name)
    return woken
