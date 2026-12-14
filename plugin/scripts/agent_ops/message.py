from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops import divisions, wake
from agent_ops import message_walky as walky
from agent_ops.commands import make_runner
from agent_ops.herdr_panes import herdr_rows
from agent_ops.message_walky import is_oversee_name as is_oversee_name

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

type MessageKind = Literal["auto", "followup", "wake"]
type EffectiveKind = Literal["followup", "wake"]


@dataclass(frozen=True)
class MessageResult:
    ok: bool
    target: str
    kind: str
    route: str
    status: str
    retryable: bool
    detail: str
    address: str = ""
    wake_id: str = ""
    brief_id: str = ""
    refused_walkytalky: bool = False
    exit_code: int = 0

    def as_json(self) -> dict[str, object]:
        payload = asdict(self)
        del payload["exit_code"]
        return payload


@dataclass(frozen=True)
class DeliveryRequest:
    target: str
    subject: str
    body: str
    kind: MessageKind = "auto"
    collie: Runner | None = None
    herdr: Runner | None = None


@dataclass(frozen=True)
class FailureSpec:
    detail: str
    retryable: bool = False
    status: str = "refused"
    address: str = ""
    wake_id: str = ""
    refused_walkytalky: bool = False


@dataclass(frozen=True)
class FollowupJob:
    request: DeliveryRequest
    herdr: Runner
    walky_rows: Sequence[JsonObject]


def walky_inventory(collie: Runner | None) -> list[JsonObject]:
    if collie is not None:
        return walky.who_rows(collie)
    return walky.who_rows(walky.collie_runner()) if walky.collie_available() else []


def deliver(request: DeliveryRequest) -> MessageResult:
    from agent_ops import message_deliver, message_idle, message_receipt_parse

    cleaned = request.target.strip()
    effective: EffectiveKind = "wake" if request.kind == "wake" else "followup"
    herdr_run = make_runner("herdr") if request.herdr is None else request.herdr
    walky_rows = walky_inventory(request.collie)
    routed = DeliveryRequest(
        cleaned, request.subject, request.body, request.kind, request.collie, herdr_run
    )
    if is_oversee_target(cleaned, herdr_run, walky_rows):
        return message_deliver.deliver_oversee(routed, effective)
    if effective == "wake":
        return message_deliver.deliver_wake(routed)
    if message_receipt_parse.offload_herdr_machines():
        resolved = message_idle.resolve_herdr_target(cleaned, herdr_run)
        if resolved is not None and resolved[2]:
            return message_idle.deliver_idle(routed, resolved[1], resolved)
    return message_deliver.deliver_followup(FollowupJob(routed, herdr_run, walky_rows))


def text_field(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def ok_result(
    req: DeliveryRequest,
    route: str,
    status: str,
    detail: str,
    extra: tuple[str, str, str, bool] = ("", "", "", False),
) -> MessageResult:
    addr, wid, bid, refused = extra
    return MessageResult(
        True,
        req.target,
        req.kind,
        route,
        status,
        False,
        detail,
        addr,
        wid,
        bid,
        refused,
    )


def walky_send_target(tokens: Sequence[str]) -> str:
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--subject" and index + 1 < len(tokens):
            index += 2
        elif token.startswith("-"):
            index += 1
        else:
            return token
    return ""


def failure(target: str, kind: str, spec: FailureSpec) -> MessageResult:
    status = "retryable" if spec.retryable else spec.status
    return MessageResult(
        False,
        target,
        kind,
        "",
        status,
        spec.retryable,
        spec.detail,
        spec.address,
        spec.wake_id,
        refused_walkytalky=spec.refused_walkytalky,
        exit_code=1,
    )


def is_oversee_target(
    target: str, herdr: Runner, walky_rows: Sequence[JsonObject]
) -> bool:
    return (
        is_oversee_name(target)
        or any(
            is_oversee_name(text_field(row.get("name")))
            and target in {text_field(row.get("name")), text_field(row.get("pane_id"))}
            for row in herdr_rows(herdr, ["agent", "list"], "agents")
        )
        or any(
            walky.walky_is_oversee(row) and walky.match_rows([row], target)
            for row in walky_rows
        )
    )


def owed_pointer_desks() -> dict[str, str]:
    resolved = wake.pointer_queues()
    configured = divisions.load_divisions() if resolved else {}
    for queue, target in tuple(resolved.items()):
        div = divisions.find_desk(target, configured, agent_only=True)
        div = div or divisions.find_desk(target, configured)
        div = div or divisions.find_desk(queue.removeprefix("agent:"), configured)
        resolved[queue] = divisions.agent_name(div) if div is not None else target
    return resolved
