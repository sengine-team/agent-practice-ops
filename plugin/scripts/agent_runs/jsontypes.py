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
