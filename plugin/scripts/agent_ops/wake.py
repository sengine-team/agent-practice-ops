"""Durable, out-of-band agent messages.

This module is the sole automated-message safety gate.  It writes an inbox
record and never inspects or submits input to a Herdr pane.  Named agent inboxes
and wakes that request a pointer get a queue mark for ``message_pointer``.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Literal

from agent_ops import handoff_messages, handoffs, inbox_cutover, wake_inbox, wake_scan

STUCK_HANDOFF_SECONDS = wake_scan.STUCK_HANDOFF_SECONDS
PRIORITIES = handoffs.PRIORITIES
normalize_priority = handoffs.normalize_priority
priority_rank = handoffs.priority_rank
escalate_stale_messages = wake_scan.escalate_stale_messages
filter_new_notices = wake_inbox.filter_new_notices
notice_label = wake_inbox.notice_label
notified_batches = wake_inbox.notified_batches
notified_mark = wake_inbox.notified_mark
obsolete_decision_receipts = wake_scan.obsolete_decision_receipts
paused_divisions = handoffs.paused_divisions
prompt_with_watermark = wake_inbox.prompt_with_watermark
queue_pointer_hooks = wake_inbox.queue_pointer_hooks
record_notified = wake_inbox.record_notified
register_stale_check = wake_scan.register_stale_check
resolve_state_dir = wake_scan.resolve_state_dir
scan_stuck_handoffs = wake_scan.scan_stuck_handoffs
stale_message_findings = wake_scan.stale_message_findings
stale_message_lines = wake_scan.stale_message_lines
stuck_handoff_findings = wake_scan.stuck_handoff_findings
unread_batch = wake_inbox.unread_batch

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


def register_worker_sender(sender: WorkerSender) -> None:
    _worker_sender[:] = [sender]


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


def receipt_id(recipient: str, body: str, key: str) -> str:
    """Return a repeatable cross-queue-safe ID for one message intent."""
    identity = key.strip() or body.strip()
    digest = sha256(f"{recipient}\n{identity}".encode()).hexdigest()
    return f"h-message-{digest[:20]}"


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
    owed = options.pointer or recipient.startswith("agent:")
    if owed and recipient != inbox_cutover.OVERSEE and result.outcome == "queued":
        _ = pointer_mark(recipient, options.state_dir).write_text(target)
    return result


def _pointer_dir(state_dir: Path | None = None) -> Path:
    folder = handoffs.handoffs_dir(state_dir) / "pointers"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def pointer_mark(recipient: str, state_dir: Path | None = None) -> Path:
    """Return the file that marks ``recipient`` as owed one desk pointer."""
    return _pointer_dir(state_dir) / f"{recipient}.pointer"


HandoffInput = handoffs.HandoffInput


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


def pointer_queues() -> dict[str, str]:
    """Map each queue still owed one desk pointer to the desk's agent name."""
    marks = sorted(_pointer_dir().glob("*.pointer"))
    return {mark.stem: mark.read_text(encoding="utf-8").strip() for mark in marks}


def unread_notices(recipient: str) -> int:
    """Count the inbox notices ``recipient`` has not acknowledged."""
    items = handoffs.list_handoffs(recipient, inbox=True)
    return sum(1 for item in items if item.delivered is None)


def queue_priority(recipient: str) -> int:
    """Return the highest unread inbox priority rank for ``recipient``."""
    items = handoffs.list_handoffs(recipient, inbox=True)
    return priority_rank(items[0].priority if items else None)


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
        result = WakeResult("deferred", target, detail=str(error))
    except (OSError, ValueError) as error:
        result = WakeResult("failed", target, detail=str(error))
    else:
        result = (
            WakeResult("deferred", target, detail="message source changed")
            if item is None
            else WakeResult("queued", target, detail=item.id)
        )
    return result
