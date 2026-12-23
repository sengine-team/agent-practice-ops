from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, message, message_idle, wake
from agent_ops import message_walky as walky
from agent_ops.commands import make_runner
from agent_ops.message_composer import send_followup
from agent_ops.message_delivery import flush_pointers
from agent_ops.message_pointer import summary
from agent_ops.wake import WakeOptions

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject
    from agent_ops.message import DeliveryRequest, MessageResult


def _err(req: DeliveryRequest, spec: message.FailureSpec) -> MessageResult:
    return message.failure(req.target, req.kind, spec)


def deliver_wake(request: DeliveryRequest) -> MessageResult:
    herdr = request.herdr if request.herdr is not None else make_runner("herdr")
    recipient = _wake_recipient(request, herdr)
    if not recipient:
        # An answering Herdr proves a retry has nobody to reach.
        answered = herdr(["agent", "list"]).returncode == 0
        refusal = message.FailureSpec(
            f"no desk or pane matches {request.target!r}",
            status=("refused", "target-gone")[answered],
        )
        return _err(request, refusal)
    wid, werr = _queue_wake(recipient, request)
    if werr:
        return _err(request, message.FailureSpec(werr, wake_id=wid))
    queue = wake.queue_for(recipient)
    typed = flush_pointers(queue, herdr, hold_paused=request.hold)
    notes = ["queued durable inbox receipt", *map(summary, typed)]
    notes += _limit_note(wake.queue_for(recipient), wid)
    detail = "; ".join(notes)
    return message.ok_result(request, "inbox", "queued", detail, ("", wid, "", False))


def deliver_oversee(request: DeliveryRequest) -> MessageResult:
    body = (
        f"{message.tagged_subject(request.subject, request.priority)}\n\n{request.body}"
    )
    wid, werr = _queue_wake(
        "oversee",
        request,
        body=body,
        division="oversee",
    )
    if werr:
        return _err(
            request, message.FailureSpec(werr, refused_walkytalky=True, wake_id=wid)
        )
    note = (
        "queued oversee inbox receipt"
        if request.kind == "wake"
        else "refused WalkyTalky; queued oversee inbox receipt"
    )
    note = "; ".join((note, *_limit_note("oversee", wid)))
    return message.ok_result(request, "inbox", "queued", note, ("", wid, "", True))


def _limit_note(queue: str, notice: str) -> list[str]:
    return [message.LIMIT_NOTE] if notice in wake.capped_notices(queue) else []


def deliver_followup(job: message.FollowupJob) -> MessageResult:
    if job.request.collie is not None or walky.collie_available():
        return _deliver_walky(job)
    return message_idle.deliver_idle(job.request, job.herdr)


def walky_matches(
    target: str, rows: Sequence[JsonObject], herdr: Runner
) -> list[JsonObject]:
    matches = walky.match_rows(rows, target)
    if matches:
        return matches
    agent = message_idle.resolve_herdr_agent(target, herdr)
    if agent is None:
        return []
    pane = message.text_field(agent.get("pane_id"))
    if not pane:
        return []
    return [
        row
        for row in rows
        if pane
        in {
            message.text_field(row.get("pane_id")),
            walky.pane_from_address(walky.row_address(row)),
        }
    ]


def _deliver_walky(job: message.FollowupJob) -> MessageResult:
    req = job.request
    matches = walky_matches(req.target, job.walky_rows, job.herdr)
    if len(matches) != 1:
        reason = (
            "ambiguous WalkyTalky target" if matches else "no WalkyTalky target matched"
        )
        return _err(req, message.FailureSpec(f"{reason} {req.target!r}"))
    row = matches[0]
    addr = walky.row_address(row)
    if not addr:
        return _err(
            req, message.FailureSpec(f"WalkyTalky target {req.target!r} has no address")
        )
    sent = send_followup(job, addr)
    if sent.returncode != 0:
        detail = (sent.stderr or sent.stdout).strip() or "collie walky send failed"
        if "run this inside a pane" in detail:
            return message_idle.deliver_idle(req, job.herdr)
        return _err(req, message.FailureSpec(detail, address=addr))
    name = walky.row_name(row) or req.target
    return message.ok_result(
        req,
        "walky",
        "sent",
        f"sent WalkyTalky message to {name}",
        (addr, "", "", False),
    )


def _wake_recipient(request: DeliveryRequest, herdr: Runner) -> str:
    target = request.target
    name = message_idle.resolved_name(target, herdr)
    pane = walky.pane_from_address(target)
    if not name and pane:
        name = message_idle.resolved_name(pane, herdr)
    name = name or _walky_wake_name(request, herdr)
    if not name and (":" in target or "/" in target):
        desk = divisions.find_desk(target, divisions.load_divisions())
        return divisions.agent_name(desk) if desk else ""
    cand = name or pane or target
    return (
        cand if cand and all(c.isprintable() and c not in "/\\" for c in cand) else ""
    )


def _walky_wake_name(request: DeliveryRequest, herdr: Runner) -> str:
    matches = walky.match_rows(message.walky_inventory(request.collie), request.target)
    if len(matches) != 1:
        return ""
    if name := walky.row_name(matches[0]):
        return name
    pane = walky.pane_from_address(walky.row_address(matches[0]))
    return message_idle.resolved_name(pane, herdr) if pane else ""


def _queue_wake(
    recipient: str,
    request: DeliveryRequest,
    *,
    body: str | None = None,
    division: str | None = None,
) -> tuple[str, str]:
    opts = WakeOptions(
        key=f"message:{recipient}:{request.subject}",
        pointer=True,
        priority=request.priority,
        realert=request.kind == "wake",
    )
    res = wake.wake_agent(
        recipient, request.body if body is None else body, division=division, opts=opts
    )
    return (
        (res.detail, "") if res.outcome == "queued" else ("", res.detail or res.outcome)
    )
