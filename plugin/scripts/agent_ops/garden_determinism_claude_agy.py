"""Claude and Antigravity (agy) transcript extractors for determinism audits."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from agent_ops.garden_determinism_shell import shell_cmds
from agent_ops.garden_determinism_types import (
    JsonObj,
    is_obj,
    is_seq,
)
from agent_ops.garden_determinism_types import parse_epoch as parse_ts
from agent_ops.usage_events import decode_activity

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_determinism_parse import TurnBuilder

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_TS_TAG_RE = re.compile(r"<timestamp>\s*([^<]+?)\s*</timestamp>")
_HUMAN_TS_RE = re.compile(
    r"^[A-Za-z]+,\s+([A-Za-z]{3}\s+\d{1,2},\s+\d{4},\s+\d{1,2}:\d{2}\s+[AP]M)"
    r"\s+\(UTC([+-])(\d{1,2})(?::(\d{2}))?\)$"
)


def _parse_tag_ts(raw: str) -> float | None:
    if ts := parse_ts(raw):
        return ts
    if match := _HUMAN_TS_RE.match(raw.strip()):
        try:
            naive = datetime.strptime(match.group(1), "%b %d, %Y, %I:%M %p")
            sign = 1 if match.group(2) == "+" else -1
            offset = timedelta(
                hours=int(match.group(3)), minutes=int(match.group(4) or 0)
            )
            return naive.replace(tzinfo=timezone(sign * offset)).timestamp()
        except ValueError:
            return None
    return None


def message_timestamp(
    obj: JsonObj, msg: JsonObj, *, allow_tag: bool = True
) -> float | None:
    """Return top-level message timestamp or fallback embedded ``<timestamp>`` tag."""
    if ts := parse_ts(obj.get("timestamp")):
        return ts
    if not allow_tag:
        return None
    text = _claude_user_text(msg.get("content"))
    match = _TS_TAG_RE.search(text) if text else None
    return _parse_tag_ts(match.group(1)) if match else None


def _claude_user_text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not is_seq(content):
        return ""
    texts: list[str] = []
    for item in content:
        if not is_obj(item):
            continue
        if item.get("type") == "tool_result":
            return ""
        if item.get("type") == "text" and isinstance(item.get("text"), str):
            texts.append(str(item["text"]).strip())
    return "\n".join(filter(None, texts))


def add_tools(host: str, obj: JsonObj, ts: float | None, builder: TurnBuilder) -> None:
    for call in decode_activity(host, (obj,)).tools:
        builder.add_tool(call.raw_name, shell_cmds(call.raw_name, call.arguments), ts)


def parse_claude_message(
    role: object, msg: JsonObj, ts: float | None, builder: TurnBuilder
) -> None:
    """Extract user prompt or assistant tool calls from one message object."""
    if role == "user":
        if prompt := _claude_user_text(msg.get("content")):
            builder.start_turn(prompt, ts)
    elif role == "assistant":
        add_tools("claude", {"type": "assistant", "message": msg}, ts, builder)


def parse_claude(objects: Sequence[JsonObj], builder: TurnBuilder) -> None:
    """Extract user prompts and tool calls from Claude JSONL transcript objects."""
    for obj in objects:
        msg = obj.get("message")
        if is_obj(msg):
            parse_claude_message(
                obj.get("type"), msg, parse_ts(obj.get("timestamp")), builder
            )


def _agy_prompt(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    match = _USER_REQ_RE.search(raw)
    return match.group(1).strip() if match else raw.strip()


def parse_agy(objects: Sequence[JsonObj], builder: TurnBuilder) -> None:
    """Extract user prompts and tool calls from Antigravity transcript JSONL objects."""
    for obj in objects:
        ts = parse_ts(obj.get("created_at") or obj.get("timestamp"))
        kind = obj.get("type")
        if kind == "USER_INPUT":
            if prompt := _agy_prompt(obj.get("content")):
                builder.start_turn(prompt, ts)
        elif kind == "PLANNER_RESPONSE":
            add_tools("agy", obj, ts, builder)
