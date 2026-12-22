"""Leaf JSON, timestamp, and session-record protocol types for determinism audits."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Protocol, TypeGuard, cast

type JsonObj = dict[str, object]

_MILLIS_CUTOFF = 1_000_000_000_000.0


class SessionLike(Protocol):
    """Structural subset of ``token_usage.SessionRecord`` needed by the audit."""

    @property
    def session_key(self) -> str: ...

    @property
    def host(self) -> str: ...

    @property
    def transcript_path(self) -> str: ...

    @property
    def division(self) -> str: ...

    @property
    def repo(self) -> str: ...

    @property
    def run_id(self) -> str: ...

    @property
    def unit_id(self) -> str: ...

    @property
    def mode(self) -> str: ...

    @property
    def effective_turns(self) -> int: ...


def is_obj(value: object) -> TypeGuard[JsonObj]:
    """Narrow ``value`` to a string-keyed JSON object."""
    return isinstance(value, dict)


def is_seq(value: object) -> TypeGuard[list[object]]:
    """Narrow ``value`` to a JSON array."""
    return isinstance(value, list)


def decode_object(raw: str) -> JsonObj | None:
    """Decode one JSON string when it represents a JSON object."""
    text = raw.strip()
    if not text or text[0] != "{":
        return None
    try:
        parsed: object = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return cast("JsonObj", parsed)


def parse_epoch(raw: object) -> float | None:
    """Convert an epoch seconds/ms number or ISO-8601 string to epoch seconds."""
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return None
        try:
            return datetime.fromisoformat(cleaned).timestamp()
        except ValueError:
            return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        return value / 1000.0 if value > _MILLIS_CUTOFF else value
    return None
