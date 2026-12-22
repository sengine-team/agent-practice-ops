"""Prepare a quota-blocked desk for sleep without choosing a menu option."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import desk_close

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops import divisions
    from agent_ops.commands import Runner
    from agent_ops.desk_screen import Quota
    from agent_ops.rotate_policy import Leader

REASONS: dict[str, str] = {
    "menu": "Antigravity quota menu dismissed with Escape",
    "limit": "usage limit notice on screen",
}


def prepare(
    div: divisions.Division,
    leader: Leader,
    runner: Runner,
    quota: Quota,
    recheck: Callable[[], tuple[str, Quota]],
) -> str:
    """Dismiss a confirmed menu once, recheck the pane and ensure a handoff note."""
    if quota == "menu":
        sent = runner(["agent", "send-keys", leader.pane_id, "esc"])
        if sent.returncode != 0:
            return "could not dismiss quota menu with Escape"
    blocked, still = recheck()
    if blocked or still == "menu":
        return blocked or "quota menu did not clear to a safe screen"
    try:
        if not desk_close.handoff_ready(div, leader):
            desk_close.write_quota_handoff(div, leader, REASONS[quota])
    except OSError as exc:
        return f"could not write quota handoff: {exc}"
    blocked, still = recheck()
    return blocked or ("quota menu returned before close" if still == "menu" else "")
