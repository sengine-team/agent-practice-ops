"""Narrow what ``json.loads`` returns without ``cast``.

Pass ``object_pairs_hook=JsonObject`` to ``json.loads`` and every JSON object
comes back as a ``JsonObject``, so ``isinstance`` narrows it to a mapping of
``str`` to ``object``. ``is_list`` does the same for JSON arrays.
"""

from __future__ import annotations

import json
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


def walky_target_address(stdout: str, names: frozenset[str], label: str = "") -> str:
    """Extract a WalkyTalky target address from ``collie walky who --json``."""
    parsed = loads_object(stdout)
    rows = (parsed.get("targets") or parsed.get("entries")) if parsed else None
    for row in rows if is_list(rows) else ():
        if not isinstance(row, JsonObject):
            continue
        sp = row.get("space")
        sp_hit = isinstance(sp, JsonObject) and bool(label) and label in sp.values()
        addr = row.get("address")
        if (sp_hit or row.get("agent_name") in names or row.get("name") in names) and (
            isinstance(addr, str) and addr
        ):
            return addr
    return ""
