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


def _add_claude_tools(content: object, ts: float | None, builder: TurnBuilder) -> None:
    if not is_seq(content):
        return
    for block in content:
        if is_obj(block) and block.get("type") == "tool_use":
            name = str(block.get("name") or "")
            builder.add_tool(name, shell_cmds(name, block.get("input")), ts)


def parse_claude_message(
    role: object, msg: JsonObj, ts: float | None, builder: TurnBuilder
) -> None:
    """Extract user prompt or assistant tool calls from one message object."""
    if role == "user":
        if prompt := _claude_user_text(msg.get("content")):
            builder.start_turn(prompt, ts)
    elif role == "assistant":
        _add_claude_tools(msg.get("content"), ts, builder)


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


def _add_agy_tools(calls: object, ts: float | None, builder: TurnBuilder) -> None:
    if not is_seq(calls):
        return
    for call in calls:
        if is_obj(call):
            name = str(call.get("name") or "")
            builder.add_tool(name, shell_cmds(name, call.get("args")), ts)


def parse_agy(objects: Sequence[JsonObj], builder: TurnBuilder) -> None:
    """Extract user prompts and tool calls from Antigravity transcript JSONL objects."""
    for obj in objects:
        ts = parse_ts(obj.get("created_at") or obj.get("timestamp"))
        kind = obj.get("type")
        if kind == "USER_INPUT":
            if prompt := _agy_prompt(obj.get("content")):
                builder.start_turn(prompt, ts)
        elif kind == "PLANNER_RESPONSE":
            _add_agy_tools(obj.get("tool_calls"), ts, builder)
