from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import briefs, wake
from agent_ops.brief_records import BriefInput
from agent_ops.commands import make_runner
from agent_ops.message import (
    DeliveryRequest,
    FailureSpec,
    FollowupJob,
    WalkyJob,
    failure,
    ok_result,
    text_field,
)
from agent_ops.message_idle import deliver_idle, resolve_herdr_agent, resolved_name
from agent_ops.message_walky import (
    collie_available,
    collie_runner,
    match_rows,
    pane_from_address,
    row_address,
    row_name,
    send_walky,
    who_rows,
)
from agent_ops.wake import WakeOptions

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject
    from agent_ops.message import EffectiveKind, MessageResult


def deliver_wake(request: DeliveryRequest) -> MessageResult:
    herdr = request.herdr if request.herdr is not None else make_runner("herdr")
    recipient = _wake_recipient(request, herdr)
    if not recipient:
        spec = FailureSpec(f"unsafe message recipient {request.target!r}")
        return failure(request.target, request.kind, spec)
    wake_id, wake_error = _queue_wake(
        recipient, request.body, subject=request.subject, division=None
    )
    if wake_error:
        spec = FailureSpec(wake_error, wake_id=wake_id)
        return failure(request.target, request.kind, spec)
    return ok_result(
        request,
        "inbox",
        "queued",
        "queued durable inbox receipt",
        ("", wake_id, "", False),
    )


def deliver_oversee(
    request: DeliveryRequest, effective: EffectiveKind
) -> MessageResult:
    wake_id, wake_error = _queue_wake(
        "oversee", request.body, subject=request.subject, division="oversee"
    )
    if wake_error:
        spec = FailureSpec(wake_error, refused_walkytalky=True, wake_id=wake_id)
        return failure(request.target, request.kind, spec)
    if effective == "wake":
        return ok_result(
            request,
            "inbox",
            "queued",
            "queued oversee inbox receipt",
            ("", wake_id, "", True),
        )
    brief = briefs.add_brief(
        BriefInput("oversee", request.subject, request.body, severity="info")
    )
    detail = "refused WalkyTalky; filed oversee brief and inbox receipt"
    return ok_result(request, "brief", "queued", detail, ("", wake_id, brief.id, True))


def deliver_followup(job: FollowupJob) -> MessageResult:
    if job.request.collie is not None or collie_available():
        return _deliver_walky(WalkyJob(job.request, job.walky_rows, job.herdr))
    return deliver_idle(job.request, job.herdr)


def walky_matches(
    target: str, rows: Sequence[JsonObject], herdr: Runner
) -> list[JsonObject]:
    matches = match_rows(rows, target)
    if matches:
        return matches
    agent = resolve_herdr_agent(target, herdr)
    if agent is None:
        return []
    pane = text_field(agent.get("pane_id"))
    if not pane:
        return []
    return [
        row
        for row in rows
        if pane in {text_field(row.get("pane_id")), pane_from_address(row_address(row))}
    ]


def _deliver_walky(job: WalkyJob) -> MessageResult:
    request = job.request
    matches = walky_matches(request.target, job.rows, job.herdr)
    if len(matches) != 1:
        detail = (
            f"ambiguous WalkyTalky target {request.target!r}"
            if matches
            else f"no WalkyTalky target matched {request.target!r}"
        )
        return failure(request.target, request.kind, FailureSpec(detail))
    row = matches[0]
    address = row_address(row)
    if not address:
        spec = FailureSpec(f"WalkyTalky target {request.target!r} has no address")
        return failure(request.target, request.kind, spec)
    sent = send_walky(address, request.subject, request.body)
    if sent.returncode != 0:
        detail = (sent.stderr or sent.stdout).strip() or "collie walky send failed"
        if "run this inside a pane" in detail:
            return deliver_idle(request, job.herdr)
        spec = FailureSpec(detail, address=address)
        return failure(request.target, request.kind, spec)
    name = row_name(row) or request.target
    detail = f"sent WalkyTalky message to {name}"
    return ok_result(request, "walky", "sent", detail, (address, "", "", False))


def _wake_recipient(request: DeliveryRequest, herdr: Runner) -> str:
    target = request.target
    name = resolved_name(target, herdr)
    pane = pane_from_address(target)
    if not name and pane:
        name = resolved_name(pane, herdr)
    if not name:
        name = _walky_wake_name(request, herdr)
    if not name and (":" in target or "/" in target):
        return ""
    candidate = name or pane or target
    if candidate and all(c.isprintable() and c not in "/\\" for c in candidate):
        return candidate
    return ""


def _walky_wake_name(request: DeliveryRequest, herdr: Runner) -> str:
    collie = request.collie
    if collie is None:
        collie = collie_runner() if collie_available() else None
    if collie is None:
        return ""
    matches = match_rows(who_rows(collie), request.target)
    if len(matches) != 1:
        return ""
    name = row_name(matches[0])
    if name:
        return name
    pane = pane_from_address(row_address(matches[0]))
    return resolved_name(pane, herdr) if pane else ""


def _queue_wake(
    recipient: str, body: str, *, subject: str, division: str | None
) -> tuple[str, str]:
    opts = WakeOptions(key=f"message:{recipient}:{subject}")
    result = wake.wake_agent(recipient, body, division=division, opts=opts)
    if result.outcome == "queued":
        return result.detail, ""
    return "", result.detail or result.outcome
