"""Dispatch herdr inventory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    offload,
)
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner


def _herdr_argv(machine: str) -> list[str]:
    if machine == "local":
        return ["agent", "list"]
    for host in offload.load_hosts():
        if host.herdr_machine and machine in {host.name, host.herdr_machine}:
            return ["--machine", host.herdr_machine, "agent", "list"]
    return []


def live_agents(
    machine: str,
    herdr: Runner,
    cache: dict[str, set[str] | None],
    *,
    ignore_done: bool = False,
) -> set[str] | None:
    """Return listed agent names, or None if unreachable. Use a cache per filter."""
    if machine in cache:
        return cache[machine]
    argv = _herdr_argv(machine)
    res = herdr(argv) if argv else None
    parsed = loads_object(res.stdout) if res and res.returncode == 0 else None
    result = parsed.get("result") if parsed else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        cache[machine] = None
        return None
    names = {
        n
        for r in rows
        if isinstance(r, JsonObject)
        and isinstance(n := r.get("name"), str)
        and not (ignore_done and r.get("agent_status") == "done")
    }
    cache[machine] = names
    return names
