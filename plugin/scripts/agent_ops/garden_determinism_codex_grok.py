"""Codex and Grok transcript extractors for determinism audits."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops.garden_determinism_claude_agy import (
    add_tools,
    message_timestamp,
    parse_claude_message,
)
from agent_ops.garden_determinism_shell import shell_cmds
from agent_ops.garden_determinism_types import JsonObj, is_obj, is_seq
from agent_ops.garden_determinism_types import parse_epoch as parse_ts
from agent_ops.usage_events import decode_activity

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_determinism_parse import TurnBuilder

_CODEX_PREAMBLE = (
    "# AGENTS.md instructions",
    "<INSTRUCTIONS>",
    "<environment_context>",
    "<permissions instructions>",
)
_EMBEDDED_WRITE_RE = re.compile(
    r"\b(?:apply_patch|write_file|edit_file|create_file|delete_file)\s*\("
)


def _codex_user_text(content: object) -> str:
    if isinstance(content, str):
        text = content.strip()
    elif is_seq(content):
        parts = [
            str(item.get("text") or "").strip()
            for item in content
            if is_obj(item) and item.get("type") in ("input_text", "text")
        ]
        text = "\n".join(filter(None, parts))
    else:
        return ""
    return "" if text.startswith(_CODEX_PREAMBLE) else text


def _codex_response_item(
    payload: JsonObj, ts: float | None, builder: TurnBuilder
) -> None:
    ptype = payload.get("type")
    if ptype == "message" and payload.get("role") == "user":
        if prompt := _codex_user_text(payload.get("content")):
            builder.start_turn(prompt, ts)
    elif ptype in ("function_call", "custom_tool_call"):
        for call in decode_activity("codex", ({"payload": payload},)).tools:
            raw = call.arguments
            builder.add_tool(call.raw_name, shell_cmds(call.raw_name, raw), ts)
            if isinstance(raw, str) and _EMBEDDED_WRITE_RE.search(raw):
                builder.add_tool("apply_patch", (), ts)


def parse_codex(objects: Sequence[JsonObj], builder: TurnBuilder) -> None:
    """Extract user prompts and tool calls from Codex rollout JSONL objects."""
    for obj in objects:
        payload = obj.get("payload")
        if not is_obj(payload):
            continue
        ts = parse_ts(obj.get("timestamp"))
        kind = obj.get("type")
        if kind == "response_item":
            _codex_response_item(payload, ts, builder)
        elif kind == "event_msg" and payload.get("type") == "user_message":
            msg = payload.get("message")
            if isinstance(msg, str) and msg.strip():
                builder.start_turn(msg, ts)


def _grok_text(update: JsonObj) -> str:
    content = update.get("content")
    if is_obj(content) and isinstance(content.get("text"), str):
        return str(content["text"])
    return ""


def _grok_ts(obj: JsonObj, params: JsonObj) -> float | None:
    pmeta = params.get("_meta")
    raw = obj.get("timestamp") or (
        pmeta.get("agentTimestampMs") if is_obj(pmeta) else None
    )
    return parse_ts(raw)


def parse_grok(objects: Sequence[JsonObj], builder: TurnBuilder) -> None:
    """Extract prompts and tool calls from Grok ``updates.jsonl`` or transcript JSONL."""
    for obj in objects:
        msg = obj.get("message")
        if obj.get("role") in ("user", "assistant") and is_obj(msg):
            ts = message_timestamp(obj, msg, allow_tag=obj.get("role") == "user")
            parse_claude_message(obj.get("role"), msg, ts, builder)
            continue
        params = obj.get("params")
        update = params.get("update") if is_obj(params) else None
        if not is_obj(params) or not is_obj(update):
            continue
        ts = _grok_ts(obj, params)
        su = update.get("sessionUpdate")
        if su == "user_message_chunk":
            builder.append_prompt(_grok_text(update), ts)
        elif su == "tool_call":
            add_tools("grok", obj, ts, builder)
        elif su == "turn_completed":
            builder.finish_turn()
