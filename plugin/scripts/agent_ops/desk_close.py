from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    desk_idle,
    desk_rearm,
    desk_wake,
    divisions,
    handoffs,
    prompt_snapshot,
)
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader


from agent_ops.desk_handoff import handoff_ready as handoff_ready
from agent_ops.desk_handoff import pane_rss_kib as pane_rss_kib
from agent_ops.desk_handoff import request_handoff as request_handoff
from agent_ops.desk_handoff import write_quota_handoff as write_quota_handoff


@dataclass(frozen=True)
class Closing:
    now: float
    idle_s: float
    proc: Path
    recheck: Callable[[], bool]


def close_desk(
    div: divisions.Division, leader: Leader, runner: Runner, closing: Closing
) -> str:
    agent = divisions.agent_name(div)
    rss = pane_rss_kib(runner, leader.pane_id, closing.proc)
    try:
        _sleep(div, leader, runner, closing, rss)
    except (ValueError, OSError, RuntimeError) as exc:
        return f"failed {leader.label}: {exc}"
    moment = closing.now
    fields = {"division": div.name, "agent": agent, "host": leader.kind, "rss_kib": rss}
    log_event("desk-sleep", **fields, idle_s=round(closing.idle_s, 1))
    for item in handoffs.list_handoffs(div.name):
        if desk_idle.is_sleep_request(item):
            _ = handoffs.mark_done(item.id, now=moment)
    return f"slept {leader.label} ({rss // 1024} MiB freed)"


def _desk_pid(run: Runner, pane: str, proc: Path) -> tuple[int, str]:
    info = desk_wake.pane_process(run, pane)
    pid = info.get("foreground_process_group_id")
    group = info.get("foreground_processes")
    if (
        not isinstance(pid, int)
        or pid < 1
        or not is_list(group)
        or not any(isinstance(p, JsonObject) and p.get("pid") == pid for p in group)
    ):
        raise ValueError("unverified desk process")
    return pid, desk_wake.ticks(proc, pid)


def _exited(proc: Path, pid: int, start: str) -> bool:
    for _ in range(20):
        try:
            if desk_wake.ticks(proc, pid) != start:
                return True
        except FileNotFoundError:
            return True
        time.sleep(0.05)
    return False


def _create_marker_tab(
    div: divisions.Division, run: Runner, rec: JsonObject
) -> tuple[str, str]:
    ws, token = str(rec["workspace"]), str(rec["transition"])
    label = f"{divisions.workspace_label(div)}-{desk_rearm.SLEEP_TAB_SUFFIX}"
    if any(t.get("label") == label for t in desk_wake.rows(run, "tab", ws)):
        raise ValueError("existing sleep marker requires reconciliation")
    root = desk_wake.result(
        run,
        "tab",
        "create",
        "--workspace",
        ws,
        "--label",
        label,
        "--cwd",
        prompt_snapshot.default_cwd(None, div),
        "--no-focus",
        "--env",
        f"AGENT_OPS_MARKER={token}",
    ).get("root_pane")
    if (
        not isinstance(root, JsonObject)
        or root.get("workspace_id") != ws
        or not root.get("pane_id")
    ):
        raise ValueError("marker creation uncertain")
    pane = str(root["pane_id"])
    tab = desk_wake.pane_tab(run, ws, pane)
    if not tab or tab != root.get("tab_id") or pane == rec["desk"]:
        raise ValueError("invalid new tab")
    rec.update(pane=pane, tab=tab)
    desk_wake.record_sleep(str(rec["agent"]), rec)
    return pane, token


def _replace_marker_shell(
    run: Runner, pane: str, token: str, proc: Path
) -> tuple[int, str]:
    # Herdr creates a shell. Replace it and prove the root PID now runs sleep.
    info = desk_wake.pane_process(run, pane)
    pid = info.get("shell_pid")
    if (
        not isinstance(pid, int)
        or pid < 1
        or info.get("foreground_process_group_id") != pid
    ):
        raise ValueError("unverified new shell")
    before = desk_wake.ticks(proc, pid)
    environment = (proc / str(pid) / "environ").read_bytes().split(b"\0")
    if f"AGENT_OPS_MARKER={token}".encode() not in environment:
        raise ValueError("unowned new shell")
    if run(["pane", "run", pane, "exec /usr/bin/sleep infinity"]).returncode:
        raise ValueError("failed to exec marker")
    return pid, before


def _confirm_marker(
    run: Runner, pane: str, token: str, proc: Path, expected: str
) -> str:
    for _ in range(30):
        try:
            marker = desk_wake.marker_identity(run, pane, token, proc)
            if marker != expected:
                raise ValueError("shell process changed")
            return marker
        except (ValueError, FileNotFoundError):
            time.sleep(0.05)
    raise ValueError("cannot prove marker process")


def _marker(div: divisions.Division, run: Runner, rec: JsonObject, proc: Path) -> None:
    pane, token = _create_marker_tab(div, run, rec)
    pid, before = _replace_marker_shell(run, pane, token, proc)
    rec["marker"] = _confirm_marker(run, pane, token, proc, f"{pid}:{before}")


def _sleep(
    div: divisions.Division, leader: Leader, run: Runner, closing: Closing, rss: int
) -> None:
    agent = divisions.agent_name(div)
    ws, pane, proc = leader.ws_id, leader.pane_id, closing.proc
    if (
        desk_wake.state_file(agent).exists()
        or leader.ws_label != divisions.workspace_label(div)
        or leader.name != agent
    ):
        raise ValueError("existing receipt or unexpected leader needs reconciliation")
    pid, start = _desk_pid(run, pane, proc)
    tab = desk_wake.pane_tab(run, ws, pane)
    if not tab:
        raise ValueError("desk missing")
    rec = JsonObject(
        version=2,
        phase="pending",
        transition=secrets.token_hex(16),
        agent=agent,
        division=div.name,
        server=desk_wake.server(run),
        workspace=ws,
        desk=pane,
        desk_tab=tab,
        desk_pid=pid,
        desk_start=start,
        host=leader.kind,
        seq=leader.seq,
        status=leader.status,
        rss_kib=rss,
    )
    desk_wake.record_sleep(agent, rec)
    _marker(div, run, rec, proc)
    desk_wake.record_sleep(agent, rec)
    _ = desk_wake.validate(run, (div, ws), rec, proc=proc)
    if (
        _desk_pid(run, pane, proc) != (pid, start)
        or desk_wake.pane_tab(run, ws, pane) != tab
    ):
        raise ValueError("desk identity changed")
    if not closing.recheck() or run(["pane", "close", pane]).returncode:
        if desk_wake.pane_tab(run, ws, pane) == tab and _desk_pid(run, pane, proc) == (
            pid,
            start,
        ):
            _ = desk_wake.validate(run, (div, ws), rec, proc=proc)
            _ = run(["pane", "close", str(rec["pane"])])
            if desk_wake.validate(run, (div, ws), rec, proc=proc, absent_ok=True):
                raise ValueError("desk close and marker rollback failed")
            desk_wake.state_file(agent).unlink()
        raise ValueError("close blocked or failed")
    if desk_wake.pane_tab(run, ws, pane) or not _exited(proc, pid, start):
        raise ValueError("desk exit unconfirmed")
    _ = desk_wake.validate(run, (div, ws), rec, proc=proc)
    rec.update(phase="sleeping", slept_at=closing.now)
    desk_wake.record_sleep(agent, rec)
