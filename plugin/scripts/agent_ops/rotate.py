"""2h idle sleep/rotation and 4h/context-size nudging for standing overseers."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    context_usage,
    divisions,
    inbox_cutover,
    leader_load,
    oversee_sessions,
    prompt_snapshot,
    prompts,
    rotate_herdr,
    rotate_policy,
    rotation_stop,
    wake,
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

type Relaunch = Callable[[str | None, str, str, str], tuple[str, str]]


@dataclass(frozen=True)
class HandoffRotation:
    pane_id: str
    kind: str = ""


@dataclass(frozen=True)
class _Rotation:
    relaunch: Relaunch
    force: bool = False
    handoff_pane: str = ""


def rotate_labels(
    configured: Mapping[str, divisions.Division], division: str | None = None
) -> list[tuple[str | None, str]]:
    if division:
        m = divisions.find_division(division, configured)
        tag = division if m is None else m.tag
        return [(tag, divisions.workspace_label(tag))]
    rest = ((d.tag, divisions.workspace_label(d.tag)) for d in configured.values())
    return [(None, "oversee"), *rest]


def _build_state(
    leader: rotate_policy.Leader, load: leader_load.LeaderLoad, *, force: bool
) -> RotationState:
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
    ctx = 0 if force or nudged else context_usage.read_context_tokens(div_key)
    is_div = leader.div_arg is not None
    pending = bool(oversee_sessions.requested_rotation_kind(label, leader.pane_id))
    return RotationState(
        leader.status, age_s, nudged, ready, ctx, is_div, idle_s, load.busy or pending
    )


def _rotate(
    runner: Runner,
    leader: rotate_policy.Leader,
    relaunch: Relaunch,
    *,
    handoff_only: bool = False,
) -> str:
    if waiting := rotate_policy.retry_wait_line(leader.label):
        return waiting
    old_panes = (
        [leader.pane_id]
        if handoff_only
        else rotate_herdr.list_workspace_panes(runner, leader.ws_id)
    )
    kind = oversee_sessions.requested_rotation_kind(leader.label, leader.pane_id)
    try:
        chosen_kind, new_pane = relaunch(
            leader.div_arg, leader.ws_id, leader.kind, kind
        )
    except RuntimeError as exc:
        oversee_sessions.note_rotate_failure(leader.label)
        return f"failed {leader.label}: {exc}"
    if new_pane:
        rotate_herdr.close_panes(runner, [p for p in old_panes if p != new_pane])
    return f"rotated {leader.label} -> {chosen_kind} ({new_pane})"


def ask_for_note(
    leader: rotate_policy.Leader, body: str, key: str, *, pointer: bool = False
) -> wake.WakeResult:
    """Queue ``body`` for ``leader`` once per agent session, deduplicated by ``key``."""
    started = oversee_sessions.session_started_at(leader.label, pane_id=leader.pane_id)
    key = f"{key}:{leader.label}:{leader.pane_id}:{started}"
    opts = wake.WakeOptions(key, state_dir=wake.resolve_state_dir(), pointer=pointer)
    agent = divisions.agent_name(leader.div_arg)
    return wake.wake_agent(agent, body, division=leader.div_arg, opts=opts)


def _nudge(leader: rotate_policy.Leader, reason: str) -> str:
    body = f"Prepare a handoff note for {leader.label}. {reason}"
    result = ask_for_note(leader, body, "rotation-nudge")
    if result.error:
        return f"deferred nudge {leader.label} ({reason}; {result.error})"
    mark_nudged(leader.label)
    return f"queued nudge {leader.label} ({reason})"


def _apply_one(
    runner: Runner,
    leader: rotate_policy.Leader,
    load: leader_load.LeaderLoad,
    *,
    force: bool,
    relaunch: Relaunch,
) -> str:
    state = _build_state(leader, load, force=force)
    if leader.div_arg is None and inbox_cutover.fenced(inbox_cutover.OVERSEE):
        return f"held {leader.label} (Oversee inbox cutover)"
    action = rotation_action(state, force=force)
    if action == "nudge":
        return _nudge(leader, rotate_policy.nudge_reason(state, load.describe()))
    if action == "sleep":
        ws_id, lbl = leader.ws_id, leader.ws_label
        pane = rotate_herdr.sleep_workspace(runner, ws_id, lbl, default_cwd(None))
        return f"slept {leader.label} ({pane or ws_id})"
    if action == "hold":
        return rotate_policy.held_line(leader, state, load.describe())
    if action == "rotate":
        return _rotate(runner, leader, relaunch)
    pruned = rotate_herdr.prune_stale_panes(runner, leader.ws_id, leader.ws_label)
    note = f"; pruned {len(pruned)} stale" if pruned else ""
    return f"skipped {leader.label} ({leader.status}{note})"


def run_rotation(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    *,
    force: bool,
    relaunch: Relaunch,
) -> list[str]:
    """Sleep idle (>=2h) or rotate leaders, nudge large/4h ones, hold ones with open work."""
    return _run(runner, configured, division, _Rotation(relaunch, force=force))


def run_handoff_rotation(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    request: HandoffRotation,
    relaunch: Relaunch,
) -> list[str]:
    """Wait for the stopping pane to settle, then rotate it if its handoff is ready."""
    div = divisions.find_division(division, configured) if division else None
    if division and div is None:
        return []
    if div is None and inbox_cutover.fenced(inbox_cutover.OVERSEE):
        return ["held oversee (Oversee inbox cutover)"]
    if not rotation_stop.wait_for_handoff(runner, div, request.pane_id, request.kind):
        return []
    tag = div.tag if div is not None else None
    return _run(
        runner, configured, tag, _Rotation(relaunch, handoff_pane=request.pane_id)
    )


def _rotate_handoff(
    runner: Runner, leader: rotate_policy.Leader, opts: _Rotation
) -> str:
    if (
        leader.pane_id == opts.handoff_pane
        and leader.status in ROTATABLE
        and prompts.current_handoff_ready(
            divisions.agent_name(leader.div_arg),
            leader.label,
            pane_id=opts.handoff_pane,
        )
    ):
        return _rotate(runner, leader, opts.relaunch, handoff_only=True)
    return f"skipped {leader.label} (handoff no longer ready)"


def _run(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    opts: _Rotation,
) -> list[str]:
    lines: list[str] = []
    targets = (
        [(division, divisions.workspace_label(division))]
        if opts.handoff_pane
        else rotate_labels(configured, division)
    )
    for div_arg, label in targets:
        agent = divisions.agent_name(div_arg)
        with divisions.file_lock(rotation_stop.leader_lock_path(agent)):
            ws_map = rotate_herdr.workspace_status_map(runner)
            agents = rotate_herdr.agent_rows(runner, pane_id=opts.handoff_pane)
            leader = rotate_policy.find_leader(
                configured, agents, ws_map, div_arg, label
            )
            if leader is None:
                continue
            if opts.handoff_pane:
                lines.append(_rotate_handoff(runner, leader, opts))
                continue
            ws_ids = {lbl: hit[0] for lbl, hit in ws_map.items()}
            load = leader_load.collect_load(leader.div, configured, agents, ws_ids)
            lines.append(
                _apply_one(
                    runner,
                    leader,
                    load,
                    force=opts.force,
                    relaunch=opts.relaunch,
                )
            )
    return lines
