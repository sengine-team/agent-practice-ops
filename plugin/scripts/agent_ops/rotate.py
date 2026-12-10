"""2h idle sleep/rotation and 4h/context-size nudging for standing overseers."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    context_usage,
    divisions,
    herdr_launch,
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

type Relaunch = Callable[[str | None, str, str], tuple[str, str]]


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
        lbl = f"{division}:ovr" if m is None else divisions.workspace_label(m)
        return [(division if m is None else m.tag, lbl)]
    rest = ((d.tag, divisions.workspace_label(d)) for d in configured.values())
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
    return RotationState(
        leader.status, age_s, nudged, ready, ctx, is_div, idle_s, load.busy
    )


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
    relaunch: Relaunch,
) -> str:
    state = _build_state(leader, load, force=force)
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
    relaunch: Relaunch,
) -> list[str]:
    """Sleep idle (>=2h) or rotate leaders, nudge large/4h ones, hold ones with open work."""
    return _run(runner, configured, division, _Rotation(relaunch, force=force))


def run_handoff_rotation(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    pane_id: str,
    relaunch: Relaunch,
) -> list[str]:
    """Wait for the stopping pane to settle, then rotate it if its handoff is ready."""
    div = divisions.find_division(division, configured) if division else None
    if division and div is None:
        return []
    if not _wait_for_handoff(runner, div, pane_id):
        return []
    tag = div.tag if div is not None else None
    return _run(runner, configured, tag, _Rotation(relaunch, handoff_pane=pane_id))


def _wait_for_handoff(
    runner: Runner, div: divisions.Division | None, pane_id: str
) -> bool:
    wait = [
        "agent",
        "wait",
        pane_id,
        "--until",
        "idle",
        "--until",
        "done",
        "--until",
        "blocked",
        "--timeout",
        "30000",
    ]
    agent, label = divisions.agent_name(div), divisions.workspace_label(div)
    while prompts.current_handoff_ready(agent, label, pane_id=pane_id):
        settled = runner(wait)
        if herdr_launch.error_code(settled) != "timeout":
            return settled.returncode == 0
    return False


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
        lock_path = divisions.state_path() / "locks" / f"oversee-{agent}"
        with divisions.file_lock(lock_path):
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
