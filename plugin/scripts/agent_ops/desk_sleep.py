"""Put idle division desks to sleep: end the agent, keep the workspace and its layout.

A desk sleeps only when ``desk_idle.idle_blockers`` is empty and a handoff note
from its current session exists. Without one, the desk is asked for it through
its inbox, and it sleeps only if the note arrives within the wait.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    desk_close,
    desk_handoffs,
    desk_hook,
    desk_idle,
    divisions,
    message_delivery,
    rotation_stop,
)
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader


@dataclass(frozen=True)
class SleepOptions:
    """Thresholds, waits and the clock a sleep pass uses; tests replace the clock."""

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
    """Sleep or report ``div`` now; return True when it waits on a handoff note."""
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
    """Sleep each idle desk in ``targets``; oversee is never a target."""
    run = _Pass(configured, opts, desk_idle.Herdr.read(runner))
    if not run.herdr.workspaces:
        return ["herdr unavailable; no desk slept"]
    waiting = [div for div in targets if _first_look(div, run)]
    if not waiting:
        return run.lines
    _wait(waiting, run)
    run.herdr = desk_idle.Herdr.read(runner)
    run.lines.extend(_finish(div, run, requested=True) for div in waiting)
    return run.lines


def oversee_cmd[T, P](
    run: Callable[[T, P], int], args: T, perm: P, moment: float
) -> int:
    """Run ``agent-ops oversee`` and flush any rotation-nudge pointers."""
    code = run(args, perm)
    if (
        code == 0
        and getattr(args, "rotate", False)
        and not getattr(args, "handoff_pane", "")
    ):
        desk_handoffs.flush_oversee_wake(moment)
    return code


def start_cmd[T](
    run: Callable[[T, float, str], int], args: T, moment: float, cwd: str
) -> int:
    """Run ``agent-ops start`` and flush route-reuse pointers."""
    code = run(args, moment, cwd)
    if code == 0 and getattr(args, "spawn_route", False):
        _ = message_delivery.flush_pointers()
    return code
