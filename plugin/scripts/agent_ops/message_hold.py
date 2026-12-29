"""Hold what must not be typed now.

That is ordinary work owed to a paused division's desk, and a notice whose earlier
prompt may already have arrived.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from agent_ops import divisions, wake
from agent_ops import message as _msg
from agent_ops import message_pointer as pointer
from agent_ops import message_receipts as receipts
from agent_ops.herdr_launch import prompt_agent, prompt_refused

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject
    from agent_ops.message import DeliveryRequest, MessageResult
    from agent_ops.message_pointer import Desks, HerdrRun, PointerResult


class Notice(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def division(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def message(self) -> str: ...


def keep_for(
    queue: str, desk: str, notices: tuple[str, ...]
) -> Callable[[Notice], bool] | None:
    """Which notices may be typed now, or None when nothing is held back.

    ``notices`` are the texts or IDs a paused desk still gets, beside what
    ``agent-ops message`` queued; empty means nothing is held.
    """
    if not notices:
        return None
    known = divisions.load_divisions()
    found = divisions.find_desk(desk, known) or divisions.find_desk(
        queue.removeprefix("agent:"), known
    )
    if found is None or found.name not in wake.paused_divisions():
        return None
    subjects = {receipt.subject for receipt in receipts.list_receipts()}

    def keep(item: Notice) -> bool:
        # The ID of a sent message hashes its recipient and subject.
        recipient = item.title.removeprefix("Message for ")
        sent = (f"message:{recipient}:{subject}" for subject in subjects)
        return not {item.message, item.id}.isdisjoint(notices) or any(
            wake.receipt_id(item.division, "", key) == item.id for key in sent
        )

    return keep


def flush[R: HerdrRun](
    desks: Desks[R], queue: str, keep: Callable[[Notice], bool] | None
) -> list[PointerResult]:
    """Flush ``queue``, leaving its mark while unread work is held back."""
    # Tells Garden that the mark waits only for ``resume``. Garden may read at any
    # time, so it is replaced or removed once, after the pass knows the answer.
    only_held = desks.mark(queue).with_suffix(".held")
    try:
        return _pass(desks, queue, keep, only_held)
    except BaseException:
        # A leftover file would hide a stuck allowed notice from Garden.
        only_held.unlink(missing_ok=True)
        raise


def _pass[R: HerdrRun](
    desks: Desks[R],
    queue: str,
    keep: Callable[[Notice], bool] | None,
    only_held: Path,
) -> list[PointerResult]:
    if keep is None:
        results = pointer.flush(desks, queue)
        only_held.unlink(missing_ok=True)
        return results
    # A kill mid-send leaves a watermark that would hide an allowed notice.
    pointer.release(desks.mark(queue), queue, desks.forget)
    if not set(wake.unread_batch(queue)[0]) - set(desks.unread(queue)[0]):
        results = pointer.flush(desks, queue)
        only_held.unlink(missing_ok=True)
        return results
    results = []
    if desks.unread(queue)[0]:
        mark = desks.mark(queue)
        target, realert = wake.pointer_request(mark)
        results = pointer.flush(desks, queue)
        # A re-alert is spent once typed; restoring it would type it every pass.
        spent = any(r.typed and realert in r.notified for r in results)
        kept = f"{target}\n{realert}" if realert and not spent else target
        wake.keep_mark(mark, kept or queue)
    if desks.unread(queue)[0]:
        only_held.unlink(missing_ok=True)
    else:
        name = queue.removeprefix("agent:")
        found = divisions.find_desk(name, divisions.load_divisions())
        divisions.atomic_write(only_held, found.name if found else queue)
    return results


def uncertain(req: DeliveryRequest, detail: str) -> MessageResult:
    """The prompt may have arrived, so this notice is never typed again."""
    spec = _msg.FailureSpec(detail, status="uncertain")
    return _msg.failure(req.target, req.kind, spec)


def prompt_failure(req: DeliveryRequest, error: str) -> MessageResult:
    if prompt_refused(error):
        return _retry(req, error)
    return uncertain(req, f"arrival uncertain, not resent; check the pane: {error}")


def check(
    req: DeliveryRequest,
    resolved: tuple[JsonObject, Runner, str] | MessageResult | None,
    detail: str,
) -> MessageResult:
    """Look for an earlier uncertain prompt; only finding it settles the receipt."""
    if isinstance(resolved, tuple):
        agent, herdr, _machine = resolved
        name = _msg.text_field(agent.get("name")) or req.target
        source = ["--source", "recent", "--lines", "1000"]
        seen = herdr(["agent", "read", name, *source])
        if seen.returncode == 0 and _shows(seen.stdout, req):
            note = f"{name} shows the earlier prompt; not resent"
            return _msg.ok_result(req, "arrival-check", "sent", note)
    elif resolved is not None and resolved.status == "target-gone":
        return resolved
    return uncertain(req, detail)


def _shows(screen: str, req: DeliveryRequest) -> bool:
    """Queued or submitted counts; text still sitting in the composer does not.

    History is searched for the notice's own marker, so other text never matches.
    """
    queued = pointer.claude_queued(screen) and pointer.claude_queued(
        screen, payload(req)
    )
    return queued or pointer.history_count(screen, req.marker) > 0


def payload(req: DeliveryRequest) -> str:
    """The text typed into the pane."""
    subject = _msg.tagged_subject(req.subject, req.priority)
    return f"{subject}\n\n{req.body}{req.marker}"


def _retry(req: DeliveryRequest, detail: str) -> MessageResult:
    spec = _msg.FailureSpec(detail, retryable=True, status="retryable")
    return _msg.failure(req.target, req.kind, spec)


def force_prompt(
    req: DeliveryRequest, resolved: tuple[JsonObject, Runner, str] | None, held: bool
) -> MessageResult:
    if resolved is None:
        return _msg.failure(
            req.target,
            req.kind,
            _msg.FailureSpec(f"no Herdr agent matched {req.target!r}"),
        )
    agent, herdr, _machine = resolved
    name = _msg.text_field(agent.get("name")) or req.target
    text = payload(req)
    read = ["agent", "read", name, "--source", "visible"]
    seen = herdr(read) if held else None
    if seen is not None and not pointer.force_observed(seen, text, retry=True):
        return _retry(req, "composer unread")
    if seen is None or not pointer.claude_queued(seen.stdout, text):
        req.before_prompt()
        if error := prompt_agent(herdr, name, text):
            return prompt_failure(req, error)
        screen = herdr(read)
        if screen.returncode != 0:
            return uncertain(req, f"arrival uncertain, not resent; {name} unreadable")
        if not pointer.force_observed(screen, text):
            return _retry(req, f"{name} still shows the unsent prompt")
    return _msg.ok_result(req, "force-prompt", "sent", f"force-prompted pane {name}")
