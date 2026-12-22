"""Desk sleep checks."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    desk_close,
    desk_hook,
    desk_idle,
    desk_quota,
    desk_rearm,
    desk_screen,
    divisions,
    rotation_stop,
)
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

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
    say: Callable[[str], object] = str


@dataclass
class Pass:
    configured: Mapping[str, divisions.Division]
    opts: SleepOptions
    herdr: desk_idle.Herdr
    lines: list[str] = field(default_factory=list[str])

    def add(self, line: str) -> None:
        self.lines.append(line)
        _ = self.opts.say(line)


def check(
    div: divisions.Division, run: Pass, idle_after_s: float
) -> tuple[Leader | None, list[str], desk_idle.DeskView | None]:
    leader = run.herdr.leader(div, run.configured)
    if leader is None:
        return None, ["no workspace"], None
    if not leader.name:
        return None, [desk_rearm.leaderless_status(run.herdr.runner, leader)], None
    view = desk_idle.observe(div, leader, run.herdr, run.configured, run.opts.clock())
    return leader, desk_idle.idle_blockers(view, idle_after_s), view


def _recheck(
    div: divisions.Division, run: Pass, pane: str
) -> tuple[str, desk_screen.Quota]:
    run.herdr = desk_idle.Herdr.read(run.herdr.runner)
    leader, blockers, view = check(div, run, 0.0)
    if leader is None or view is None or leader.pane_id != pane:
        return "desk pane changed before close", ""
    return "; ".join(blockers), view.quota


def finish(div: divisions.Division, run: Pass, *, requested: bool) -> str:
    label = divisions.workspace_label(div)
    with divisions.file_lock(rotation_stop.leader_lock_path(divisions.agent_name(div))):
        run.herdr = desk_idle.Herdr.read(run.herdr.runner)
        leader, blockers, view = check(
            div, run, 0.0 if requested else run.opts.idle_after_s
        )
        if leader is None or view is None or blockers:
            return f"kept {label} awake ({'; '.join(blockers)})"
        if view.quota:
            pane = leader.pane_id
            reason = desk_quota.prepare(
                div,
                leader,
                run.herdr.runner,
                view.quota,
                lambda: _recheck(div, run, pane),
            )
            if reason:
                log_event("desk-sleep-skipped", division=div.name, reason=reason)
                return f"kept {label} awake ({reason})"
        elif not desk_close.handoff_ready(div, leader):
            log_event("desk-sleep-skipped", division=div.name, reason="no handoff note")
            return f"kept {label} awake (no handoff note after {int(run.opts.wait_s)}s)"

        def final_check() -> bool:
            error, quota = _recheck(div, run, leader.pane_id)
            return (
                not error
                and quota == ("" if view.quota == "menu" else view.quota)
                and run.herdr.leader(div, run.configured) == leader
                and desk_close.handoff_ready(div, leader)
            )

        closing = desk_close.Closing(
            run.opts.clock(), view.idle_s, run.opts.proc, final_check
        )
        line = desk_close.close_desk(div, leader, run.herdr.runner, closing)
    if line.startswith("slept ") and any(desk_idle.pending_work(div, run.opts.clock())):
        reason = "work arrived while it slept"
        woke = desk_hook.wake(div.name, reason) or "not started"
        line += f"; {woke} again: {reason}"
    return line
