"""Ask a desk for its handoff note, and end a desk's agent while keeping its workspace."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    desk_idle,
    desk_wake,
    divisions,
    handoffs,
    message_delivery,
    oversee_sessions,
    prompt_snapshot,
    prompts,
    rotate_herdr,
    wake,
)
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader

SLEEP_TAB_SUFFIX = "sleeping"


@dataclass(frozen=True)
class Closing:
    """When the desk is closed, how long it sat idle, and where to measure its RAM."""

    now: float
    idle_s: float
    proc: Path


def sleep_label(div: divisions.Division) -> str:
    """The tab label a sleeping desk shows in its workspace."""
    return divisions.workspace_tab_label(
        divisions.workspace_label(div), SLEEP_TAB_SUFFIX
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def pane_rss_kib(runner: Runner, pane_id: str, proc: Path) -> int:
    """Sum resident memory over the pane's foreground process group."""
    res = runner(["pane", "process-info", "--pane", pane_id])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    if not isinstance(info, JsonObject):
        return 0
    pgid = info.get("foreground_process_group_id")
    if not isinstance(pgid, int) or isinstance(pgid, bool):
        return 0
    pages = 0
    for stat in proc.glob("[0-9]*/stat"):
        fields = _read(stat).rsplit(")", 1)[-1].split()
        if len(fields) > 2 and fields[2] == str(pgid):
            statm = _read(stat.with_name("statm")).split()
            pages += int(statm[1]) if len(statm) > 1 and statm[1].isdigit() else 0
    return pages * os.sysconf("SC_PAGE_SIZE") // 1024


def handoff_ready(div: divisions.Division, leader: Leader) -> bool:
    """True when the desk wrote a handoff note during its current session."""
    return prompts.current_handoff_ready(
        divisions.agent_name(div), leader.label, pane_id=leader.pane_id
    )


def request_handoff(div: divisions.Division, leader: Leader) -> str:
    """Queue the handoff request in the desk's inbox; return why its pointer waits."""
    agent = divisions.agent_name(div)
    started = oversee_sessions.session_started_at(leader.label, pane_id=leader.pane_id)
    body = (
        f"{desk_idle.SLEEP_REQUEST_MARK} {leader.label} is idle and will sleep to free RAM. "
        "Agent Ops starts it again when new work arrives. "
        + prompts.handoff_nudge_text(agent, reason="Idle desk sleep")
    )
    key = f"desk-sleep:{leader.label}:{leader.pane_id}:{started}"
    sent = wake.wake_agent(
        agent, body, division=div.name, opts=wake.WakeOptions(key=key, pointer=True)
    )
    if sent.outcome != "queued":
        return sent.detail or sent.outcome
    held = [r for r in message_delivery.flush_pointers(div.name) if not r.typed]
    return held[0].detail if held else ""


def close_desk(
    div: divisions.Division, leader: Leader, runner: Runner, closing: Closing
) -> str:
    """End the desk's agent, leave a sleeping tab, and record the sleep."""
    agent = divisions.agent_name(div)
    rss = pane_rss_kib(runner, leader.pane_id, closing.proc)
    cwd = prompt_snapshot.default_cwd(None, div)
    pane = rotate_herdr.sleep_workspace(runner, leader.ws_id, sleep_label(div), cwd)
    if not pane:
        return f"failed {leader.label}: herdr did not open the sleeping tab"
    moment = closing.now
    desk_wake.record_sleep(
        agent, {"slept_at": moment, "rss_kib": rss, "host": leader.kind, "pane": pane}
    )
    log_event(
        "desk-sleep",
        division=div.name,
        agent=agent,
        host=leader.kind,
        rss_kib=rss,
        idle_s=round(closing.idle_s, 1),
    )
    for item in handoffs.list_handoffs(div.name, inbox=True):
        if desk_idle.is_sleep_request(item):
            _ = handoffs.mark_done(item.id, now=moment)
    return f"slept {leader.label} ({rss // 1024} MiB freed)"
