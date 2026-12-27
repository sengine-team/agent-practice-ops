"""Ledger and capacity readers for ready-work desk wakes."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING

from agent_ops import desk_idle, divisions, handoffs, leader_load, wake
from agent_ops.message_receipt_parse import bind_machine, offload_herdr_machines

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner


def ready_checks(
    inbox: Sequence[handoffs.Handoff], archive: Path, prefix: str
) -> Iterator[tuple[float, str, str]]:
    live = ((h.created, h.id, h.message) for h in inbox)
    archived = (
        (float(created), receipt, message)
        for row in divisions.read_json_lines(archive)
        if isinstance(created := row.get("created"), (int, float))
        and isinstance(receipt := row.get("id"), str)
        and isinstance(message := row.get("message"), str)
    )
    return (c for c in chain(live, archived) if c[2].startswith(prefix))


def ready_peer_snapshots(herdr: Runner) -> list[desk_idle.Herdr]:
    return [
        desk_idle.Herdr.read(bind_machine(herdr, machine))
        for machine in dict.fromkeys(name for _, name in offload_herdr_machines())
    ]


@dataclass(frozen=True)
class CapacityState:
    last_busy: float
    running: bool


def ready_capacity_state(
    div: divisions.Division, peers: Sequence[desk_idle.Herdr], moment: float
) -> CapacityState:
    """Return last_busy epoch and whether workers are running."""
    mark = wake.pointer_mark(div.name).with_suffix(".ready-busy")
    try:
        previous = float(mark.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = 0.0
    if any(
        leader_load.running_workers(div, p.agents, p.workspace_ids()) for p in peers
    ):
        if previous <= 0:
            divisions.atomic_write(mark, str(moment))
        return CapacityState(0.0, True)
    if previous > 0:
        divisions.atomic_write(mark, str(-previous))
    return CapacityState(abs(previous), False)


def ready_capacity_epoch(
    div: divisions.Division, peers: Sequence[desk_idle.Herdr], moment: float
) -> float:
    """Recheck old work after workers finish while allowing new work immediately."""
    return ready_capacity_state(div, peers, moment).last_busy


def ready_inboxes(
    configured: Mapping[str, divisions.Division],
) -> dict[str, list[handoffs.Handoff]]:
    grouped: dict[str, list[handoffs.Handoff]] = {}
    for item in handoffs.list_handoffs(include_done=True):
        if item.inbox and not desk_idle.is_sleep_request(item):
            desk = divisions.find_desk(item.division.removeprefix("agent:"), configured)
            grouped.setdefault(desk.name if desk else item.division, []).append(item)
    return grouped
