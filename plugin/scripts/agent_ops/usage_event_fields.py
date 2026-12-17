"""Interpret shared raw transcript fields and logical prompt markers."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, TypeIs

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


ignore_prompt = re.compile(
    r"^(?:$|# AGENTS\.md instructions|<INSTRUCTIONS>|<environment_context>|<permissions instructions>)"
)
user_request = re.compile(r".*?<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>.*", re.DOTALL)


def is_object(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def object_mapping(value: object) -> Mapping[str, object]:
    return value if is_object(value) else {}


def is_array(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def blocks(value: object) -> Iterable[Mapping[str, object]]:
    return filter(is_object, value) if is_array(value) else ()


def text_value(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def content_text(content: object) -> str:
    parts = [text_value(content)]
    for block in blocks(content):
        if block.get("type") == "tool_result":
            return ""
        parts.append(text_value(block.get("text")))
    return "\n".join(filter(None, parts))


def int_value(raw: object) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def nonneg_int(obj: Mapping[str, object], key: str, default: int = 0) -> int:
    val = int_value(obj.get(key))
    return max(0, val) if val is not None else default


def opt_nonneg_int(obj: Mapping[str, object], key: str) -> int | None:
    val = int_value(obj.get(key))
    return max(0, val) if val is not None else None


def str_field(obj: Mapping[str, object], key: str) -> str:
    val = obj.get(key)
    return val.strip() if isinstance(val, str) else ""


def prompt_marker(host: str, record: Mapping[str, object], index: int) -> str:
    """Identify a written user prompt for joining provider observations."""
    if host == "claude" and record.get("type") == "user":
        text = content_text(object_mapping(record.get("message")).get("content"))
        return (text_value(record.get("uuid")) or f"prompt:{index}") if text else ""
    if (
        host == "agy"
        and record.get("type") == "USER_INPUT"
        and text_value(record.get("content"))
    ):
        step = record.get("step_index")
        return f"step:{step}" if type(step) is int else f"prompt:{index}"
    if host == "codex":
        payload = object_mapping(record.get("payload"))
        if (payload.get("type"), payload.get("role")) in (
            ("message", "user"),
            ("user_message", None),
        ):
            text = content_text(payload.get("content", payload.get("message")))
            if not ignore_prompt.match(text):
                return f"prompt:{index}"
    return ""


def codex_turn_marker(
    record: Mapping[str, object], index: int, logical: str, provider: str
) -> tuple[str, str]:
    """Keep the provider turn ID when present and use written prompts as fallback."""
    kind = record.get("type")
    payload = object_mapping(record.get("payload"))
    event = payload.get("type")
    if kind == "turn_context" or event == "task_started":
        current = text_value(payload.get("turn_id")) or (
            provider if kind == "turn_context" else ""
        )
        return current or (logical if kind == "turn_context" else ""), current
    if event == "task_complete":
        return "", ""
    return provider or prompt_marker("codex", record, index) or logical, provider


def claude_spawn_result(
    record: Mapping[str, object],
) -> tuple[str, Mapping[str, object]] | None:
    if record.get("type") != "user":
        return None
    result = object_mapping(record.get("toolUseResult"))
    links = [
        text_value(block.get("tool_use_id"))
        for block in blocks(object_mapping(record.get("message")).get("content"))
        if block.get("type") == "tool_result"
    ]
    return (links[0], result) if len(links) == 1 and links[0] and result else None
