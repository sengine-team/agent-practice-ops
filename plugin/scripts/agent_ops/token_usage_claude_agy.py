"""Claude and Antigravity (agy) transcript parsers for ``agent_ops.token_usage``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject
from agent_ops.token_usage_codec import (
    int_value,
    nonneg_int,
    opt_nonneg_int,
    parse_timestamp,
    str_field,
)
from agent_ops.token_usage_types import (
    TurnCollector,
    TurnUsage,
)
from agent_ops.usage_breakdown_values import TokenBuckets, turn_evidence
from agent_ops.usage_breakdowns import ContextObservation
from agent_ops.usage_event_fields import prompt_marker

if TYPE_CHECKING:
    from collections.abc import Sequence


def _claude_reasoning(usage: JsonObject) -> int | None:
    details = usage.get("output_tokens_details")
    if isinstance(details, JsonObject):
        found = opt_nonneg_int(details, "thinking_tokens")
        if found is not None:
            return found
    return opt_nonneg_int(usage, "thinking_tokens")


def _claude_turn(obj: JsonObject, prompt: str) -> tuple[str, TurnUsage] | None:
    if obj.get("type") != "assistant":
        return None
    msg = obj.get("message")
    usage = msg.get("usage") if isinstance(msg, JsonObject) else None
    if not isinstance(msg, JsonObject) or not isinstance(usage, JsonObject):
        return None
    buckets = TokenBuckets(
        uncached_input=nonneg_int(usage, "input_tokens"),
        cache_read=nonneg_int(usage, "cache_read_input_tokens"),
        cache_write=opt_nonneg_int(usage, "cache_creation_input_tokens"),
        output=nonneg_int(usage, "output_tokens"),
        reasoning=_claude_reasoning(usage),
    )
    key = str_field(msg, "id") or str_field(obj, "requestId")
    turn = TurnUsage(
        0,
        buckets,
        str_field(msg, "model"),
        parse_timestamp(obj.get("timestamp")),
        context=turn_evidence(prompt, usage, "input_tokens", buckets),
    )
    return key, turn


def parse_claude_objects(objects: Sequence[JsonObject]) -> tuple[list[TurnUsage], str]:
    """Extract deduplicated per-turn usage from Claude JSONL objects."""
    turns = TurnCollector()
    prompt = ""
    for index, obj in enumerate(objects, 1):
        prompt = prompt_marker("claude", obj, index) or prompt
        if parsed := _claude_turn(obj, prompt):
            turns.add(*parsed)
    return turns.items(), ""


def _agy_opt(obj: JsonObject, first_key: str, second_key: str) -> int | None:
    val = opt_nonneg_int(obj, first_key)
    return val if val is not None else opt_nonneg_int(obj, second_key)


def _agy_turn(
    obj: JsonObject, current_model: str, prompt: str
) -> tuple[str, TurnUsage] | None:
    keys = ("input_tokens", "cache_read_tokens", "output_tokens")
    if not any(int_value(obj.get(k)) is not None for k in keys):
        return None
    buckets = TokenBuckets(
        uncached_input=nonneg_int(obj, "input_tokens"),
        cache_read=nonneg_int(obj, "cache_read_tokens"),
        cache_write=_agy_opt(obj, "cache_write_tokens", "cache_creation_input_tokens"),
        output=nonneg_int(obj, "output_tokens"),
        reasoning=_agy_opt(obj, "reasoning_tokens", "thinking_tokens"),
    )
    step = int_value(obj.get("step_index"))
    key = f"step:{step}" if step is not None else ""
    turn = TurnUsage(
        0,
        buckets,
        str_field(obj, "model") or current_model,
        parse_timestamp(obj.get("created_at") or obj.get("timestamp")),
        context=turn_evidence(prompt, obj, "input_tokens", buckets)
        if obj.get("type") == "PLANNER_RESPONSE"
        else ContextObservation(turn_id=prompt, input_tokens=None),
    )
    return key, turn


def parse_agy_objects(objects: Sequence[JsonObject]) -> tuple[list[TurnUsage], str]:
    """Extract deduplicated per-turn usage from Antigravity transcript JSONL objects."""
    current_model = ""
    turns = TurnCollector()
    prompt = ""
    for index, obj in enumerate(objects, 1):
        prompt = prompt_marker("agy", obj, index) or prompt
        current_model = str_field(obj, "model") or current_model
        if parsed := _agy_turn(obj, current_model, prompt):
            turns.add(*parsed)
    return turns.items(), current_model
