"""2h idle sleep/rotation and 4h/context-size nudging for standing overseers."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from agent_ops import (
    context_usage,
    divisions,
    leader_load,
    oversee_sessions,
    prompt_snapshot,
    prompts,
    rotate_herdr,
    rotate_policy,
)
from agent_ops.rotate_policy import (
    ROTATABLE,
    RotationState,
    rotation_action,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner

default_cwd = prompt_snapshot.default_cwd
record_session_start = oversee_sessions.record_session_start
session_info = oversee_sessions.session_info
mark_nudged = oversee_sessions.mark_nudged


def rotate_labels(
    configured: Mapping[str, divisions.Division], division: str | None = None
) -> list[tuple[str | None, str]]:
    if division:
        m = divisions.find_division(division, configured)
        lbl = f"{division}:ovr" if m is None else divisions.workspace_label(m)
        return [(division if m is None else m.short, lbl)]
    rest = ((d.short, divisions.workspace_label(d)) for d in configured.values())
    return [(None, "oversee"), *rest]


def _build_state(
    leader: rotate_policy.Leader, load: leader_load.LeaderLoad, *, force: bool
) -> tuple[str, RotationState]:
    agent_name, now = divisions.agent_name(leader.div_arg), time.time()
    label = leader.label
    age_s, nudged = session_info(label, now=now)
    if age_s is None and label.endswith(":ovr"):
        age_s, nudged = session_info(f"ovr:{label[:-4]}", now=now)
    idle_s = oversee_sessions.idle_seconds(
        label,
        f"{leader.status}:{leader.seq}",
        resting=leader.status in ROTATABLE,
        now=now,
    )
    ready = prompts.handoff_ready(agent_name, None if age_s is None else now - age_s)
    div_key = leader.div.name if leader.div is not None else "oversee"
    ctx = 0 if force or nudged or ready else context_usage.read_context_tokens(div_key)
    is_div = leader.div_arg is not None
    state = RotationState(
        leader.status, age_s, nudged, ready, ctx, is_div, idle_s, load.busy
    )
    return agent_name, state


def _nudge(
    runner: Runner,
    leader: rotate_policy.Leader,
    state: RotationState,
    load: leader_load.LeaderLoad,
) -> str:
    _ = rotate_herdr.prune_stale_panes(runner, leader.ws_id, leader.label)
    reason = rotate_policy.nudge_reason(state, load.describe())
    agent_name = divisions.agent_name(leader.div_arg)
    msg = prompts.handoff_nudge_text(agent_name, reason=reason)
    _ = runner(["agent", "prompt", leader.name or agent_name, msg])
    mark_nudged(leader.label)
    return f"nudged {leader.label} ({reason})"


def _rotate(
    runner: Runner,
    leader: rotate_policy.Leader,
    relaunch: Callable[[str | None, str, str], tuple[str, str]],
) -> str:
    if waiting := rotate_policy.retry_wait_line(leader.label):
        return waiting
    old_panes = rotate_herdr.list_workspace_panes(runner, leader.ws_id)
    try:
        chosen_kind, new_pane = relaunch(leader.div_arg, leader.ws_id, leader.kind)
    except RuntimeError as exc:
        oversee_sessions.note_rotate_failure(leader.label)
        return f"failed {leader.label}: {exc}"
    if new_pane:
        rotate_herdr.close_panes(runner, [p for p in old_panes if p != new_pane])
    return f"rotated {leader.label} -> {chosen_kind} ({new_pane})"


def _apply_one(
    runner: Runner,
    leader: rotate_policy.Leader,
    load: leader_load.LeaderLoad,
    *,
    force: bool,
    relaunch: Callable[[str | None, str, str], tuple[str, str]],
) -> str:
    agent_name, state = _build_state(leader, load, force=force)
    lock_path = divisions.state_path() / "locks" / f"oversee-{agent_name}"
    with divisions.file_lock(lock_path):
        action = rotation_action(state, force=force)
        if action == "nudge":
            return _nudge(runner, leader, state, load)
        if action == "sleep":
            ws_id, label = leader.ws_id, leader.label
            pane = rotate_herdr.sleep_workspace(runner, ws_id, label, default_cwd(None))
            return f"slept {label} ({pane or ws_id})"
        if action == "hold":
            return rotate_policy.held_line(leader, state, load.describe())
        if action == "rotate":
            return _rotate(runner, leader, relaunch)
        pruned = rotate_herdr.prune_stale_panes(runner, leader.ws_id, leader.label)
        note = f"; pruned {len(pruned)} stale" if pruned else ""
        return f"skipped {leader.label} ({leader.status}{note})"


def run_rotation(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    *,
    force: bool,
    relaunch: Callable[[str | None, str, str], tuple[str, str]],
) -> list[str]:
    """Sleep idle (>=2h) or rotate leaders, nudge large/4h ones, hold ones with open work."""
    ws_map = rotate_herdr.workspace_status_map(runner)
    agents = rotate_herdr.agent_rows(runner)
    ws_ids = {lbl: hit[0] for lbl, hit in ws_map.items()}
    lines: list[str] = []
    for div_arg, label in rotate_labels(configured, division):
        leader = rotate_policy.find_leader(configured, agents, ws_map, div_arg, label)
        if leader is None:
            continue
        load = leader_load.collect_load(leader.div, configured, agents, ws_ids)
        lines.append(_apply_one(runner, leader, load, force=force, relaunch=relaunch))
    return lines
