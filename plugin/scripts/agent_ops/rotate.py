"""2h idle rotation and 4h/context-size nudging for standing overseers."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import (
    context_usage,
    divisions,
    inbox_cutover,
    leader_load,
    leader_resume,
    oversee_host,
    oversee_sessions,
    oversee_target,
    oversee_workspace,
    prompt_snapshot,
    prompts,
    rotate_herdr,
    rotate_policy,
    rotation_stop,
    wake,
)
from agent_ops.rotate_policy import ROTATABLE, RotationState, rotation_action

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner

default_cwd = prompt_snapshot.default_cwd
record_session_start = oversee_sessions.record_session_start
session_info = oversee_sessions.session_info
mark_nudged = oversee_sessions.mark_nudged
rotate_labels = leader_load.rotate_labels

type Leaderless = Callable[[Runner, rotate_policy.Leader], str]


type Relaunch = Callable[[str | None, str, str, tuple[str, str]], tuple[str, str]]


@dataclass(frozen=True)
class HandoffRotation:
    pane_id: str
    kind: str = ""
    model: str = ""


@dataclass(frozen=True)
class Rotation:
    """Relaunch and recovery options for a rotation pass."""

    relaunch: Relaunch
    force: bool = False
    handoff: HandoffRotation | None = None
    leaderless: Leaderless | None = None
    resume: leader_resume.Resume | None = None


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
    noted = prompts.handoff_ready(agent_name, None if age_s is None else now - age_s)
    ready = noted or leader.status == "dropped"
    div_key = leader.div.name if leader.div is not None else "oversee"
    ctx = 0 if force or nudged else context_usage.read_context_tokens(div_key)
    pending = any(oversee_sessions.requested_rotation(label, leader.pane_id))
    return RotationState(
        leader.status, age_s, nudged, ready, ctx, idle_s, load.busy or pending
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
    requested = oversee_sessions.requested_rotation(leader.label, leader.pane_id)
    try:
        chosen_kind, new_pane = relaunch(
            leader.div_arg, leader.ws_id, leader.kind, requested
        )
    except RuntimeError as exc:
        oversee_sessions.note_rotate_failure(leader.label)
        return f"failed {leader.label}: {exc}"
    if new_pane:
        rotate_herdr.close_panes(runner, [p for p in old_panes if p != new_pane])
    return f"rotated {leader.label} -> {chosen_kind} ({new_pane})"


def ask_for_note(
    leader: rotate_policy.Leader, body: str, key: str, *, pointer: bool = True
) -> wake.WakeResult:
    """Queue ``body`` for ``leader`` once per agent session, deduplicated by ``key``."""
    started = oversee_sessions.session_started_at(leader.label, pane_id=leader.pane_id)
    key = f"{key}:{leader.label}:{leader.pane_id}:{started}"
    opts = wake.WakeOptions(key, state_dir=wake.resolve_state_dir(), pointer=pointer)
    agent = divisions.agent_name(leader.div_arg)
    div = leader.div.name if leader.div is not None else leader.div_arg
    return wake.wake_agent(agent, body, division=div, opts=opts)


def _nudge(leader: rotate_policy.Leader, reason: str) -> str:
    body = f"Prepare a handoff note for {leader.label}. {reason}"
    result = ask_for_note(leader, body, "rotation-nudge", pointer=True)
    if result.error:
        return f"deferred nudge {leader.label} ({reason}; {result.error})"
    mark_nudged(leader.label)
    return f"queued nudge {leader.label} ({reason})"


def _rotate_exhausted(
    runner: Runner, leader: rotate_policy.Leader, opts: Rotation
) -> str:
    """Rotate a quota-exhausted desk onto another kind, writing a checkpoint if needed."""
    return oversee_host.rotate_exhausted(runner, leader, _rotate, opts.relaunch)


def _apply_one(
    runner: Runner,
    leader: rotate_policy.Leader,
    load: leader_load.LeaderLoad,
    opts: Rotation,
) -> str:
    if exhausted := _rotate_exhausted(runner, leader, opts):
        return exhausted
    if early := leader_resume.preempt(runner, leader, opts.resume):
        return early
    leader = oversee_workspace.mark_leaderless(runner, leader, opts.leaderless)
    state = _build_state(leader, load, force=opts.force)
    restored = oversee_target.lost_launch_flags(runner, leader, state)
    action = rotation_action(
        replace(state, flags_lost=bool(restored)), force=opts.force
    )
    if action == "nudge":
        return _nudge(leader, rotate_policy.nudge_reason(state, load.describe()))
    if action == "hold":
        return rotate_policy.held_line(leader, state, load.describe())
    if action == "rotate":
        line = _rotate(runner, leader, opts.relaunch)
        return f"{line}{restored}"
    pruned = (
        rotate_herdr.prune_stale_panes(runner, leader.ws_id, leader.ws_label)
        if leader.name
        else []
    )
    note = f"; pruned {len(pruned)} stale" if pruned else ""
    return f"skipped {leader.label} ({leader.status}{note})"


def run_rotation(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    opts: Rotation,
) -> list[str]:
    """Rotate eligible leaders, nudge large/4h ones, and hold ones with open work."""
    return _run(runner, configured, division, opts)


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
    if skipped := leader_load.paused_skip(div):
        return [skipped]
    if div is None and inbox_cutover.fenced(inbox_cutover.OVERSEE):
        return ["held oversee (Oversee inbox cutover)"]
    if not rotation_stop.wait_for_handoff(
        runner, div, request.pane_id, request.kind, request.model
    ):
        return []
    tag = div.tag if div is not None else None
    return _run(runner, configured, tag, Rotation(relaunch, handoff=request))


def _rotate_handoff(
    runner: Runner,
    leader: rotate_policy.Leader,
    request: HandoffRotation,
    relaunch: Relaunch,
) -> str:
    if hold := leader_resume.handoff_hold(
        runner, leader, request.pane_id, request.kind
    ):
        return hold
    return oversee_host.finish_handoff(runner, leader, _rotate, relaunch)


def _run(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    opts: Rotation,
) -> list[str]:
    lines: list[str] = []
    request = opts.handoff
    targets = (
        [(division, divisions.workspace_label(division))]
        if request is not None
        else rotate_labels(configured, division)
    )
    for div_arg, label in targets:
        agent = divisions.agent_name(div_arg)
        with divisions.file_lock(rotation_stop.leader_lock_path(agent)):
            ws_map = rotate_herdr.workspace_status_map(runner)
            agents = rotate_herdr.agent_rows(
                runner, pane_id=request.pane_id if request is not None else ""
            )
            if agents is None:
                continue
            leader = rotate_policy.find_leader(
                configured, agents, ws_map, div_arg, label
            )
            if leader is None:
                continue
            if skipped := leader_load.paused_skip(leader.div, leader.label):
                lines.append(skipped)
                continue
            if request is not None:
                lines.append(_rotate_handoff(runner, leader, request, opts.relaunch))
                continue
            ws_ids = {lbl: hit[0] for lbl, hit in ws_map.items()}
            load = leader_load.collect_load(leader.div, configured, agents, ws_ids)
            lines.append(_apply_one(runner, leader, load, opts))
    return lines
