from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops import message as _msg
from agent_ops import message_receipt_parse as _parse
from agent_ops.herdr_launch import prompt_agent
from agent_ops.herdr_panes import herdr_rows
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.message_composer import dispatch_machine
from agent_ops.message_hold import prompt_failure

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.message import DeliveryRequest, MessageResult

_PANE_ID = re.compile(r"w[0-9A-Za-z]+:p[0-9A-Za-z]+")
UNSAFE_PROMPT_STATES = ("working", "drafting", "focused", "blocked", "unknown")
READY_PROMPT_STATES = frozenset({"idle", "done"})


def _fail(req: DeliveryRequest, detail: str, *, retry: bool = False) -> MessageResult:
    st = "retryable" if retry else "refused"
    return _msg.failure(req.target, req.kind, _msg.FailureSpec(detail, retry, st))


def deliver_idle(
    req: DeliveryRequest,
    herdr: Runner,
    resolved: tuple[JsonObject, Runner, str] | None = None,
) -> MessageResult:
    found = resolved or resolve_herdr_target(req.target, herdr)
    if found is None:
        return _fail(req, f"no Herdr agent matched {req.target!r}")
    agent, target_herdr, _machine = found
    status = _msg.text_field(agent.get("agent_status")).lower() or "unknown"
    if (
        status,
        agent.get("background_working"),
        agent.get("interactive_ready"),
    ) == ("working", True, True):
        status = "idle"
    focused = agent.get("focused") is True
    name = _msg.text_field(agent.get("name")) or req.target
    if status == "working":
        return _fail(req, f"{name} is working; retry when the pane is idle", retry=True)
    if focused or status in UNSAFE_PROMPT_STATES:
        state = "focused" if focused else status
        return _fail(req, f"{name} is {state}; refusing PTY prompt")
    if (status in READY_PROMPT_STATES, agent.get("interactive_ready")) != (True, True):
        return _fail(req, f"{name} is not idle and interactive-ready")
    payload = f"{_msg.tagged_subject(req.subject, req.priority)}\n\n{req.body}"
    if err := prompt_agent(target_herdr, name, payload):
        return prompt_failure(req, err)
    return _msg.ok_result(req, "idle-prompt", "sent", f"prompted idle pane {name}")


def resolve_on_runner(target: str, herdr: Runner) -> JsonObject | None:
    rows = herdr_rows(herdr, ["agent", "list"], "agents")
    pane = target.split("/", 1)[-1].split("#", 1)[0].strip() if "/" in target else ""
    keys = {target, pane, divisions.agent_target_name(target)} - {""}
    matches = [
        r
        for r in rows
        if keys & {_msg.text_field(r.get("name")), _msg.text_field(r.get("pane_id"))}
    ]
    if len(matches) != 1:
        return None
    name = _msg.text_field(matches[0].get("name")) or target
    reply = herdr(["agent", "get", name])
    raw = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    agent = result.get("agent") if isinstance(result, JsonObject) else None
    return agent if isinstance(agent, JsonObject) else matches[0]


def resolve_herdr_target(
    target: str, herdr: Runner
) -> tuple[JsonObject, Runner, str] | None:
    """Resolve ``target`` on local Herdr or a configured offload ``herdr_machine``.

    A pane ID recorded for an offload host resolves there first: IDs repeat.
    """
    first = _recorded_machine(target) if _PANE_ID.fullmatch(target.strip()) else ""
    if first and (found := _on_machine(target, herdr, first)) is not None:
        return found
    if (local := resolve_on_runner(target, herdr)) is not None:
        return local, herdr, ""
    machines = _parse.offload_herdr_machines()
    prefix, sep, rest = target.partition("/")
    explicit = _parse.match_machine(prefix.strip(), machines) if sep else ""
    if explicit and rest.strip():
        return _on_machine(rest.strip(), herdr, explicit)
    return _search_machines(target, herdr, machines, first) if machines else None


def _search_machines(
    target: str, herdr: Runner, machines: tuple[tuple[str, str], ...], tried: str
) -> tuple[JsonObject, Runner, str] | None:
    hinted = tried or _parse.match_machine(dispatch_machine(target), machines)
    if hinted != tried and (found := _on_machine(target, herdr, hinted)):
        return found
    hits = [
        found
        for m in dict.fromkeys(mach for _, mach in machines if mach != hinted)
        if (found := _on_machine(target, herdr, m)) is not None
    ]
    return hits[0] if len(hits) == 1 else None


def _recorded_machine(target: str) -> str:
    machines = _parse.offload_herdr_machines()
    return _parse.match_machine(dispatch_machine(target), machines) if machines else ""


def _on_machine(
    target: str, herdr: Runner, machine: str
) -> tuple[JsonObject, Runner, str] | None:
    bound = _parse.bind_machine(herdr, machine)
    agent = resolve_on_runner(target, bound)
    return None if agent is None else (agent, bound, machine)


def resolve_herdr_agent(target: str, herdr: Runner) -> JsonObject | None:
    found = resolve_herdr_target(target, herdr)
    return None if found is None else found[0]


def resolved_name(target: str, herdr: Runner) -> str:
    agent = resolve_herdr_agent(target, herdr)
    return "" if agent is None else _msg.text_field(agent.get("name"))
