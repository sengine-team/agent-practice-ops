"""Flag divisions whose independent ready handoffs sit idle beside unrelated work."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import (
    division_pause,
    division_ready,
    division_ready_plan_units,
    divisions,
    divisions_io,
    wake,
)
from agent_ops.division_ready_active import num_field
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.garden_host import ExecFn
    from agent_ops.jsontypes import JsonObject

STALL_S = 3600.0
ID_SAMPLE_CHARS = 512


def _include_handoff(row: JsonObject) -> bool:
    return row.get("priority") != "low" or not str(row.get("id") or "").startswith(
        "garden-sprawl-"
    )


def _id_sample(ready: tuple[str, ...]) -> str:
    ids: list[str] = []
    remaining = ID_SAMPLE_CHARS
    for hid in ready:
        cost = len(hid) + (2 if ids else 0)
        if cost > remaining:
            break
        ids.append(hid)
        remaining -= cost
    omitted = len(ready) - len(ids)
    if omitted:
        ids.append(f"({omitted} more)")
    return ", ".join(ids)


def stall_findings(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    moment: float,
    agents: Sequence[JsonObject] = (),
) -> dict[str, list[str]]:
    """Map each stalled division to one finding line.

    An unpaused division stalls when it has no active owner question, has queued
    launches or run workers, and still holds handoffs that name none of their IDs and
    were delivered at least ``STALL_S`` ago. When ``agents`` lists live
    sessions and the division's lead is not among them, the line says so:
    the ready-work wake only reaches a running lead.
    """
    live = {str(row.get("name") or "") for row in agents}
    index = division_ready.load_activity_index(root, loaded, agents)
    scope = division_ready.ReadyScope(
        root, moment, grace_s=STALL_S, activity=index, handoff_filter=_include_handoff
    )
    out: dict[str, list[str]] = {}
    for name in sorted(
        index.active_divs - index.blocked_divs - division_pause.paused()
    ):
        if name not in loaded:
            continue
        ready = tuple(
            dict.fromkeys(
                item.partition(": ")[0].removeprefix("handoff ")
                for item in division_ready.independent_handoffs(name, scope, index)
            )
        )
        if ready:
            lead = divisions.agent_name(loaded[name])
            missing = (
                f"; lead {lead} is not running, start it with "
                f"`agent-ops desks wake {name}`"
                if live and lead not in live
                else ""
            )
            out[name] = [
                f"ready-idle ({name}): {len(ready)} independent handoff(s) waited "
                f"over {int(STALL_S // 60)}m while only unrelated work ran: "
                f"{_id_sample(ready)}{missing}"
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
    return [
        *((div, line) for div, lines in found.items() for line in lines),
        *division_ready_plan_units.findings(root, loaded, agents or ()).values(),
    ]


PLAN_STALL_S = 1800.0


def escalate_plan_findings(
    root: Path, findings: dict[str, tuple[str, str]], moment: float
) -> None:
    """Send one Oversee notice per division for continuous 30-minute lapses."""
    state = root / "plan-unit-incomplete.json"
    paused = division_pause.paused()
    with divisions.file_lock(state):
        try:
            prior = loads_object(state.read_text(encoding="utf-8"))
        except (FileNotFoundError, UnicodeError):
            prior = None
        seen: dict[str, float] = {}
        lapsed: dict[str, list[tuple[float, str]]] = {}
        for key, (division, _line) in sorted(findings.items()):
            if division in paused:
                continue
            stamp = num_field(prior.get(key)) if prior is not None else None
            since = moment if stamp is None or stamp > moment else stamp
            seen[key] = since
            if moment - since >= PLAN_STALL_S:
                lapsed.setdefault(division, []).append((since, key))
        for division, rows in sorted(lapsed.items()):
            _notify_plan_stall(root, division, rows, moment)
        if seen != (prior or {}):
            divisions.atomic_write(state, json.dumps(seen, sort_keys=True) + "\n")


_SHOWN_UNITS = 5


def _notify_plan_stall(
    root: Path, division: str, rows: list[tuple[float, str]], moment: float
) -> None:
    keys = [key for _, key in rows]
    key = f"plan-unit-incomplete:{division}:{min(since for since, _ in rows)}"
    shown = ", ".join(keys[:_SHOWN_UNITS])
    more = f", ({len(keys) - _SHOWN_UNITS} more)" if len(keys) > _SHOWN_UNITS else ""
    body = (
        f"{division_ready_plan_units.FINDING_PREFIX}{division}): {len(keys)} ready "
        f"unit(s) with no verified shipment or open build for at least 30 minutes: "
        f"{shown}{more}"
    )
    if wake.has_notice("oversee", body, key):
        return
    opts = wake.WakeOptions(key=key, now=moment, state_dir=root)
    result = wake.wake_agent("oversee", body, opts=opts)
    _ = wake.mark_oversee_owed(queued=result.outcome == "queued", state_dir=root)


def check_plan_units(moment: float, herdr: Runner) -> None:
    """Track plan-unit findings during the periodic Oversee rotation."""
    loaded = divisions.load_divisions()
    agents = divisions_io.decode_live_agents(herdr(["agent", "list"]))
    if agents is None:
        return
    root = divisions.state_path()
    found = division_ready_plan_units.findings(root, loaded, agents)
    escalate_plan_findings(root, found, moment)
