"""Narrow JSON values for maintenance reads without ``cast``."""

from __future__ import annotations

import json
from typing import TypeGuard


class JsonMap(dict[str, object]):
    """A JSON object whose values are already ``object``."""


def read_value(text: str) -> object:
    """Decode JSON text. Arrays stay lists and objects become ``JsonMap``."""
    try:
        return json.loads(text, object_pairs_hook=JsonMap)
    except ValueError as exc:
        raise ValueError("invalid JSON") from exc


def as_map(value: object, name: str) -> JsonMap:
    """Return ``value`` when it is a JSON object."""
    if not isinstance(value, JsonMap):
        raise ValueError(f"{name} must be a JSON object")
    return value


def is_object_dict(value: object) -> TypeGuard[dict[str, object]]:
    """Narrow a JSON or TOML object. Those formats use string keys."""
    return isinstance(value, dict)


def is_object_list(value: object) -> TypeGuard[list[object]]:
    """Narrow a JSON array or TOML array."""
    return isinstance(value, list)


def as_list(value: object, name: str) -> list[object]:
    """Return ``value`` when it is a JSON array."""
    if not is_object_list(value):
        raise ValueError(f"{name} must be a JSON array")
    return value


def text_field(obj: JsonMap, key: str) -> str:
    """Return a string field."""
    value = obj.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def int_field(obj: JsonMap, key: str) -> int:
    """Return an integer field, rejecting booleans."""
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value
