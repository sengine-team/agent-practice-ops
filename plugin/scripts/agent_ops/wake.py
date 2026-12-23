"""Durable, out-of-band agent messages.

This module is the sole automated-message safety gate.  It writes an inbox
record and never inspects or submits input to a Herdr pane.  Named agent inboxes
and wakes that request a pointer get a queue mark for ``message_pointer``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops import handoff_messages, handoffs, inbox_cutover
from agent_ops import wake_inbox as _wi
from agent_ops import wake_notified as _wn
from agent_ops import wake_pending as _wp
from agent_ops import wake_scan as _ws
from agent_ops import wake_sends as _wc

STUCK_HANDOFF_SECONDS = _ws.STUCK_HANDOFF_SECONDS
PRIORITIES, paused_divisions = handoffs.PRIORITIES, handoffs.paused_divisions
TIMED_NOTICES = handoffs.TIMED_NOTICES
normalize_priority, priority_rank = handoffs.normalize_priority, handoffs.priority_rank
escalate_stale_messages = _ws.escalate_stale_messages
register_stale_check = _ws.register_stale_check
obsolete_decision_receipts = _ws.obsolete_decision_receipts
resolve_state_dir, scan_stuck_handoffs = _ws.resolve_state_dir, _ws.scan_stuck_handoffs
stale_message_findings = _ws.stale_message_findings
stale_message_lines = _ws.stale_message_lines
stuck_handoff_findings = _ws.stuck_handoff_findings
is_garden_escalation = _ws.is_garden_escalation
arm_pointer, notice_label = _wi.arm_pointer, _wi.notice_label
unread_batch, queue_pointer_hooks = _wi.unread_batch, _wi.queue_pointer_hooks
queue_priority = _wi.queue_priority
counted_send, muted_notices = _wc.counted_send, _wc.muted_notices
mark_alerted, alert_lock = _wc.mark_alerted, _wc.alert_lock
capped_notices = _wc.capped
filter_new_notices = _wi.filter_new_notices
notified_batches, record_notified = _wn.notified_batches, _wn.record_notified
receipt_id, keyed_receipt_id = _wp.receipt_id, _wp.keyed_receipt_id
notified_mark, pointer_queues = _wn.notified_mark, _wn.pointer_queues
pointer_lock, pointer_mark = _wn.pointer_lock, _wn.pointer_mark
pointer_request, paused_holds = _wn.pointer_request, _wn.paused_holds
prompt_with_watermark = _wn.prompt_with_watermark
forget_notified, keep_mark = _wn.forget_notified, _wn.keep_mark

type WakeOutcome = Literal[
    "queued", "prompted", "started", "deferred", "blocked", "sleeping", "failed"
]

type HandoffPriority = handoffs.HandoffPriority
type SourceState = handoff_messages.SourceState

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

type WorkerSender = Callable[[str, str, str, WakeOptions], WakeResult]
_worker_sender: list[WorkerSender] = []
_pointer_flusher: list[object] = []


def register_worker_sender(sender: WorkerSender) -> None:
    _worker_sender[:] = [sender]


def register_pointer_flusher(flusher: object) -> None:
    _pointer_flusher[:] = [flusher]


def flush_pointer(queue: str, herdr: object = None, *, realert: str = "") -> bool:
    flusher = _pointer_flusher[0] if _pointer_flusher else None
    return callable(flusher) and flusher(queue, herdr, realert) is True


def send_worker_message(
    target: str, subject: str, body: str, opts: WakeOptions | None = None
) -> WakeResult:
    options = WakeOptions() if opts is None else opts
    if not _worker_sender:
        return WakeResult("failed", target, detail="worker sender unregistered")
    return _worker_sender[0](target, subject, body, options)


@dataclass(frozen=True)
class WakeOptions:
    """Deduplication and source-recipient details for one queued message."""

    key: str = ""
    source_id: str = ""
    source_state: SourceState = "queued"
    source_generation: int | None = None
    source_runs: tuple[str, ...] = ()
    now: float | None = None
    state_dir: Path | None = None
    pointer: bool = False
    herdr: object = None
    priority: handoffs.HandoffPriority | None = None
    realert: bool = False
    sender: str = "agent-ops"
    provenance: str = "wake_agent"


@dataclass(frozen=True)
class WakeResult:
    """Outcome of one state-gated wake attempt."""

    outcome: WakeOutcome
    agent: str
    status: str = ""
    detail: str = ""

    @property
    def error(self) -> str:
        """Return a concise failure indicator for callers that only need success."""
        return "" if self.outcome == "queued" else self.detail or self.outcome


def queue_for(target_agent: str, division: str | None = None) -> str:
    """Choose the canonical inbox queue that owns a message recipient."""
    if division and division.strip():
        return handoffs.canonical_division(division.strip(), allow_desk=True)
    if target_agent == inbox_cutover.OVERSEE or target_agent.startswith("oversee-"):
        return inbox_cutover.OVERSEE
    return handoffs.canonical_division(f"agent:{target_agent.strip()}", allow_desk=True)


def _safe_recipient(recipient: str) -> bool:
    """Accept one printable queue key that remains inside the inbox folder."""
    return bool(recipient) and all(
        character.isprintable() and character not in "/\\" for character in recipient
    )


def wake_agent(
    target_agent: str,
    body: str,
    *,
    division: str | None = None,
    opts: WakeOptions | None = None,
) -> WakeResult:
    """Queue one deduplicated message without touching a live agent pane."""
    options = WakeOptions() if opts is None else opts
    target = target_agent.strip()
    recipient = queue_for(target, division)
    if not _safe_recipient(target):
        result = WakeResult("failed", target_agent, detail="unsafe message recipient")
    elif (
        inbox_cutover.fenced(target, division=recipient, state_dir=options.state_dir)
        and inbox_cutover.mode() != "inbox"
    ):
        result = WakeResult("deferred", target_agent, detail="Oversee inbox cutover")
    else:
        result = _queue_message(target, recipient, body, options)
    return result


HandoffInput = handoffs.HandoffInput
supersede_handoffs = handoffs.supersede_handoffs
revert_supersession = handoffs.revert_supersession
supersessions_path = handoffs.supersessions_path


def queue_handoff(
    item: HandoffInput,
    *,
    now: float | None = None,
    receipt: str = "",
) -> handoffs.Handoff:
    """Queue a division handoff for scheduled inbox delivery."""
    return handoffs.add_handoff(item, now=now, receipt=receipt)


def has_notice(recipient: str, body: str, key: str) -> bool:
    """Return whether an inbox notice with this intent key already exists."""
    return handoffs.find_handoff(receipt_id(recipient, body, key)) is not None


def mark_oversee_owed(
    *, queued: bool = True, wake: bool = True, state_dir: Path | None = None
) -> bool:
    """Mark Oversee owed an inbox pointer when queued, waking, and unfenced."""
    if not (queued and wake):
        return False
    mark = pointer_mark(inbox_cutover.OVERSEE, state_dir).with_suffix(".oversee-owed")
    return handoffs.mark_oversee_owed(mark, "wake", state_dir=state_dir)


def unread_notices(recipient: str) -> int:
    """Count the inbox notices ``recipient`` has not acknowledged."""
    items = handoffs.list_handoffs(recipient, inbox=True)
    return sum(1 for item in items if item.delivered is None)


def pass_order(recipient: str) -> tuple[bool, float, int]:
    """Urgent desks first; then untried, then longest since tried, so none starves."""
    state = pointer_mark(recipient).with_suffix(".typing")
    tried = state.stat().st_mtime if state.exists() else 0.0
    rank = queue_priority(recipient)
    return rank != priority_rank("urgent"), tried, rank


def _queue_message(
    target: str, recipient: str, body: str, options: WakeOptions
) -> WakeResult:
    if not _safe_recipient(recipient):
        return WakeResult("failed", target, detail="unsafe inbox recipient")
    receipt = receipt_id(recipient, body, options.key)
    message = handoffs.HandoffInput(
        division=recipient,
        title=f"Message for {target}",
        message=body,
        inbox=True,
        priority=options.priority,
    )
    try:
        item = (
            handoff_messages.add_source_message(
                message,
                handoff_messages.SourceMessage(
                    handoff_id=options.source_id,
                    state=options.source_state,
                    generation=options.source_generation,
                    runs=options.source_runs,
                    now=options.now,
                    receipt=receipt,
                    state_dir=options.state_dir,
                ),
            )
            if options.source_id
            else handoffs.add_handoff(
                message,
                now=options.now,
                receipt=receipt,
                state_dir=options.state_dir,
            )
        )
    except inbox_cutover.InboxFencedError as error:
        return WakeResult("deferred", target, detail=str(error))
    except (OSError, ValueError) as error:
        return WakeResult("failed", target, detail=str(error))
    if item is None:
        return WakeResult("deferred", target, detail="message source changed")
    return _track_queue(target, recipient, item, receipt, options)


def _track_queue(
    target: str,
    recipient: str,
    item: handoffs.Handoff,
    receipt: str,
    options: WakeOptions,
) -> WakeResult:
    from agent_ops import inbox_delivery

    try:
        if inbox_delivery.track_notice(
            item,
            inbox_delivery.Origin(options.sender, options.provenance, receipt),
            state_dir=options.state_dir,
        ):
            return WakeResult("queued", target, detail=item.id)
    except (inbox_delivery.LedgerError, OSError, ValueError) as error:
        return WakeResult("deferred", target, detail=str(error))
    if recipient != inbox_cutover.OVERSEE and (
        options.pointer or recipient.startswith("agent:")
    ):
        _ = arm_pointer(
            recipient,
            target,
            (item,),
            state_dir=options.state_dir,
            realert=item.id if options.realert else "",
        )
    return WakeResult("queued", target, detail=item.id)
