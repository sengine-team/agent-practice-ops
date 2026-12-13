from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.herdr_launch import prompt_agent
from agent_ops.herdr_panes import herdr_rows
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.message import (
    DeliveryRequest,
    FailureSpec,
    MessageResult,
    failure,
    ok_result,
    text_field,
)

if TYPE_CHECKING:
    from agent_ops.commands import Runner

UNSAFE_PROMPT_STATES = ("working", "drafting", "focused", "blocked", "unknown")
READY_PROMPT_STATES = frozenset({"idle", "done"})


def deliver_idle(request: DeliveryRequest, herdr: Runner) -> MessageResult:
    agent = resolve_herdr_agent(request.target, herdr)
    if agent is None:
        spec = FailureSpec(f"no Herdr agent matched {request.target!r}")
        return failure(request.target, request.kind, spec)
    status = text_field(agent.get("agent_status")).lower() or "unknown"
    focused = agent.get("focused") is True
    name = text_field(agent.get("name")) or request.target
    if status == "working":
        detail = f"{name} is working; retry when the pane is idle"
        spec = FailureSpec(detail, retryable=True, status="retryable")
        return failure(request.target, request.kind, spec)
    if focused or status in UNSAFE_PROMPT_STATES:
        state = "focused" if focused else status
        spec = FailureSpec(f"{name} is {state}; refusing PTY prompt")
        return failure(request.target, request.kind, spec)
    ready = agent.get("interactive_ready") is True
    if status not in READY_PROMPT_STATES or not ready:
        spec = FailureSpec(f"{name} is not idle and interactive-ready")
        return failure(request.target, request.kind, spec)
    error = prompt_agent(herdr, name, f"{request.subject}\n\n{request.body}")
    if error:
        return failure(request.target, request.kind, FailureSpec(error))
    return ok_result(request, "idle-prompt", "sent", f"prompted idle pane {name}")


def resolve_herdr_agent(target: str, herdr: Runner) -> JsonObject | None:
    rows = herdr_rows(herdr, ["agent", "list"], "agents")
    pane = target.split("/", 1)[-1].split("#", 1)[0].strip() if "/" in target else ""
    keys = {target, pane, target.removeprefix("herdr:")} - {""}
    matches = [
        row
        for row in rows
        if keys & {text_field(row.get("name")), text_field(row.get("pane_id"))}
    ]
    if len(matches) != 1:
        return None
    name = text_field(matches[0].get("name")) or target
    reply = herdr(["agent", "get", name])
    raw = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    agent = result.get("agent") if isinstance(result, JsonObject) else None
    return agent if isinstance(agent, JsonObject) else matches[0]


def resolved_name(target: str, herdr: Runner) -> str:
    agent = resolve_herdr_agent(target, herdr)
    return "" if agent is None else text_field(agent.get("name"))
