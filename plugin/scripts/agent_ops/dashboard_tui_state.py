"""Terminal selection, filter, and detail state."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TypeGuard

VIEWS = ("overview", "work", "decisions", "usage")


class JsonMap(dict[str, object]):
    """Object returned by the JSON decoder, including nested objects."""


@dataclass
class DashboardState:
    view: str = "overview"
    focus: str = "list"
    selected_id: str | None = None
    selected_index: int = 0
    scroll: int = 0
    query: str = ""
    filter_text: str | None = None
    detail: JsonMap | None = None
    detail_note: str = ""
    error: str = ""
    sources: JsonMap = field(default_factory=JsonMap)


def identifier(row: JsonMap) -> str | None:
    value = row.get("id")
    if isinstance(value, str):
        return value
    key = row.get("key")
    return json.dumps(key, sort_keys=True) if key is not None else None


def mapping(value: object) -> JsonMap:
    return value if isinstance(value, JsonMap) else JsonMap()


def is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)
