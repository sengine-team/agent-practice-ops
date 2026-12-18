"""Flag divisions whose independent ready handoffs sit idle beside unrelated work."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import division_ready, divisions_io

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops import divisions
    from agent_ops.garden_host import ExecFn
    from agent_ops.jsontypes import JsonObject

STALL_S = 3600.0


def stall_findings(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    moment: float,
    agents: Sequence[JsonObject] = (),
) -> dict[str, list[str]]:
    """Map each stalled division to one finding line.

    A division stalls when it has no active owner question, has queued launches
    or run workers, and still holds handoffs that name none of their IDs and
    were delivered at least ``STALL_S`` ago.
    """
    index = division_ready.load_activity_index(root, loaded, agents)
    scope = division_ready.ReadyScope(root, moment, grace_s=STALL_S, activity=index)
    out: dict[str, list[str]] = {}
    for name in sorted(index.active_divs - index.blocked_divs):
        if name not in loaded:
            continue
        ready = division_ready.independent_handoffs(name, scope, index)
        if ready:
            ids = ", ".join(
                item.split(":", 1)[0].removeprefix("handoff ") for item in ready
            )
            out[name] = [
                f"ready-idle ({name}): {len(ready)} independent handoff(s) waited "
                f"over {int(STALL_S // 60)}m while only unrelated work ran: {ids}"
            ]
    return out


def live_stall_findings(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    moment: float,
    exec_fn: ExecFn,
) -> list[tuple[str, str]]:
    """Return ``(division, line)`` stall findings for the live Herdr agents."""
    agents = divisions_io.decode_live_agents(exec_fn(["herdr", "agent", "list"], None))
    found = stall_findings(root, loaded, moment, agents or ())
    return [(div, line) for div, lines in found.items() for line in lines]
