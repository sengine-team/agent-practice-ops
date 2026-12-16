"""Decode transcript activity without reading files or normalizing token usage."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeIs

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_IGNORE_PROMPT = re.compile(
    r"^(?:$|# AGENTS\.md instructions|<INSTRUCTIONS>|<environment_context>|<permissions instructions>)"
)
_REQUEST = re.compile(r".*?<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>.*", re.DOTALL)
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


@dataclass(frozen=True)
class Activity:
    prompts: tuple[Prompt, ...]
    tools: tuple[ToolCall, ...]


def _is_object(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _object(value: object) -> Mapping[str, object]:
    return value if _is_object(value) else {}


def _is_array(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _blocks(value: object) -> Iterable[Mapping[str, object]]:
    return filter(_is_object, value) if _is_array(value) else ()


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _prompt_text(content: object) -> str:
    parts = [_text(content)]
    for block in _blocks(content):
        if block.get("type") == "tool_result":
            return ""
        parts.append(_text(block.get("text")))
    return "\n".join(filter(None, parts))


def _skill(name: str, arguments: object) -> str:
    if name.casefold() not in _SKILL_TOOLS:
        return ""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return "unknown"
    args = _object(arguments)
    return _text(args.get("skill", args.get("skill_name"))) or "unknown"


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
        if _IGNORE_PROMPT.match(text):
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
        name = _text(raw.get(fields.name)) or "unknown"
        namespace = _text(raw.get("namespace")).rstrip(".")
        arguments = raw.get(fields.arguments, raw.get(fields.fallback_args))
        call_id = _text(raw.get(fields.call_id))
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
                name=".".join(filter(None, (namespace, name))),
                call_id=call_id,
                skill=_skill(name, arguments),
                arguments=arguments,
                timestamp=timestamp,
            ),
        )


def _chat(record: Mapping[str, object], builder: _Builder) -> None:
    role = record.get("role", record.get("type"))
    message = _object(record.get("message"))
    stamp = record.get("timestamp")
    content = message.get("content")
    if role == "user":
        builder.prompt(_prompt_text(content), stamp, _text(record.get("uuid")))
    elif role == "assistant":
        parent = _text(message.get("id") or record.get("requestId"))
        for position, block in enumerate(_blocks(content)):
            if block.get("type") == "tool_use":
                builder.tool(block, _CHAT_TOOL, stamp, fallback=(parent, position))


def _agy(record: Mapping[str, object], builder: _Builder) -> None:
    stamp = record.get("created_at", record.get("timestamp"))
    step = record.get("step_index")
    parent = f"step:{step}" if type(step) is int else ""
    if record.get("type") == "USER_INPUT":
        content = _text(record.get("content"))
        builder.prompt(_REQUEST.sub(r"\1", content).strip(), stamp, parent)
    for position, call in enumerate(_blocks(record.get("tool_calls"))):
        builder.tool(call, _AGY_TOOL, stamp, fallback=(parent, position))


def _codex(record: Mapping[str, object], builder: _Builder) -> None:
    payload = _object(record.get("payload"))
    kind = _text(payload.get("type"))
    stamp = record.get("timestamp")
    if kind in ("function_call", "custom_tool_call"):
        builder.tool(payload, _CODEX_TOOL, stamp)
        builder.codex_prompt = ("", "")
    elif kind == "task_started":
        builder.codex_turn = builder.turn = _text(payload.get("turn_id"))
        builder.codex_prompt = ("", "")
    elif (kind, payload.get("role")) in (("message", "user"), ("user_message", None)):
        content = payload.get("content", payload.get("message"))
        builder.prompt(_prompt_text(content), stamp, builder.codex_turn, source=kind)


def _grok_records(records: Iterable[Mapping[str, object]], builder: _Builder) -> None:
    chunks: list[str] = []
    first_stamp: object = None
    for record in records:
        params = _object(record.get("params"))
        update = _object(params.get("update"))
        kind = update.get("sessionUpdate")
        stamp = record.get(
            "timestamp", _object(params.get("_meta")).get("agentTimestampMs")
        )
        if kind == "user_message_chunk":
            first_stamp = first_stamp if chunks else stamp
            part = _object(update.get("content")).get("text")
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
