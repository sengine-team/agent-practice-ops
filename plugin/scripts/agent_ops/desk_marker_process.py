"""Desk marker process."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    desk_idle,
    divisions,
    oversee,
    oversee_sessions,
)
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner


def record_activity(
    configured: Mapping[str, divisions.Division], herdr: desk_idle.Herdr, now: float
) -> None:
    """Note each live desk's state so a later idle check measures from the real change.

    The idle clock restarts whenever a desk's Herdr state key differs from the one last
    recorded. Without a regular look, a key that changed hours ago reads as a change now.
    """
    for div in configured.values():
        leader = herdr.leader(div, configured)
        if leader is None or not leader.name:
            continue
        _ = oversee_sessions.idle_seconds(
            leader.label,
            f"{leader.status}:{leader.seq}",
            resting=leader.status in desk_idle.RESTING,
            now=now,
        )


def result(run: Runner, *args: str) -> JsonObject:
    response = run(list(args))
    data = loads_object(response.stdout) if not response.returncode else None
    value = data.get("result") if data else None
    if not isinstance(value, JsonObject):
        raise ValueError(f"unverified Herdr response for {args[0]} {args[1]}")
    return value


def rows(run: Runner, kind: str, ws: str = "") -> list[JsonObject]:
    args = ["--workspace", ws] if ws else []
    values = result(run, kind, "list", *args).get(f"{kind}s")
    if not is_list(values):
        raise ValueError("invalid layout")
    parsed = [v for v in values if isinstance(v, JsonObject) and v.get(f"{kind}_id")]
    if len(parsed) != len(values):
        raise ValueError("incomplete layout")
    return parsed


def pane_tab(run: Runner, ws: str, pane: str) -> str:
    panes = rows(run, "pane", ws)
    hits = [p for p in panes if p.get("pane_id") == pane]
    if not hits and panes and all(p.get("workspace_id") == ws for p in panes):
        return ""
    if len(hits) != 1 or hits[0].get("workspace_id") != ws or not hits[0].get("tab_id"):
        raise ValueError("pane identity uncertain")
    return str(hits[0]["tab_id"])


def pane_process(run: Runner, pane: str) -> JsonObject:
    info = result(run, "pane", "process-info", "--pane", pane).get("process_info")
    if not isinstance(info, JsonObject) or info.get("pane_id") != pane:
        raise ValueError("process identity unavailable")
    return info


def ticks(proc: Path, pid: int) -> str:
    stat = (proc / str(pid) / "stat").read_text().rsplit(")", 1)[-1].split()
    if len(stat) < 20 or not stat[19].isdigit():
        raise ValueError("malformed process identity")
    return stat[19]


def server(run: Runner) -> str:
    socket = Path(oversee.find_socket({}, run))
    identity = socket.stat()
    if not socket.is_socket():
        raise ValueError("invalid Herdr socket")
    return f"{socket}:{identity.st_dev}:{identity.st_ino}:{identity.st_ctime_ns}"


def marker_identity(run: Runner, pane: str, token: str, proc: Path) -> str:
    info = pane_process(run, pane)
    pid = info.get("shell_pid")
    if (
        not isinstance(pid, int)
        or pid < 1
        or info.get("foreground_process_group_id") != pid
    ):
        raise ValueError("marker is not the root foreground process")
    root = proc / str(pid)
    start = ticks(proc, pid)
    if (
        not (root / "exe").samefile("/usr/bin/sleep")
        or (root / "cmdline").read_bytes() != b"/usr/bin/sleep\0infinity\0"
    ):
        raise ValueError("unrecognized marker executable")
    env = (root / "environ").read_bytes().split(b"\0")
    if f"AGENT_OPS_MARKER={token}".encode() not in env or ticks(proc, pid) != start:
        raise ValueError("marker identity changed")
    return f"{pid}:{start}"
