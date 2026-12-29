from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Literal

from agent_ops import divisions, wake
from agent_ops import message_walky as walky
from agent_ops.commands import make_runner
from agent_ops.herdr_panes import herdr_rows
from agent_ops.message_walky import is_oversee_name as is_oversee_name

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

type MessageKind = Literal["auto", "followup", "wake"]
type EffectiveKind = Literal["followup", "wake"]
type MessagePriority = wake.HandoffPriority
PRIORITIES = wake.PRIORITIES
normalize_priority = wake.normalize_priority
priority_rank = wake.priority_rank


def tagged_subject(subject: str, priority: str) -> str:
    if priority not in ("urgent", "high"):
        return subject
    tag = f"[{priority.upper()}]"
    return subject if subject.startswith(tag) else f"{tag} {subject}"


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


def _no_record() -> None:
    """A request with no receipt records nothing before it types."""


@dataclass(frozen=True)
class DeliveryRequest:
    target: str
    subject: str
    body: str
    kind: MessageKind = "auto"
    collie: Runner | None = None
    herdr: Runner | None = None
    priority: MessagePriority = "normal"
    hold: tuple[str, ...] = ()
    """Non-empty on a timer's retry: paused desks get only sent messages."""
    # Set for a tracked notice: the line that identifies it in a pane, and the
    # write that marks its receipt uncertain before the first keystroke.
    marker: str = ""
    before_prompt: Callable[[], object] = _no_record


@dataclass(frozen=True)
class FailureSpec:
    detail: str
    retryable: bool = False
    status: str = "refused"
    address: str = ""
    wake_id: str = ""
    refused_walkytalky: bool = False
    exit_code: int = 1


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
    routed = replace(request, target=cleaned, herdr=herdr_run)
    if is_oversee_target(cleaned, herdr_run, walky_rows):
        return message_deliver.deliver_oversee(routed)
    if effective == "wake":
        return message_deliver.deliver_wake(routed)
    if message_receipt_parse.offload_herdr_machines():
        resolved = message_idle.resolve_herdr_target(cleaned, herdr_run)
        if resolved is not None and resolved[2]:
            return message_idle.deliver_idle(routed, resolved[1], resolved)
    return message_deliver.deliver_followup(FollowupJob(routed, herdr_run, walky_rows))


def text_field(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


LIMIT_NOTE = "the desk has reached its send limit for this notice; nothing was typed"


def ok_result(
    req: DeliveryRequest,
    route: str,
    status: str,
    detail: str,
    extra: tuple[str, str, str, bool] = ("", "", "", False),
) -> MessageResult:
    return MessageResult(
        True, req.target, req.kind, route, status, False, detail, *extra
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
        exit_code=spec.exit_code,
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


def owed_pointer_desks(only: str = "") -> dict[str, str]:
    raw, fd, an = wake.pointer_queues(), divisions.find_desk, divisions.agent_name
    cfg = divisions.load_divisions() if raw else {}
    want = an(d) if only and (d := fd(only.removeprefix("agent:"), cfg)) else ""
    out: dict[str, str] = {}
    for q, t in raw.items():
        d = fd(t, cfg, agent_only=True) or fd(t, cfg)
        d = d or fd(q.removeprefix("agent:"), cfg)
        desk = an(d) if d is not None else t
        if not only or q == only or (want and desk == want):
            out[q] = desk
    return out
