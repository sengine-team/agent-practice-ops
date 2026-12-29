"""Alert once when a desk stops being pointed at a notice it never took."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, wake

if TYPE_CHECKING:
    from collections.abc import Sequence


def _alert(queue: str, notices: Sequence[str]) -> bool:
    listed = ", ".join(notices)
    title = f"Inbox pointer stopped for {queue}"
    body = (
        f"Agent Ops stopped pointing the `{queue}` desk after 10 sends at: {listed}. "
        f"Run `agent-ops handoff list --division {queue} --inbox` and check the desk."
    )
    if queue == divisions.OVERSEE_DIVISION:
        # A muted General Staff cannot be told itself, so the owner is.
        brief = briefs.BriefInput(queue, title, body, "blocker", notify=False)
        _ = briefs.add_brief(brief)
        return True
    result = wake.wake_agent(
        divisions.OVERSEE_DIVISION,
        body,
        opts=wake.WakeOptions(key=f"send-ceiling:{queue}:{listed}", pointer=True),
    )
    queued = result.outcome == "queued"
    _ = wake.mark_oversee_owed(queued=queued)
    return queued


def raise_ceiling_alerts() -> None:
    """One alert per desk per pass, listing each newly capped notice."""
    with wake.alert_lock():
        for queue, notices in wake.muted_notices().items():
            with briefs.skipping_unreadable():
                if _alert(queue, notices):
                    wake.mark_alerted(queue, notices)
