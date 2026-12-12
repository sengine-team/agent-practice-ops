from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops.commands import make_runner
from agent_ops.herdr_panes import herdr_rows
from agent_ops.message_walky import (
    collie_available,
    collie_runner,
    match_rows,
    walky_is_oversee,
    who_rows,
)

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


@dataclass(frozen=True)
class WalkyJob:
    request: DeliveryRequest
    rows: Sequence[JsonObject]
    herdr: Runner


def deliver(request: DeliveryRequest) -> MessageResult:
    from agent_ops import message_deliver

    cleaned = request.target.strip()
    effective: EffectiveKind = "wake" if request.kind == "wake" else "followup"
    herdr_run = make_runner("herdr") if request.herdr is None else request.herdr
    collie = collie_runner() if request.collie is None else request.collie
    walky_rows = (
        [] if request.collie is None and not collie_available() else who_rows(collie)
    )
    routed = DeliveryRequest(
        cleaned, request.subject, request.body, request.kind, request.collie, herdr_run
    )
    if _is_oversee_target(cleaned, herdr_run, walky_rows):
        return message_deliver.deliver_oversee(routed, effective)
    if effective == "wake":
        return message_deliver.deliver_wake(routed)
    return message_deliver.deliver_followup(FollowupJob(routed, herdr_run, walky_rows))


def text_field(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def ok_result(
    request: DeliveryRequest,
    route: str,
    status: str,
    detail: str,
    extra: tuple[str, str, str, bool] = ("", "", "", False),
) -> MessageResult:
    address, wake_id, brief_id, refused = extra
    return MessageResult(
        True,
        request.target,
        request.kind,
        route,
        status,
        False,
        detail,
        address,
        wake_id,
        brief_id,
        refused,
    )


def walky_send_target(tokens: Sequence[str]) -> str:
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--subject" and index + 1 < len(tokens):
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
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


def _is_oversee_target(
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
            walky_is_oversee(row) and match_rows([row], target) for row in walky_rows
        )
    )


def is_oversee_name(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered == "oversee" or lowered.startswith("oversee-")


def lookup_word(words: Sequence[str]) -> str | None:
    from pathlib import Path

    if len(words) < 2:
        return None
    name = Path(words[0]).name
    flags = {("command", "-v"), ("type", "-p"), ("type", "-P")}
    if name != "which" and (name, words[1]) not in flags:
        return None
    index = 1
    while index < len(words) and words[index].startswith("-"):
        index += 1
    return words[index] if index < len(words) else ""
