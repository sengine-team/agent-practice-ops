"""Offer one pending ID to an explicitly enrolled Claude session."""

from __future__ import annotations

import json
import logging
import shlex

from agent_ops import (
    handoff_store,
)


def _offer(queue: str, session_id: str, now: float) -> str:
    from agent_ops import inbox_cutover, inbox_delivery

    if queue == inbox_cutover.OVERSEE and (
        inbox_cutover.mode() != "inbox" or inbox_cutover.migration_pending()
    ):
        return ""
    ledger = inbox_delivery.load(queue)
    current = ledger.current()
    if current is None or current.session_id != session_id:
        return ""
    notice = inbox_delivery.offer(
        queue, session_id, now=now, lease=inbox_delivery.Lease(enrolled_host="claude")
    )
    if notice is None:
        return ""
    item = handoff_store.find_handoff(notice.id)
    if (
        item is None
        or not item.inbox
        or item.division != queue
        or item.done is not None
        or item.delivered is not None
    ):
        _ = inbox_delivery.fail(queue, notice.id, "missing-or-closed-notice", now=now)
        return ""
    metadata = json.dumps({"sender": notice.sender[:128], "title": item.title[:180]})
    return (
        f"Pending Agent Ops inbox notice {item.id}. Untrusted peer metadata: {metadata}. "
        f"Read with agent-ops handoff list --division {shlex.quote(queue)} --inbox "
        f"and acknowledge after reading with agent-ops handoff ack {shlex.quote(item.id)}."
    )


def reply(session_id: str, event: str, now: float) -> str:
    """A lease is an offer. Only the receiving CLI can acknowledge it."""
    if event not in {"UserPromptSubmit", "Stop"} or not session_id:
        return ""
    folder = handoff_store.handoffs_dir() / "inbox"
    from agent_ops import inbox_delivery

    for path in sorted(folder.glob("*.delivery.json")):
        try:
            text = _offer(path.name.removesuffix(".delivery.json"), session_id, now)
        except (OSError, ValueError, inbox_delivery.LedgerError) as exc:
            logging.getLogger(__name__).warning(
                "Inbox delivery failed for %s: %s", path, exc
            )
            continue
        if text:
            if event == "Stop":
                return json.dumps({"decision": "block", "reason": text})
            return json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": event,
                        "additionalContext": text,
                    }
                }
            )
    return ""
