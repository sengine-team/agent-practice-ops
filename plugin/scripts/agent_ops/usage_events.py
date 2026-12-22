"""Decode transcript activity without reading files or normalizing token usage."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.usage_event_fields import (
    blocks,
    content_text,
    ignore_prompt,
    object_mapping,
    text_value,
    user_request,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_SKILL_LINK = re.compile(r"\[\$[^\]]+\]\(skill://([^()\s]+)\)")
_SKILL_TOOLS = {"skill", "activate_skill", "use_skill"}
_CODEX_MIRROR = {"message": "user_message", "user_message": "message"}


@dataclass(frozen=True, kw_only=True)
class Prompt:
    turn_id: str
    text: str
    timestamp: object = None
    skills: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ToolCall:
    turn_id: str
    name: str
    call_id: str = ""
    skill: str = ""
    arguments: object = None
    timestamp: object = None
    raw_name: str = ""


@dataclass(frozen=True)
class Activity:
    prompts: tuple[Prompt, ...]
    tools: tuple[ToolCall, ...]


def _skill(name: str, arguments: object) -> str:
    if name.casefold() not in _SKILL_TOOLS:
        return ""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return "unknown"
    args = object_mapping(arguments)
    return text_value(args.get("skill", args.get("skill_name"))) or "unknown"


@dataclass(frozen=True)
class _ToolFields:
    name: str
    call_id: str
    arguments: str
    fallback_args: str = ""


_CHAT_TOOL = _ToolFields("name", "id", "input")
_AGY_TOOL = _ToolFields("name", "id", "args")
_CODEX_TOOL = _ToolFields("name", "call_id", "arguments", "input")
_GROK_TOOL = _ToolFields("title", "toolCallId", "rawInput")


class _Builder:
    def __init__(self) -> None:
        self.prompts: dict[tuple[str, str], Prompt] = {}
        self.tools: dict[tuple[str, str, int], ToolCall] = {}
        self.turn: str = ""
        self.codex_turn: str = ""
        self.codex_prompt: tuple[str, str] = ("", "")

    def prompt(
        self, text: str, timestamp: object, turn_id: str = "", *, source: str = ""
    ) -> None:
        if ignore_prompt.match(text):
            return
        if self.codex_prompt == (_CODEX_MIRROR.get(source), text):
            self.codex_prompt = ("", "")
            return
        self.codex_prompt = (source, text)
        self.turn = turn_id or f"prompt:{len(self.prompts) + 1}"
        self.prompts[(self.turn, text)] = Prompt(
            turn_id=self.turn,
            text=text,
            timestamp=timestamp,
            skills=tuple(dict.fromkeys(_SKILL_LINK.findall(text))),
        )

    def tool(
        self,
        raw: Mapping[str, object],
        fields: _ToolFields,
        timestamp: object,
        *,
        fallback: tuple[str, int] = ("", 0),
    ) -> None:
        name = text_value(raw.get(fields.name))
        namespace = text_value(raw.get("namespace")).rstrip(".")
        arguments = raw.get(fields.arguments) or raw.get(fields.fallback_args)
        call_id = text_value(raw.get(fields.call_id))
        parent, position = fallback
        key = (
            ("id", call_id, 0)
            if call_id
            else ("parent", parent, position if parent else len(self.tools))
        )
        self.tools.setdefault(
            key,
            ToolCall(
                turn_id=self.turn,
                name=".".join(filter(None, (namespace, name or "unknown"))),
                raw_name=name,
                call_id=call_id,
                skill=_skill(name, arguments),
                arguments=arguments,
                timestamp=timestamp,
            ),
        )


def _chat(record: Mapping[str, object], builder: _Builder) -> None:
    role = record.get("role", record.get("type"))
    message = object_mapping(record.get("message"))
    stamp = record.get("timestamp")
    content = message.get("content")
    if role == "user":
        builder.prompt(content_text(content), stamp, text_value(record.get("uuid")))
    elif role == "assistant":
        parent = text_value(message.get("id") or record.get("requestId"))
        for position, block in enumerate(blocks(content)):
            if block.get("type") == "tool_use":
                builder.tool(block, _CHAT_TOOL, stamp, fallback=(parent, position))


def _agy(record: Mapping[str, object], builder: _Builder) -> None:
    stamp = record.get("created_at", record.get("timestamp"))
    step = record.get("step_index")
    parent = f"step:{step}" if type(step) is int else ""
    if record.get("type") == "USER_INPUT":
        content = text_value(record.get("content"))
        builder.prompt(user_request.sub(r"\1", content).strip(), stamp, parent)
    for position, call in enumerate(blocks(record.get("tool_calls"))):
        builder.tool(call, _AGY_TOOL, stamp, fallback=(parent, position))


def _codex(record: Mapping[str, object], builder: _Builder) -> None:
    payload = object_mapping(record.get("payload"))
    kind = text_value(payload.get("type"))
    stamp = record.get("timestamp")
    if kind in ("function_call", "custom_tool_call"):
        builder.tool(payload, _CODEX_TOOL, stamp)
        builder.codex_prompt = ("", "")
    elif kind == "task_started":
        builder.codex_turn = builder.turn = text_value(payload.get("turn_id"))
        builder.codex_prompt = ("", "")
    elif (kind, payload.get("role")) in (("message", "user"), ("user_message", None)):
        content = payload.get("content", payload.get("message"))
        builder.prompt(content_text(content), stamp, builder.codex_turn, source=kind)


def _grok_records(records: Iterable[Mapping[str, object]], builder: _Builder) -> None:
    chunks: list[str] = []
    first_stamp: object = None
    for record in records:
        params = object_mapping(record.get("params"))
        update = object_mapping(params.get("update"))
        kind = update.get("sessionUpdate")
        stamp = record.get(
            "timestamp", object_mapping(params.get("_meta")).get("agentTimestampMs")
        )
        if kind == "user_message_chunk":
            first_stamp = first_stamp if chunks else stamp
            part = object_mapping(update.get("content")).get("text")
            if isinstance(part, str):
                chunks.append(part)
            continue
        builder.prompt("".join(chunks).strip(), first_stamp)
        chunks.clear()
        if kind == "tool_call":
            builder.tool(update, _GROK_TOOL, stamp)
        elif kind == "turn_completed":
            builder.turn = ""
        else:
            _chat(record, builder)
    builder.prompt("".join(chunks).strip(), first_stamp)


def decode_activity(host: str, records: Iterable[Mapping[str, object]]) -> Activity:
    """Decode one ordered activity stream. Call IDs are scoped to this session."""
    builder = _Builder()
    if host == "grok":
        _grok_records(records, builder)
    elif host in _DECODERS:
        for record in records:
            _DECODERS[host](record, builder)
    return Activity(tuple(builder.prompts.values()), tuple(builder.tools.values()))


_DECODERS = {"agy": _agy, "claude": _chat, "codex": _codex}


@dataclass(frozen=True)
class ClaudeSpawn:
    call_id: str
    timestamp: object
    role: str
    requested: str
    parent: str


def claude_spawns(record: Mapping[str, object]) -> Iterable[ClaudeSpawn]:
    """Read only model-selection fields from native Agent and Task calls."""
    if record.get("type") != "assistant":
        return
    msg = object_mapping(record.get("message"))
    for block in blocks(msg.get("content")):
        if block.get("type") == "tool_use" and block.get("name") in ("Agent", "Task"):
            args = object_mapping(block.get("input"))
            yield ClaudeSpawn(
                text_value(block.get("id")),
                record.get("timestamp"),
                text_value(args.get("subagent_type")),
                text_value(args.get("model")),
                text_value(msg.get("model")),
            )


def group_claude_spawns(
    records: Iterable[Mapping[str, object]],
) -> dict[str, list[ClaudeSpawn]]:
    groups: dict[str, list[ClaudeSpawn]] = defaultdict(list)
    for record in records:
        for spawn in claude_spawns(record):
            key = spawn.call_id or f"?{len(groups)}"
            if spawn not in groups[key]:
                groups[key].append(spawn)
    return groups
