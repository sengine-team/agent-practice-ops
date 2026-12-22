"""Alert once when a desk stops being pointed at a notice it never took."""

from __future__ import annotations

from agent_ops import briefs, divisions, wake


def _alert(queue: str, notice: str) -> bool:
    title = f"Inbox pointer stopped for {queue}"
    body = (
        f"Agent Ops stopped pointing the `{queue}` desk at notice {notice} after "
        f"10 sends. Run `agent-ops handoff list --division {queue} --inbox` and "
        "check the desk."
    )
    if queue == divisions.OVERSEE_DIVISION:
        # A muted General Staff cannot be told itself, so the owner is.
        brief = briefs.BriefInput(queue, title, body, "blocker", notify=False)
        _ = briefs.add_brief(brief)
        return True
    result = wake.wake_agent(
        divisions.OVERSEE_DIVISION,
        body,
        opts=wake.WakeOptions(key=f"send-ceiling:{queue}:{notice}", pointer=True),
    )
    queued = result.outcome == "queued"
    _ = wake.mark_oversee_owed(queued=queued)
    return queued


def raise_ceiling_alerts() -> None:
    for queue, notice in wake.muted_notices():
        if _alert(queue, notice):
            wake.mark_alerted(queue, notice)
