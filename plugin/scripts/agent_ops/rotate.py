"""2h idle sleep/rotation and 4h/context-size nudging for standing overseers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import context_usage, divisions, prompt_snapshot, prompts, rotate_herdr

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner

IDLE_ROTATE_SECONDS = 2 * 3600
HARD_NUDGE_SECONDS = 4 * 3600
CONTEXT_NUDGE_TOKENS = 150_000
_ROTATABLE: frozenset[str] = frozenset({"idle", "done"})
_FORCE_ROTATABLE: frozenset[str] = frozenset({"idle", "done", "blocked", "unknown"})

default_cwd = prompt_snapshot.default_cwd
record_session_start = prompt_snapshot.record_session_start
session_info = prompt_snapshot.session_info
mark_nudged = prompt_snapshot.mark_nudged


@dataclass(frozen=True)
class RotationState:
    """Observed state for deciding rotate, sleep, nudge, or skip."""

    status: str
    age_s: float | None
    nudged: bool
    handoff_ready: bool = False
    context_tokens: int = 0
    is_division: bool = False


def _idle_action(state: RotationState) -> str:
    if state.handoff_ready:
        return "rotate"
    if state.age_s is None or state.age_s >= IDLE_ROTATE_SECONDS:
        return "sleep" if state.is_division else "rotate"
    if state.context_tokens >= CONTEXT_NUDGE_TOKENS and not state.nudged:
        return "nudge"
    return "skip"


def rotation_action(state: RotationState, *, force: bool = False) -> str:
    """Decide ``rotate``, ``sleep``, ``nudge``, or ``skip`` for one overseer."""
    if force:
        return "rotate" if state.status in _FORCE_ROTATABLE else "skip"
    if state.status in _ROTATABLE:
        return _idle_action(state)
    over_age = state.age_s is not None and state.age_s >= HARD_NUDGE_SECONDS
    over_ctx = state.context_tokens >= CONTEXT_NUDGE_TOKENS
    if state.status == "working" and not state.nudged and (over_age or over_ctx):
        return "nudge"
    return "skip"


def rotate_labels(
    configured: Mapping[str, divisions.Division], division: str | None = None
) -> list[tuple[str | None, str]]:
    """Return ``[(division_arg, workspace_label), ...]`` in rotation order."""
    if division:
        matched = divisions.find_division(division, configured)
        if matched is None:
            return [(division, f"{division}:ovr")]
        return [(matched.short, divisions.workspace_label(matched))]
    items: list[tuple[str | None, str]] = [(None, "oversee")]
    items.extend((d.short, divisions.workspace_label(d)) for d in configured.values())
    return items


def _build_state(
    div_arg: str | None, div_key: str, label: str, status: str, *, force: bool
) -> tuple[str, RotationState]:
    agent_name = divisions.agent_name(div_arg)
    age_s, nudged = session_info(label)
    if age_s is None and label.endswith(":ovr"):
        age_s, nudged = session_info(f"ovr:{label[:-4]}")
    ready = prompts.handoff_path(agent_name).is_file()
    ctx = 0 if force or nudged or ready else context_usage.read_context_tokens(div_key)
    state = RotationState(
        status, age_s, nudged, ready, ctx, is_division=div_arg is not None
    )
    return agent_name, state


def _apply_one(
    runner: Runner,
    item: tuple[str | None, str, str, str, str],
    *,
    force: bool,
    relaunch: Callable[[str | None, str], tuple[str, str]],
) -> str:
    div_arg, div_key, label, ws_id, status = item
    agent_name, state = _build_state(div_arg, div_key, label, status, force=force)
    lock_path = divisions.state_path() / "locks" / f"oversee-{agent_name}"
    with divisions.file_lock(lock_path):
        action = rotation_action(state, force=force)
        if action == "nudge":
            _ = rotate_herdr.prune_stale_panes(runner, ws_id, label)
            lim, cur = CONTEXT_NUDGE_TOKENS // 1000, state.context_tokens // 1000
            reason = (
                f"Context usage >= {lim}k tokens ({cur}k)"
                if state.context_tokens >= CONTEXT_NUDGE_TOKENS
                else "Session age >= 4h"
            )
            msg = prompts.handoff_nudge_text(agent_name, reason=reason)
            _ = runner(["agent", "prompt", agent_name, msg])
            mark_nudged(label)
            return f"nudged {label} ({reason})"
        if action == "sleep":
            pane = rotate_herdr.sleep_workspace(runner, ws_id, label, default_cwd(None))
            return f"slept {label} ({pane or ws_id})"
        if action != "rotate":
            pruned = rotate_herdr.prune_stale_panes(runner, ws_id, label)
            note = f"; pruned {len(pruned)} stale" if pruned else ""
            return f"skipped {label} ({status}{note})"
        old_panes = rotate_herdr.list_workspace_panes(runner, ws_id)
        try:
            chosen_kind, new_pane = relaunch(div_arg, ws_id)
        except RuntimeError as exc:
            return f"failed {label}: {exc}"
        if new_pane:
            rotate_herdr.close_panes(runner, [p for p in old_panes if p != new_pane])
        return f"rotated {label} -> {chosen_kind} ({new_pane})"


def run_rotation(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    *,
    force: bool,
    relaunch: Callable[[str | None, str], tuple[str, str]],
) -> list[str]:
    """Sleep idle divisions (>=2h), rotate oversee/handoffs, and nudge large/4h sessions."""
    ws_map = rotate_herdr.workspace_status_map(runner)
    lines: list[str] = []
    for div_arg, label in rotate_labels(configured, division):
        legacy = f"ovr:{label[:-4]}" if label.endswith(":ovr") else ""
        hit = ws_map.get(label) or (ws_map.get(legacy) if legacy else None)
        if hit is None:
            continue
        matched = divisions.find_division(div_arg, configured) if div_arg else None
        div_key = matched.name if matched is not None else "oversee"
        item = (div_arg, div_key, label, hit[0], hit[1])
        lines.append(_apply_one(runner, item, force=force, relaunch=relaunch))
    return lines
