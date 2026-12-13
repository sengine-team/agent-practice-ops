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
from agent_ops.message_delivery import flush_pointers
from agent_ops.message_idle import (
    deliver_idle,
    resolve_herdr_agent,
    resolved_name,
)
from agent_ops.message_pointer import summary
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


def _err(req: DeliveryRequest, spec: FailureSpec) -> MessageResult:
    return failure(req.target, req.kind, spec)


def deliver_wake(request: DeliveryRequest) -> MessageResult:
    herdr = request.herdr if request.herdr is not None else make_runner("herdr")
    recipient = _wake_recipient(request, herdr)
    if not recipient:
        return _err(
            request, FailureSpec(f"unsafe message recipient {request.target!r}")
        )
    wid, werr = _queue_wake(
        recipient, request.body, subject=request.subject, division=None
    )
    if werr:
        return _err(request, FailureSpec(werr, wake_id=wid))
    typed = flush_pointers(f"agent:{recipient}", herdr)
    notes = ["queued durable inbox receipt", *map(summary, typed)]
    detail = "; ".join(notes)
    return ok_result(request, "inbox", "queued", detail, ("", wid, "", False))


def deliver_oversee(
    request: DeliveryRequest, effective: EffectiveKind
) -> MessageResult:
    wid, werr = _queue_wake(
        "oversee", request.body, subject=request.subject, division="oversee"
    )
    if werr:
        return _err(request, FailureSpec(werr, refused_walkytalky=True, wake_id=wid))
    if effective == "wake":
        return ok_result(
            request,
            "inbox",
            "queued",
            "queued oversee inbox receipt",
            ("", wid, "", True),
        )
    msg = BriefInput("oversee", request.subject, request.body, severity="info")
    brief = briefs.add_brief(msg)
    note = "refused WalkyTalky; filed oversee brief and inbox receipt"
    return ok_result(request, "brief", "queued", note, ("", wid, brief.id, True))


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
    req = job.request
    matches = walky_matches(req.target, job.rows, job.herdr)
    if len(matches) != 1:
        why = "ambiguous" if matches else "no"
        return _err(
            req,
            FailureSpec(
                f"{why} WalkyTalky target matched {req.target!r}"
                if not matches
                else f"ambiguous WalkyTalky target {req.target!r}"
            ),
        )
    row = matches[0]
    addr = row_address(row)
    if not addr:
        return _err(
            req, FailureSpec(f"WalkyTalky target {req.target!r} has no address")
        )
    sent = send_walky(addr, req.subject, req.body)
    if sent.returncode != 0:
        detail = (sent.stderr or sent.stdout).strip() or "collie walky send failed"
        if "run this inside a pane" in detail:
            return deliver_idle(req, job.herdr)
        return _err(req, FailureSpec(detail, address=addr))
    name = row_name(row) or req.target
    return ok_result(
        req,
        "walky",
        "sent",
        f"sent WalkyTalky message to {name}",
        (addr, "", "", False),
    )


def _wake_recipient(request: DeliveryRequest, herdr: Runner) -> str:
    target = request.target
    name = resolved_name(target, herdr)
    pane = pane_from_address(target)
    if not name and pane:
        name = resolved_name(pane, herdr)
    name = name or _walky_wake_name(request, herdr)
    if not name and (":" in target or "/" in target):
        return ""
    cand = name or pane or target
    return (
        cand if cand and all(c.isprintable() and c not in "/\\" for c in cand) else ""
    )


def _walky_wake_name(request: DeliveryRequest, herdr: Runner) -> str:
    collie = request.collie or (collie_runner() if collie_available() else None)
    matches = match_rows(who_rows(collie), request.target) if collie is not None else []
    if len(matches) != 1:
        return ""
    if name := row_name(matches[0]):
        return name
    pane = pane_from_address(row_address(matches[0]))
    return resolved_name(pane, herdr) if pane else ""


def _queue_wake(
    recipient: str, body: str, *, subject: str, division: str | None
) -> tuple[str, str]:
    opts = WakeOptions(key=f"message:{recipient}:{subject}", pointer=True)
    res = wake.wake_agent(recipient, body, division=division, opts=opts)
    return (
        (res.detail, "") if res.outcome == "queued" else ("", res.detail or res.outcome)
    )
