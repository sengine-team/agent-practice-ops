"""Narrow what ``json.loads`` returns without ``cast``.

Pass ``object_pairs_hook=JsonObject`` to ``json.loads`` and every JSON object
comes back as a ``JsonObject``, so ``isinstance`` narrows it to a mapping of
``str`` to ``object``. ``is_list`` does the same for JSON arrays.
"""

from __future__ import annotations

import json
import math
from typing import TypeGuard


class JsonObject(dict[str, object]):
    """What ``json.loads`` builds for each object, so a type check narrows it."""


def is_list(value: object) -> TypeGuard[list[object]]:
    """Whether a decoded JSON value is an array."""
    return isinstance(value, list)


def loads_object(text: str) -> JsonObject | None:
    """The JSON object in ``text``; None when it is not valid JSON or not an object."""
    try:
        raw: object = json.loads(text, object_pairs_hook=JsonObject)
    except ValueError:
        return None
    return raw if isinstance(raw, JsonObject) else None


def ledger_rows(text: str, identity: str = "id") -> list[JsonObject]:
    """Decode a complete identified ledger. Never drop malformed neighbors."""
    data: object = json.loads(text, object_pairs_hook=JsonObject)
    if not is_list(data):
        raise ValueError("Expected an array of ledger records")
    rows: list[JsonObject] = []
    for row in data:
        if not isinstance(row, JsonObject):
            raise ValueError("Expected an object ledger record")
        key = row.get(identity)
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"Missing ledger {identity}")
        for field in (
            "created",
            "resolved",
            "released",
            "cleared",
            "done",
            "delivered",
            "reminded",
        ):
            stamp = row.get(field)
            if stamp is not None and (
                isinstance(stamp, bool)
                or not isinstance(stamp, int | float)
                or not math.isfinite(stamp)
            ):
                raise ValueError(f"Invalid {field} timestamp for {key}")
        rows.append(row)
    return rows
