"""JSON field decoders, timestamp parsing, and persisted record codecs."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.token_usage_types import (
    SessionRecord,
    TranscriptBinding,
    TurnUsage,
    session_key_for,
)
from agent_ops.transcript_archive import has_source
from agent_ops.usage_breakdown_values import TokenBuckets
from agent_ops.usage_breakdowns import ModelUsage, UsageTotals
from agent_ops.usage_event_fields import (
    int_value as int_value,
)
from agent_ops.usage_event_fields import (
    nonneg_int as nonneg_int,
)
from agent_ops.usage_event_fields import (
    opt_nonneg_int as opt_nonneg_int,
)
from agent_ops.usage_event_fields import (
    str_field as str_field,
)

if TYPE_CHECKING:
    from pathlib import Path

_MS_THRESHOLD = 1e12


def num_field(obj: JsonObject, key: str, default: float = 0.0) -> float:
    val = obj.get(key)
    return (
        float(val)
        if isinstance(val, (int, float)) and not isinstance(val, bool)
        else default
    )


def buckets_from_dict(raw: JsonObject) -> TokenBuckets:
    """Decode a persisted ``TokenBuckets`` object."""
    return TokenBuckets(
        uncached_input=nonneg_int(raw, "uncached_input"),
        cache_read=nonneg_int(raw, "cache_read"),
        cache_write=opt_nonneg_int(raw, "cache_write"),
        output=nonneg_int(raw, "output"),
        reasoning=opt_nonneg_int(raw, "reasoning"),
    )


def parse_timestamp(raw: object) -> float | None:
    """Parse an epoch timestamp (seconds or ms) or ISO-8601 string into epoch seconds."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        stamp = float(raw)
        return stamp / 1000.0 if stamp > _MS_THRESHOLD else stamp
    if isinstance(raw, str) and (text := raw.strip()):
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            return datetime.fromisoformat(iso).timestamp()
        except ValueError:
            return None
    return None


def read_json_obj(path: Path) -> JsonObject | None:
    """Read one JSON object from ``path``, returning None on missing or corrupt files."""
    if not path.is_file():
        return None
    try:
        return loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def is_grok_usage_doc(obj: JsonObject) -> bool:
    """True when ``obj`` is a modern Grok ``agent-host/sessions/*/usage.json`` payload."""
    return isinstance(obj.get("sessionId"), str) and (
        is_list(obj.get("turns")) or isinstance(obj.get("session"), JsonObject)
    )


def resolve_grok_transcript(path: Path) -> Path:
    """Resolve a Grok session or transcript path to ``usage.json`` or ``updates.jsonl``."""
    if path.name == "usage.json":
        return path
    agent_host = next((p for p in path.parents if p.name == "agent-host"), None)
    candidates = [path.parent / "usage.json"]
    if agent_host is not None and path.stem:
        candidates.append(agent_host / "sessions" / path.stem / "usage.json")
    if path.name == "events.jsonl":
        candidates.append(path.parent / "updates.jsonl")
    return next((c for c in candidates if has_source(c)), path)


def decode_binding(raw: JsonObject) -> TranscriptBinding | None:
    """Decode a persisted ``TranscriptBinding`` object."""
    tp = str_field(raw, "transcript_path")
    if not tp:
        return None
    return TranscriptBinding(
        host=str_field(raw, "host"),
        transcript_path=tp,
        division=str_field(raw, "division"),
        repo=str_field(raw, "repo"),
        run_id=str_field(raw, "run_id"),
        unit_id=str_field(raw, "unit_id"),
        mode=str_field(raw, "mode"),
        session_id=str_field(raw, "session_id"),
        updated_at=num_field(raw, "updated_at"),
    )


def _decode_turns(raw_turns: object) -> tuple[TurnUsage, ...]:
    if not is_list(raw_turns):
        return ()
    out: list[TurnUsage] = []
    for idx, item in enumerate(raw_turns, start=1):
        if not isinstance(item, JsonObject):
            continue
        ts_val = item.get("timestamp")
        ts = (
            float(ts_val)
            if isinstance(ts_val, (int, float)) and not isinstance(ts_val, bool)
            else None
        )
        out.append(
            TurnUsage(
                index=nonneg_int(item, "index", idx),
                buckets=buckets_from_dict(item),
                model=str_field(item, "model"),
                timestamp=ts,
                model_calls=max(1, nonneg_int(item, "model_calls", 1)),
            )
        )
    return tuple(out)


def decode_session_binding(raw: JsonObject | None) -> TranscriptBinding | None:
    """Check the same session header as decode_session without building turns."""
    if raw is None or not isinstance(raw.get("cumulative"), JsonObject):
        return None
    return decode_binding(raw)


def decode_session(raw: JsonObject) -> SessionRecord | None:
    """Decode a persisted ``SessionRecord`` object."""
    binding = decode_binding(raw)
    cum = raw.get("cumulative")
    if binding is None or not isinstance(cum, JsonObject):
        return None
    host = binding.host or "unknown"
    turns_count = nonneg_int(raw, "turn_count")
    return SessionRecord(
        session_key=str_field(raw, "session_key")
        or session_key_for(host, binding.transcript_path),
        host=host,
        model=str_field(raw, "model"),
        transcript_path=binding.transcript_path,
        division=binding.division,
        repo=binding.repo,
        run_id=binding.run_id,
        unit_id=binding.unit_id,
        mode=binding.mode,
        session_id=binding.session_id,
        updated_at=binding.updated_at,
        turn_count=turns_count,
        model_calls=max(nonneg_int(raw, "model_calls"), turns_count),
        cumulative=buckets_from_dict(cum),
        turns=_decode_turns(raw.get("turns")),
        completed=bool(raw.get("completed", False)),
        completed_kind=str_field(raw, "completed_kind"),
    )


def grok_allocations(usage: JsonObject) -> tuple[ModelUsage, ...]:
    models = usage.get("modelUsage")
    if not isinstance(models, JsonObject):
        return ()
    return tuple(
        ModelUsage(
            model,
            UsageTotals(
                nonneg_int(item, "inputTokens"),
                nonneg_int(item, "outputTokens"),
                nonneg_int(item, "modelCalls"),
            ),
        )
        for model, item in models.items()
        if isinstance(item, JsonObject)
        and any(
            int_value(item.get(key)) is not None
            for key in ("inputTokens", "outputTokens", "modelCalls")
        )
    )
