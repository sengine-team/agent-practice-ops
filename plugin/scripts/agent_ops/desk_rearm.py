from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from agent_ops import desk_wake, divisions, handoffs, wake

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader


SLEEP_TAB_SUFFIX = "sleeping"
REARM_COOLDOWN_S = 1800.0


def _rearm_state_path(queue: str) -> Path:
    safe = queue.replace("/", "_").replace(":", "_").strip() or "general"
    return divisions.state_path() / "pointers" / f"{safe}.rearm.json"


def _load_rearm_times(path: Path) -> dict[str, float]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in raw.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _save_rearm_times(path: Path, times: Mapping[str, float]) -> None:
    divisions.atomic_write(path, json.dumps(dict(times), sort_keys=True))


def owed_divisions(configured: Mapping[str, divisions.Division]) -> set[str]:
    return {
        div.name
        for queue, target in wake.pointer_queues().items()
        if (
            div := divisions.find_desk(target, configured)
            or divisions.find_desk(queue.removeprefix("agent:"), configured)
        )
        is not None
    }


def rearm_unread(
    queue: str,
    agent: str,
    inbox: Sequence[handoffs.Handoff],
    *,
    owed: bool,
    moment: float | None = None,
) -> bool:
    unread = [
        item for item in inbox if all((item.delivered is None, item.done is None))
    ]
    if not unread:
        return False
    if owed:
        return True
    now = time.time() if moment is None else moment
    path = _rearm_state_path(queue)
    prior = _load_rearm_times(path)
    eligible = [
        item
        for item in unread
        if (now - prior.get(item.id, float("-inf"))) >= REARM_COOLDOWN_S
    ]
    if not eligible:
        return True
    armed = wake.arm_pointer(queue, agent, eligible)
    if armed:
        unread_ids = {item.id for item in unread}
        updated = {k: v for k, v in prior.items() if k in unread_ids}
        updated.update(dict.fromkeys((item.id for item in eligible), now))
        _save_rearm_times(path, updated)
    return armed


def _stale_leader_agent(
    queue: str, configured: Mapping[str, divisions.Division]
) -> str:
    if queue.startswith("agent:ovr-"):
        agent = queue.removeprefix("agent:")
        return "" if ":" in agent else agent
    if configured and ":" not in queue and queue != divisions.OVERSEE_DIVISION:
        return divisions.agent_name(queue)
    return ""


def return_stale_leaders(
    configured: Mapping[str, divisions.Division],
    agents: Sequence[Mapping[str, object]],
    moment: float,
) -> None:
    live = {n for row in agents if isinstance(n := row.get("name"), str) and n}
    oversee, gate = divisions.OVERSEE_DIVISION, handoffs.inbox_cutover
    if not live or gate.migration_pending() or gate.mode() not in ("legacy", "inbox"):
        return
    cleared: set[str] = set()
    for item in handoffs.list_handoffs(inbox=True):
        queue, agent = item.division, _stale_leader_agent(item.division, configured)
        if item.delivered is not None or not agent or {agent, queue} & live:
            continue
        if divisions.find_desk(queue.removeprefix("agent:"), configured) is not None:
            continue
        note = f"Unreceivable {queue} {item.id}. {item.message}"
        inp = handoffs.HandoffInput(
            oversee, item.title, note, inbox=True, priority=item.priority
        )
        _ = handoffs.add_handoff(
            inp,
            now=moment,
            receipt=wake.receipt_id(oversee, "", f"stale-leader:{item.id}"),
        )
        _ = handoffs.mark_done(item.id, now=moment)
        _ = wake.mark_oversee_owed()
        cleared.add(queue)
    for queue in sorted(cleared):
        with wake.pointer_lock(queue):
            if not wake.unread_batch(queue)[0]:
                mark = wake.pointer_mark(queue)
                for path in (mark, mark.with_suffix(".focus-idle")):
                    path.unlink(missing_ok=True)


def leaderless_status(runner: Runner, leader: Leader) -> str:
    if leader.div is None:
        return "reconcile"
    return desk_wake.marker_state(leader.div, leader, runner)
