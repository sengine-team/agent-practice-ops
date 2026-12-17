from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    desk_close,
    desk_hook,
    desk_idle,
    divisions,
    handoffs,
    leader_load,
    message_delivery,
    rotation_stop,
    wake,
)
from agent_ops.message_receipt_parse import bind_machine, offload_herdr_machines
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader


@dataclass(frozen=True)
class SleepOptions:
    idle_after_s: float
    wait_s: float = 300.0
    poll_s: float = 10.0
    dry_run: bool = False
    clock: Callable[[], float] = time.time
    pause: Callable[[float], None] = time.sleep
    proc: Path = field(default_factory=lambda: Path("/proc"))


@dataclass
class _Pass:
    configured: Mapping[str, divisions.Division]
    opts: SleepOptions
    herdr: desk_idle.Herdr
    lines: list[str] = field(default_factory=list[str])


def _check(
    div: divisions.Division, run: _Pass, idle_after_s: float
) -> tuple[Leader | None, list[str], float]:
    leader = run.herdr.leader(div, run.configured)
    if leader is None:
        return None, ["no workspace"], 0.0
    if not leader.name:
        return None, ["already asleep"], 0.0
    view = desk_idle.observe(div, leader, run.herdr, run.configured, run.opts.clock())
    return leader, desk_idle.idle_blockers(view, idle_after_s), view.idle_s


def _finish(div: divisions.Division, run: _Pass, *, requested: bool) -> str:
    label = divisions.workspace_label(div)
    with divisions.file_lock(rotation_stop.leader_lock_path(divisions.agent_name(div))):
        run.herdr = desk_idle.Herdr.read(run.herdr.runner)
        leader, blockers, idle_s = _check(
            div, run, 0.0 if requested else run.opts.idle_after_s
        )
        if leader is None or blockers:
            return f"kept {label} awake ({'; '.join(blockers)})"
        if not desk_close.handoff_ready(div, leader):
            log_event("desk-sleep-skipped", division=div.name, reason="no handoff note")
            return f"kept {label} awake (no handoff note after {int(run.opts.wait_s)}s)"
        closing = desk_close.Closing(run.opts.clock(), idle_s, run.opts.proc)
        line = desk_close.close_desk(div, leader, run.herdr.runner, closing)
    if any(desk_idle.pending_work(div, closing.now)):
        reason = "work arrived while it slept"
        woke = desk_hook.wake(div.name, reason) or "not started"
        line += f"; {woke} again: {reason}"
    return line


def _first_look(div: divisions.Division, run: _Pass) -> bool:
    label = divisions.workspace_label(div)
    leader, blockers, _ = _check(div, run, run.opts.idle_after_s)
    if leader is None or blockers:
        run.lines.append(f"kept {label} awake ({'; '.join(blockers)})")
        return False
    ready = desk_close.handoff_ready(div, leader)
    if run.opts.dry_run:
        note = "" if ready else " after a handoff note"
        run.lines.append(f"would sleep {label}{note}")
        return False
    if ready:
        run.lines.append(_finish(div, run, requested=False))
        return False
    try:
        held = desk_close.request_handoff(div, leader, run.herdr.runner)
    except (OSError, ValueError) as exc:
        held = str(exc)
    if held:
        reason = f"handoff request held: {held}"
        log_event("desk-sleep-skipped", division=div.name, reason=reason)
        run.lines.append(f"kept {label} awake ({reason})")
        return False
    run.lines.append(f"asked {label} for a handoff note")
    return True


def _wait(waiting: Sequence[divisions.Division], run: _Pass) -> None:
    deadline = run.opts.clock() + run.opts.wait_s
    while waiting and run.opts.clock() < deadline:
        run.opts.pause(run.opts.poll_s)
        run.herdr = desk_idle.Herdr.read(run.herdr.runner)
        if all(
            (lead := run.herdr.leader(d, run.configured)) is not None
            and lead.status in desk_idle.RESTING
            and desk_close.handoff_ready(d, lead)
            for d in waiting
        ):
            return


def sleep_desks(
    targets: Sequence[divisions.Division],
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    opts: SleepOptions,
) -> list[str]:
    run = _Pass(configured, opts, desk_idle.Herdr.read(runner))
    if not run.herdr.workspaces:
        return ["herdr unavailable; no desk slept"]
    waiting = [div for div in targets if _first_look(div, run)]
    if not waiting:
        return run.lines
    _wait(waiting, run)
    run.lines.extend(_finish(div, run, requested=True) for div in waiting)
    return run.lines


def start_cmd[T](
    run: Callable[[T, float, str], int], args: T, moment: float, cwd: str
) -> int:
    code = run(args, moment, cwd)
    if code == 0 and getattr(args, "spawn_route", False):
        _ = message_delivery.flush_pointers()
    return code


def ready_peer_snapshots(herdr: Runner) -> list[desk_idle.Herdr]:
    return [
        desk_idle.Herdr.read(bind_machine(herdr, machine))
        for machine in dict.fromkeys(name for _, name in offload_herdr_machines())
    ]


def ready_capacity_epoch(
    div: divisions.Division, peers: Sequence[desk_idle.Herdr], moment: float
) -> float:
    """Recheck old work after workers finish while allowing new work immediately."""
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
        return 0.0
    if previous > 0:
        divisions.atomic_write(mark, str(-previous))
    return abs(previous)


def ready_inboxes(
    configured: Mapping[str, divisions.Division],
) -> dict[str, list[handoffs.Handoff]]:
    grouped: dict[str, list[handoffs.Handoff]] = {}
    for item in handoffs.list_handoffs(include_done=True):
        if item.inbox and not desk_idle.is_sleep_request(item):
            desk = divisions.find_desk(item.division.removeprefix("agent:"), configured)
            grouped.setdefault(desk.name if desk else item.division, []).append(item)
    return grouped
