"""Desk handoff."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import (
    desk_idle,
    divisions,
    handoffs,
    message_delivery,
    oversee_sessions,
    prompts,
    wake,
)
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def pane_rss_kib(runner: Runner, pane_id: str, proc: Path) -> int:
    res = runner(["pane", "process-info", "--pane", pane_id])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    procs = info.get("foreground_processes") if isinstance(info, JsonObject) else None
    rows = [p for p in procs if isinstance(p, JsonObject)] if is_list(procs) else []
    statm = [_read(proc / str(p.get("pid")) / "statm").split() for p in rows]
    pages = sum(int(f[1]) for f in statm if len(f) > 1 and f[1].isdigit())
    return pages * os.sysconf("SC_PAGE_SIZE") // 1024


def handoff_ready(div: divisions.Division, leader: Leader) -> bool:
    name = divisions.agent_name(div)
    return prompts.current_handoff_ready(name, leader.label, pane_id=leader.pane_id)


def write_quota_handoff(div: divisions.Division, leader: Leader, reason: str) -> None:
    pending = ", ".join(
        item.id
        for item in handoffs.list_handoffs(div.name)
        if not desk_idle.is_sleep_request(item)
    )
    prompts.atomic_write(
        prompts.handoff_path(divisions.agent_name(div)),
        f"{leader.label} slept after reaching its quota or usage limit ({reason}).\n"
        f"Open handoffs in the division ledger: {pending or 'none'}.\n"
        "Review the division ledger and restore any session-local work as needed.\n",
    )


def request_handoff(div: divisions.Division, leader: Leader, runner: Runner) -> str:
    agent = divisions.agent_name(div)
    body = (
        f"{desk_idle.SLEEP_REQUEST_MARK} {leader.label} is idle and will sleep to free RAM. "
        "Agent Ops starts it again when new work arrives. "
        + prompts.handoff_nudge_text(agent, reason="Idle desk sleep")
    )
    started = oversee_sessions.session_started_at(leader.label, pane_id=leader.pane_id)
    items = handoffs.list_handoffs(div.name, include_done=True)
    prior = next(
        (
            i
            for i in reversed(items)
            if i.created >= (started or 0.0) and desk_idle.is_sleep_request(i)
        ),
        None,
    )
    if prior is None or prior.delivered is not None:
        retry = "" if prior is None else f":{prior.id}"
        key = f"desk-sleep:{leader.label}:{leader.pane_id}:{started}{retry}"
        sent = wake.wake_agent(
            leader.name,
            body,
            division=div.name,
            opts=wake.WakeOptions(key, pointer=True),
        )
        if sent.error:
            return sent.error
        asked = sent.detail
    else:
        _ = wake.arm_pointer(div.name, leader.name, (prior,))
        asked = prior.id
    # A paused desk gets this request and none of its held work.
    allowed = (*wake.TIMED_NOTICES, asked)
    pointers = message_delivery.flush_pointers(
        div.name, herdr=runner, hold_paused=allowed
    )
    return next((r.detail for r in pointers if not r.typed), "")
