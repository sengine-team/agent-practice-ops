from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import message_shell, message_wrap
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
    from collections.abc import MutableMapping, Sequence

    from agent_ops.commands import Runner

_SHELLS = frozenset({"ash", "bash", "dash", "ksh", "mksh", "sh", "zsh"})
_SOURCE = frozenset({".", "source"})

UNSAFE_PROMPT_STATES = frozenset(
    {"working", "drafting", "focused", "blocked", "unknown"}
)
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
    matches = [
        row
        for row in rows
        if target in {text_field(row.get("name")), text_field(row.get("pane_id"))}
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


def nested_script(name: str, tokens: Sequence[str]) -> str:
    if name == "eval":
        return " ".join(tokens)
    if name in _SHELLS:
        return message_shell.shell_script(tokens)
    if name == "script":
        return message_wrap.script_command(tokens)
    if name in _SOURCE:
        return message_shell.stdin_script(tokens)
    command = name.partition("=")
    if command[0] in {"-c", "--command"}:
        return command[2] or " ".join(tokens)
    return ""


def remember_export(tokens: Sequence[str], exported: MutableMapping[str, str]) -> None:
    if tokens[:1] != ["export"]:
        return
    for token in tokens[1:]:
        assigned = message_shell.assignment(token)
        if assigned is not None:
            exported[assigned[0]] = assigned[1]


_GROUP_SEPS = ("&&", "||", ";", "|", "&")


def logical_lines(command: str) -> list[str]:
    from agent_ops.message_expand import quoted_end

    lines: list[str] = []
    piece: list[str] = []
    command += "\n"
    index = 0
    while index < len(command):
        if command[index] == "\\" and command[index + 1 : index + 2] in {"\n", "\r"}:
            index += 3 if command[index + 1 : index + 3] == "\r\n" else 2
            continue
        spanned = quoted_end(command, index)
        if spanned > index:
            piece.append(command[index:spanned])
            index = spanned
            continue
        if command[index] in "\n\r":
            lines.extend([text] if (text := "".join(piece).strip()) else [])
            piece = []
        else:
            piece.append(command[index])
        index += 1
    return lines


def shell_groups(line: str) -> list[tuple[str, str]]:
    from agent_ops.message_expand import quoted_end

    groups: list[tuple[str, str]] = []
    line += ";"
    start = index = 0
    while index < len(line):
        spanned = quoted_end(line, index)
        if spanned > index:
            index = spanned
            continue
        sep = next((item for item in _GROUP_SEPS if line.startswith(item, index)), "")
        if not sep:
            index += 1
            continue
        piece = line[start:index].strip()
        groups.extend([(piece, sep)] if piece else [])
        index += len(sep)
        start = index
    return groups
