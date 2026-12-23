from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    desk_close,
    desk_idle,
    desk_screen,
    divisions,
    message_delivery,
    wake,
)
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader


from agent_ops.desk_sleep_checks import Pass as _Pass
from agent_ops.desk_sleep_checks import SleepOptions as SleepOptions
from agent_ops.desk_sleep_checks import check as _check
from agent_ops.desk_sleep_checks import finish as _finish


def _first_look(div: divisions.Division, run: _Pass) -> bool:
    label = divisions.workspace_label(div)
    leader, blockers, view = _check(div, run, run.opts.idle_after_s)
    if leader is None or view is None or blockers:
        run.add(f"kept {label} awake ({'; '.join(blockers)})")
        return False
    ready = bool(view.quota) or desk_close.handoff_ready(div, leader)
    if run.opts.dry_run:
        note = "" if ready else " after a handoff note"
        run.add(f"would sleep {label}{note}")
        return False
    if ready:
        run.add(_finish(div, run, requested=False))
        return False
    try:
        held = desk_close.request_handoff(div, leader, run.herdr.runner)
    except (OSError, ValueError) as exc:
        held = str(exc)
    if held:
        reason = f"handoff request held: {held}"
        log_event("desk-sleep-skipped", division=div.name, reason=reason)
        run.add(f"kept {label} awake ({reason})")
        return False
    run.add(f"asked {label} for a handoff note")
    return True


def _wait(waiting: Sequence[divisions.Division], run: _Pass) -> None:
    deadline = run.opts.clock() + run.opts.wait_s
    while waiting and run.opts.clock() < deadline:
        run.opts.pause(run.opts.poll_s)
        run.herdr = desk_idle.Herdr.read(run.herdr.runner)
        if all(
            (lead := run.herdr.leader(d, run.configured)) is not None
            and lead.status in desk_idle.RESTING
            and (desk_close.handoff_ready(d, lead) or _quota_seen(run.herdr, lead))
            for d in waiting
        ):
            return


def _quota_seen(herdr: desk_idle.Herdr, lead: Leader) -> bool:
    return bool(desk_screen.read_screen(herdr.runner, lead.pane_id, lead.kind)[2])


def sleep_desks(
    targets: Sequence[divisions.Division],
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    opts: SleepOptions,
) -> list[str]:
    run = _Pass(configured, opts, desk_idle.Herdr.read(runner))
    if not run.herdr.workspaces:
        run.add("herdr unavailable; no desk slept")
        return run.lines
    waiting = [div for div in targets if _first_look(div, run)]
    if not waiting:
        return run.lines
    labels = ", ".join(divisions.workspace_label(d) for d in waiting)
    run.add(f"waiting up to {int(opts.wait_s)}s for handoff notes from {labels}")
    _wait(waiting, run)
    for div in waiting:
        run.add(_finish(div, run, requested=True))
    return run.lines


def start_cmd[T](
    run: Callable[[T, float, str], int], args: T, moment: float, cwd: str
) -> int:
    code = run(args, moment, cwd)
    if code == 0 and getattr(args, "spawn_route", False):
        texts = wake.TIMED_NOTICES
        _ = message_delivery.flush_pointers(hold_paused=texts)
    return code
