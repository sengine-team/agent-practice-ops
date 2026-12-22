"""Desk sleep receipt."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
)
from agent_ops.desk_idle import Herdr
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.oversee_target import OverseeError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader

from agent_ops.desk_marker_process import marker_identity, pane_tab, rows, server


def state_file(agent: str) -> Path:
    return divisions.state_path() / "desks" / f"{agent}.json"


def slept_record(agent: str) -> JsonObject:
    try:
        path = state_file(agent)
        return loads_object(path.read_text(encoding="utf-8")) or JsonObject()
    except (OSError, UnicodeDecodeError):
        return JsonObject()


def number(record: JsonObject, key: str) -> float:
    value = record.get(key)
    return float(value) if isinstance(value, (int, float)) else 0.0


def desk_state(
    div: divisions.Division, herdr: Herdr, configured: Mapping[str, divisions.Division]
) -> str:
    leader = herdr.leader(div, configured)
    if leader is None:
        return "stopped (no workspace)"
    if leader.name:
        return f"awake ({leader.status}, {leader.kind or 'unknown host'})"
    if marker_state(div, leader, herdr.runner) != "sleeping":
        return "reconcile"
    record = slept_record(divisions.agent_name(div))
    slept_at, rss = number(record, "slept_at"), int(number(record, "rss_kib"))
    if not slept_at:
        return "sleeping"
    since = time.strftime("%H:%M", time.localtime(slept_at))
    return f"sleeping since {since}, {rss // 1024} MiB freed"


def desk_lines(
    runner: Runner, configured: Mapping[str, divisions.Division]
) -> list[str]:
    herdr = Herdr.read(runner)
    if not herdr.workspaces:
        return ["desks: herdr unavailable"]
    rows = [
        (divisions.workspace_label(d), desk_state(d, herdr, configured))
        for d in configured.values()
    ]
    counts = {
        state: sum(1 for _, text in rows if text.startswith(state))
        for state in ("awake", "sleeping", "stopped", "reconcile")
    }
    width = max((len(label) for label, _ in rows), default=0)
    tally = ", ".join(f"{n} {state}" for state, n in counts.items())
    return [f"{label:<{width}}  {text}" for label, text in rows] + [
        f"desks: {tally}; oversee never sleeps"
    ]


def validate(
    run: Runner,
    owner: tuple[divisions.Division, str],
    rec: JsonObject,
    *,
    absent_ok: bool = False,
    proc: Path = Path("/proc"),
) -> bool:
    div, ws = owner
    _validate_receipt(run, div, ws, rec)
    pane = str(rec["pane"])
    if not _validate_marker_layout(run, div, ws, rec, absent_ok):
        return False
    _validate_marker_owner(run, div, ws, pane)
    if marker_identity(run, pane, str(rec["transition"]), proc) != rec["marker"]:
        raise ValueError("marker process changed")
    return True


def _validate_receipt(
    run: Runner, div: divisions.Division, ws: str, rec: JsonObject
) -> None:
    name = divisions.agent_name(div)
    expected = {
        "version": 2,
        "agent": name,
        "division": div.name,
        "workspace": ws,
        "server": server(run),
    }
    if any(rec.get(k) != v for k, v in expected.items()):
        raise ValueError("wrong sleep receipt owner or server")
    if not all(
        isinstance(rec.get(k), str) and rec[k]
        for k in ("transition", "pane", "tab", "marker")
    ):
        raise ValueError("incomplete sleep receipt")


def _validate_marker_layout(
    run: Runner,
    div: divisions.Division,
    ws: str,
    rec: JsonObject,
    absent_ok: bool,
) -> bool:
    tab = pane_tab(run, ws, str(rec["pane"]))
    label = f"{divisions.workspace_label(div)}-sleeping"
    found = [t["tab_id"] for t in rows(run, "tab", ws) if t.get("label") == label]
    if absent_ok and not tab and not found:
        return False
    if not tab or found != [tab] or tab != rec["tab"]:
        raise ValueError("marker layout changed")
    return True


def _validate_marker_owner(
    run: Runner, div: divisions.Division, ws: str, pane: str
) -> None:
    snapshot = Herdr.read(run)
    if snapshot.workspace_ids().get(divisions.workspace_label(div)) != ws:
        raise ValueError("unverified workspace")
    if any(a.get("pane_id") == pane for a in snapshot.agents):
        raise ValueError("marker has an agent")


def marker_state(div: divisions.Division, leader: Leader, run: Runner) -> str:
    rec = slept_record(divisions.agent_name(div))
    if rec.get("phase") != "sleeping" or leader.ws_label != divisions.workspace_label(
        div
    ):
        return "reconcile"
    try:
        _ = validate(run, (div, leader.ws_id), rec)
    except (ValueError, OSError, OverseeError):
        return "reconcile"
    return "sleeping"
