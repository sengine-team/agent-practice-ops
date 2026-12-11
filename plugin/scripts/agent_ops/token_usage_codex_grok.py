"""Codex and Grok transcript parsers for ``agent_ops.token_usage``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject
from agent_ops.token_usage_codec import (
    nonneg_int,
    opt_nonneg_int,
    parse_timestamp,
    str_field,
)
from agent_ops.token_usage_types import TokenBuckets, TurnCollector, TurnUsage

if TYPE_CHECKING:
    from collections.abc import Sequence


def _codex_buckets(usage: JsonObject) -> TokenBuckets:
    total_in = nonneg_int(usage, "input_tokens")
    cache_read = nonneg_int(usage, "cached_input_tokens")
    cache_write = opt_nonneg_int(usage, "cache_write_input_tokens")
    uncached = max(0, total_in - cache_read - (cache_write or 0))
    return TokenBuckets(
        uncached_input=uncached,
        cache_read=cache_read,
        cache_write=cache_write,
        output=nonneg_int(usage, "output_tokens"),
        reasoning=opt_nonneg_int(usage, "reasoning_output_tokens"),
    )


def _codex_tur_turn(
    obj: JsonObject, payload: JsonObject, current_model: str
) -> tuple[str, TurnUsage, str] | None:
    usage = payload.get("usage")
    if not isinstance(usage, JsonObject):
        return None
    model = str_field(payload, "model") or current_model
    turn = TurnUsage(
        0, _codex_buckets(usage), model, parse_timestamp(obj.get("timestamp"))
    )
    return str_field(payload, "response_id"), turn, model


def _codex_event_turn(
    obj: JsonObject, payload: JsonObject, current_model: str
) -> tuple[TurnUsage, tuple[int, int, int]] | None:
    if payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    last = info.get("last_token_usage") if isinstance(info, JsonObject) else None
    if not isinstance(info, JsonObject) or not isinstance(last, JsonObject):
        return None
    totals = info.get("total_token_usage")
    sig = (
        (
            nonneg_int(totals, "input_tokens"),
            nonneg_int(totals, "cached_input_tokens"),
            nonneg_int(totals, "output_tokens"),
        )
        if isinstance(totals, JsonObject)
        else (-1, -1, -1)
    )
    turn = TurnUsage(
        0, _codex_buckets(last), current_model, parse_timestamp(obj.get("timestamp"))
    )
    return turn, sig


def _append_codex_fallback(
    ev: tuple[TurnUsage, tuple[int, int, int]] | None,
    fallback: list[TurnUsage],
    last_sig: tuple[int, int, int] | None,
) -> tuple[int, int, int] | None:
    if ev is None:
        return last_sig
    turn, sig = ev
    if sig == (-1, -1, -1) or sig != last_sig:
        fallback.append(turn)
        return sig
    return last_sig


def parse_codex_objects(objects: Sequence[JsonObject]) -> tuple[list[TurnUsage], str]:
    """Extract deduplicated per-turn usage from Codex rollout JSONL objects."""
    current_model = ""
    primary = TurnCollector()
    fallback: list[TurnUsage] = []
    last_sig: tuple[int, int, int] | None = None
    for obj in objects:
        payload = obj.get("payload")
        if not isinstance(payload, JsonObject):
            continue
        kind = obj.get("type")
        if kind in ("session_meta", "turn_context"):
            current_model = str_field(payload, "model") or current_model
        elif kind == "token_usage_record":
            parsed = _codex_tur_turn(obj, payload, current_model)
            if parsed is not None:
                rid, turn, model = parsed
                current_model = model or current_model
                primary.add(rid, turn)
        elif kind == "event_msg":
            last_sig = _append_codex_fallback(
                _codex_event_turn(obj, payload, current_model), fallback, last_sig
            )
    return (primary.items() or fallback), current_model


def _grok_turn_model(usage: JsonObject, fallback: str) -> str:
    mu = usage.get("modelUsage")
    if isinstance(mu, JsonObject):
        names = [name.strip() for name in mu if name.strip()]
        if names:
            return names[0]
    return fallback


def _grok_timestamp(obj: JsonObject, params: JsonObject) -> float | None:
    ts = parse_timestamp(obj.get("timestamp"))
    if ts is not None:
        return ts
    meta = params.get("_meta")
    return (
        parse_timestamp(meta.get("agentTimestampMs"))
        if isinstance(meta, JsonObject)
        else None
    )


def _grok_turn_from_update(
    obj: JsonObject, params: JsonObject, update: JsonObject, current_model: str
) -> tuple[str, TurnUsage, str] | None:
    if update.get("sessionUpdate") != "turn_completed":
        return None
    usage = update.get("usage")
    if not isinstance(usage, JsonObject):
        return None
    total_in = nonneg_int(usage, "inputTokens")
    cache_read = nonneg_int(usage, "cachedReadTokens")
    cache_write = opt_nonneg_int(usage, "cacheCreationTokens")
    model = _grok_turn_model(usage, current_model)
    buckets = TokenBuckets(
        uncached_input=max(0, total_in - cache_read - (cache_write or 0)),
        cache_read=cache_read,
        cache_write=cache_write,
        output=nonneg_int(usage, "outputTokens"),
        reasoning=opt_nonneg_int(usage, "reasoningTokens"),
    )
    calls = max(1, nonneg_int(usage, "modelCalls", default=1))
    turn = TurnUsage(0, buckets, model, _grok_timestamp(obj, params), calls)
    return str_field(update, "prompt_id"), turn, model


def _grok_update_model(update: JsonObject, current_model: str) -> str:
    meta = update.get("_meta")
    if isinstance(meta, JsonObject):
        return str_field(meta, "modelId") or current_model
    return current_model


def parse_grok_objects(objects: Sequence[JsonObject]) -> tuple[list[TurnUsage], str]:
    """Extract deduplicated per-turn usage from Grok updates JSONL objects."""
    current_model = ""
    turns = TurnCollector()
    for obj in objects:
        current_model = str_field(obj, "model_id") or current_model
        params = obj.get("params")
        update = params.get("update") if isinstance(params, JsonObject) else None
        if not isinstance(params, JsonObject) or not isinstance(update, JsonObject):
            continue
        current_model = _grok_update_model(update, current_model)
        parsed = _grok_turn_from_update(obj, params, update, current_model)
        if parsed is not None:
            pid, turn, model = parsed
            current_model = model or current_model
            turns.add(pid, turn)
    return turns.items(), current_model
