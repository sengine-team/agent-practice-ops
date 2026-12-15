"""Ask a desk for its handoff note, and end a desk's agent while keeping its workspace."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    desk_handoffs,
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
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable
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
    return divisions.workspace_tab_label(
        divisions.workspace_label(div), SLEEP_TAB_SUFFIX
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def pane_rss_kib(runner: Runner, pane_id: str, proc: Path) -> int:
    """Sum resident memory over the processes Herdr lists in the pane's foreground."""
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


def request_handoff(div: divisions.Division, leader: Leader, runner: Runner) -> str:
    """Queue and notify the live desk through Agent Ops; return any refusal."""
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
            leader.name, body, division=div.name, opts=wake.WakeOptions(key)
        )
        if sent.error:
            return sent.error
    _ = wake.pointer_mark(div.name).write_text(leader.name, encoding="utf-8")
    pointers = message_delivery.flush_pointers(div.name, herdr=runner)
    return next((r.detail for r in pointers if not r.typed), "")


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
    fields = {"division": div.name, "agent": agent, "host": leader.kind, "rss_kib": rss}
    log_event("desk-sleep", **fields, idle_s=round(closing.idle_s, 1))
    for item in handoffs.list_handoffs(div.name):
        if desk_idle.is_sleep_request(item):
            _ = handoffs.mark_done(item.id, now=moment)
    return f"slept {leader.label} ({rss // 1024} MiB freed)"


def wake_notice(div: str, key: str, body: str, *, flush: bool = False) -> bool:
    found = divisions.find_desk(div, divisions.load_divisions())
    if found is not None:
        cat, agent = found.name, divisions.agent_name(found)
    elif handoffs.canonical_division(div) == divisions.OVERSEE_DIVISION:
        cat = agent = divisions.OVERSEE_DIVISION
    else:
        return False
    if handoffs.find_handoff(wake.receipt_id(cat, body, key)) is not None:
        return True
    opts = wake.WakeOptions(key=key, pointer=True)
    res = wake.wake_agent(agent, body, division=cat, opts=opts)
    if res.outcome == "queued":
        if found is None:
            _ = wake.mark_oversee_owed(queued=True, wake=True)
        if flush:
            _ = (
                desk_handoffs.flush_oversee()
                if found is None
                else message_delivery.flush_pointers(cat)
            )
    return res.outcome == "queued"


def garden[T](
    run: Callable[[T], int],
    args: T,
    moment: float,
    deliver: Callable[..., object],
) -> int:
    """Run ``agent-ops garden`` and deliver/flush owed escalation and digest wakes."""
    code = run(args)
    if code != 0 or getattr(args, "dry_run", False):
        return code
    if raw := str(getattr(args, "escalate", "") or "").strip():
        found = divisions.find_division(raw, divisions.load_divisions())
        div = found.name if found else handoffs.canonical_division(raw)
        if div not in handoffs.paused_divisions():
            _ = deliver(division=div, now=moment)
            _ = message_delivery.flush_pointers(div)
    if getattr(args, "notify", False):
        if getattr(args, "wake", False):
            desk_handoffs.flush_oversee_wake(moment)
        else:
            _ = message_delivery.flush_pointers()
    return code


def decisions(run: Callable[[], int], args: object, moment: float) -> int:
    """Run ``agent-ops decisions`` and push owed pointers after a tick."""
    code = run()
    if (code, getattr(args, "decisions_command", "")) == (0, "tick"):
        desk_handoffs.flush_oversee_wake(moment)
    return code
