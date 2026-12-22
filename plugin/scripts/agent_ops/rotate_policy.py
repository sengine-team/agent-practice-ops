"""What rotation observes about one leader and what it decides to do with it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions, oversee_sessions
from agent_ops.rotate_engine import DIVISION_SWITCH_MARGIN as DIVISION_SWITCH_MARGIN
from agent_ops.rotate_engine import clear_lead as clear_lead

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.jsontypes import JsonObject

IDLE_ROTATE_SECONDS = 2 * 3600
HARD_NUDGE_SECONDS = 4 * 3600
CONTEXT_NUDGE_TOKENS = 150_000
ROTATE_RETRY_SECONDS = 30 * 60
ROTATABLE: frozenset[str] = frozenset({"idle", "done"})
_FORCE_ROTATABLE = frozenset({"idle", "done", "blocked", "unknown", "dropped"})


@dataclass(frozen=True)
class RotationState:
    """Observed state for deciding rotate, nudge, hold, or skip.

    ``idle_s`` is how long the leader has sat unchanged at idle or done; ``age_s`` is
    session age. ``busy`` means it holds delivered handoffs, running dispatches, or
    an active run, which it may drop only after writing a handoff note.
    """

    status: str
    age_s: float | None
    nudged: bool
    handoff_ready: bool = False
    context_tokens: int = 0
    idle_s: float = 0.0
    busy: bool = False
    flags_lost: bool = False


def _idle_action(state: RotationState) -> str:
    age_s = state.idle_s if state.age_s is None else state.age_s
    idle_due = min(age_s, state.idle_s) >= IDLE_ROTATE_SECONDS
    if state.handoff_ready and (idle_due or state.nudged):
        return "rotate"
    if idle_due and state.busy:
        return "hold" if state.nudged else "nudge"
    if state.context_tokens >= CONTEXT_NUDGE_TOKENS and not state.nudged:
        return "nudge"
    return "skip"


def rotation_action(state: RotationState, *, force: bool = False) -> str:
    """Pick what rotation does to one leader; a busy leader without a note is held."""
    if state.flags_lost:
        return "rotate"
    if force:
        if state.status not in _FORCE_ROTATABLE:
            return "skip"
        return "hold" if state.busy and not state.handoff_ready else "rotate"
    if state.status in ROTATABLE:
        return _idle_action(state)
    over_age = state.age_s is not None and state.age_s >= HARD_NUDGE_SECONDS
    over_ctx = state.context_tokens >= CONTEXT_NUDGE_TOKENS
    if state.status == "working" and not state.nudged and (over_age or over_ctx):
        return "nudge"
    return {"dropped": "rotate"}.get(state.status, "skip")


def nudge_reason(state: RotationState, open_work: str) -> str:
    """Say why a leader is asked for a handoff note."""
    if state.idle_s >= IDLE_ROTATE_SECONDS and state.busy:
        return f"Idle >= 2h holding {open_work}"
    if state.context_tokens >= CONTEXT_NUDGE_TOKENS:
        lim, cur = CONTEXT_NUDGE_TOKENS // 1000, state.context_tokens // 1000
        return f"Context usage >= {lim}k tokens ({cur}k)"
    return "Session age >= 4h"


def retry_wait_line(label: str) -> str:
    """Report a rotation of ``label`` that failed under 30 minutes ago, else empty."""
    failed_s = oversee_sessions.rotate_failure_age(label)
    if failed_s is None or failed_s >= ROTATE_RETRY_SECONDS:
        return ""
    return f"waiting {label} (rotation failed {int(failed_s // 60)}m ago)"


@dataclass(frozen=True)
class Leader:
    """One leader workspace as rotation sees it."""

    div_arg: str | None
    div: divisions.Division | None
    label: str
    ws_id: str
    status: str
    seq: str = ""
    kind: str = ""
    name: str = ""
    pane_id: str = ""
    ws_label: str = ""


def _field(row: JsonObject, key: str) -> str:
    return str(row.get(key) or "")


def _leader_row(agents: list[JsonObject], ws_id: str, name: str) -> JsonObject | None:
    fallback = None
    for row in agents:
        if row.get("workspace_id") != ws_id:
            continue
        if divisions.is_interactive_label(
            _field(row, "tab_label") or _field(row, "label")
        ):
            continue
        found = _field(row, "name")
        if found == name:
            return row
        if fallback is None and found.startswith(f"{name}-"):
            fallback = row
    return fallback


def find_leader(
    configured: Mapping[str, divisions.Division],
    agents: list[JsonObject],
    ws_map: Mapping[str, tuple[str, str]],
    div_arg: str | None,
    label: str,
) -> Leader | None:
    """Return the workspace and live agent rotation acts on for ``label``, if any."""
    div = divisions.find_division(div_arg, configured) if div_arg else None
    if div is not None:
        labels = divisions.leader_workspace_labels(div)
    else:
        labels = (label, f"ovr:{label[:-4]}") if label.endswith(":ovr") else (label,)
    matched = next(((name, ws_map[name]) for name in labels if name in ws_map), None)
    if matched is None:
        return None
    ws_lbl, hit = matched
    row = _leader_row(agents, hit[0], divisions.agent_name(div_arg))
    if row is None:
        return Leader(div_arg, div, label, hit[0], hit[1], ws_label=ws_lbl)
    status = str(row.get("agent_status") or hit[1])
    seq, kind = _field(row, "state_change_seq"), _field(row, "agent")
    name = _field(row, "name")
    pane = _field(row, "pane_id")
    return Leader(div_arg, div, label, hit[0], status, seq, kind, name, pane, ws_lbl)


def held_line(leader: Leader, state: RotationState, open_work: str) -> str:
    idle_m = int(state.idle_s // 60)
    return (
        f"held {leader.label} ({leader.status} {idle_m}m; {open_work}; no handoff note)"
    )
