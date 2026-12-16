"""Codex and Grok transcript parsers for ``agent_ops.token_usage``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.token_usage_codec import (
    grok_allocations,
    is_grok_usage_doc,
    nonneg_int,
    parse_timestamp,
    str_field,
)
from agent_ops.token_usage_types import (
    TurnCollector,
    TurnUsage,
)
from agent_ops.usage_breakdown_values import (
    turn_evidence,
    usage_buckets,
)
from agent_ops.usage_event_fields import codex_turn_marker

if TYPE_CHECKING:
    from collections.abc import Sequence


_CODEX_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


_GROK_KEYS = (
    "inputTokens",
    "cachedReadTokens",
    "cacheCreationTokens",
    "outputTokens",
    "reasoningTokens",
)


def _codex_tur_turn(
    obj: JsonObject, payload: JsonObject, current_model: str, logical_turn: str
) -> tuple[str, TurnUsage, str] | None:
    usage = payload.get("usage")
    if not isinstance(usage, JsonObject):
        return None
    model = str_field(payload, "model") or current_model
    buckets = usage_buckets(usage, _CODEX_KEYS)
    turn = TurnUsage(
        0,
        buckets,
        model,
        parse_timestamp(obj.get("timestamp")),
        context=turn_evidence(
            str_field(payload, "turn_id") or logical_turn,
            usage,
            "input_tokens",
            buckets,
        ),
    )
    return str_field(payload, "response_id"), turn, model


def _codex_event_turn(
    obj: JsonObject, payload: JsonObject, current_model: str, logical_turn: str
) -> tuple[TurnUsage, tuple[int, int, int]] | None:
    info = payload.get("info") if payload.get("type") == "token_count" else None
    last = info.get("last_token_usage") if isinstance(info, JsonObject) else None
    if not isinstance(last, JsonObject):
        return None
    assert isinstance(info, JsonObject)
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
    buckets = usage_buckets(last, _CODEX_KEYS)
    turn = TurnUsage(
        0,
        buckets,
        current_model,
        parse_timestamp(obj.get("timestamp")),
        context=turn_evidence(logical_turn, last, "input_tokens", buckets),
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
    if sig != last_sig or sig[0] < 0:
        fallback.append(turn)
        return sig
    return last_sig


def parse_codex_objects(objects: Sequence[JsonObject]) -> tuple[list[TurnUsage], str]:
    """Extract deduplicated per-turn usage from Codex rollout JSONL objects."""
    current_model = ""
    primary = TurnCollector()
    fallback: list[TurnUsage] = []
    last_sig: tuple[int, int, int] | None = None
    logical_turn = provider_turn = ""
    for index, obj in enumerate(objects, 1):
        payload = obj.get("payload")
        if not isinstance(payload, JsonObject):
            continue
        kind = obj.get("type")
        logical_turn, provider_turn = codex_turn_marker(
            obj, index, logical_turn, provider_turn
        )
        if kind in ("session_meta", "turn_context"):
            current_model = str_field(payload, "model") or current_model
        elif kind == "token_usage_record":
            if parsed := _codex_tur_turn(obj, payload, current_model, logical_turn):
                rid, turn, current_model = parsed
                primary.add(rid, turn)
        elif kind == "event_msg":
            last_sig = _append_codex_fallback(
                _codex_event_turn(obj, payload, current_model, logical_turn),
                fallback,
                last_sig,
            )
    return (primary.items() or fallback), current_model


def _grok_turn_model(usage: JsonObject, fallback: str) -> str:
    if primary := str_field(usage, "primaryModelId"):
        return primary
    mu = usage.get("modelUsage")
    if isinstance(mu, JsonObject):
        return next((name.strip() for name in mu if name.strip()), fallback)
    return fallback


def _grok_usage(
    usage: JsonObject, turn_id: str, model: str, ts: float | None
) -> TurnUsage:
    buckets = usage_buckets(usage, _GROK_KEYS)
    calls = nonneg_int(usage, "modelCalls")
    return TurnUsage(
        0,
        buckets,
        model,
        ts,
        max(1, calls),
        context=turn_evidence(turn_id, usage, "inputTokens", buckets, calls=calls),
        allocations=grok_allocations(usage),
    )


def _ingest_grok_usage_doc(
    obj: JsonObject, turns: TurnCollector, current_model: str
) -> str:
    session = obj.get("session")
    items: list[object] = []
    if isinstance(session, JsonObject):
        current_model = _grok_turn_model(session, current_model)
        items = [session]
    raw = obj.get("turns")
    if is_list(raw) and raw:
        items = raw
    updated = obj.get("updatedAt")
    for idx, item in enumerate(items, 1):
        if not isinstance(item, JsonObject):
            continue
        buckets = usage_buckets(item, _GROK_KEYS)
        calls = nonneg_int(item, "modelCalls")
        if buckets.total_input + buckets.output + calls == 0:
            continue
        current_model = _grok_turn_model(item, current_model)
        ts = parse_timestamp(item.get("endedAt") or updated)
        turns.add(
            str_field(item, "turnId") or f"turn-{idx}",
            _grok_usage(item, str_field(item, "turnId"), current_model, ts),
        )
    return current_model


def _ingest_grok_update(
    obj: JsonObject, turns: TurnCollector, current_model: str
) -> str:
    current_model = str_field(obj, "model_id") or current_model
    params = obj.get("params")
    update = params.get("update") if isinstance(params, JsonObject) else None
    if not isinstance(update, JsonObject):
        return current_model
    meta = update.get("_meta")
    if isinstance(meta, JsonObject):
        current_model = str_field(meta, "modelId") or current_model
    usage = (
        update.get("usage") if update.get("sessionUpdate") == "turn_completed" else None
    )
    if not isinstance(usage, JsonObject):
        return current_model
    assert isinstance(params, JsonObject)
    pmeta = params.get("_meta")
    raw_ts = obj.get("timestamp") or (
        pmeta.get("agentTimestampMs") if isinstance(pmeta, JsonObject) else None
    )
    model = _grok_turn_model(usage, current_model)
    turn_id = str_field(update, "prompt_id")
    turns.add(turn_id, _grok_usage(usage, turn_id, model, parse_timestamp(raw_ts)))
    return model


def parse_grok_objects(objects: Sequence[JsonObject]) -> tuple[list[TurnUsage], str]:
    """Extract deduplicated per-turn usage from Grok usage.json or updates.jsonl objects."""
    current_model = ""
    turns = TurnCollector()
    for obj in objects:
        ingest = (
            _ingest_grok_usage_doc if is_grok_usage_doc(obj) else _ingest_grok_update
        )
        current_model = ingest(obj, turns, current_model)
    return turns.items(), current_model
