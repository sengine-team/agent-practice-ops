"""Terminal selection, filter, and detail state."""

from __future__ import annotations

import json
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import TypeGuard
from uuid import uuid4

VIEWS = ("overview", "work", "decisions", "usage")


class JsonMap(dict[str, object]):
    """Object returned by the JSON decoder, including nested objects."""


@dataclass
class ActionDraft:
    kind: str
    target_id: str
    revision: str
    field: str
    value: str = ""
    request_id: str = dataclass_field(default_factory=lambda: str(uuid4()))
    attempted: bool = False
    rejected: bool = False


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
    detail_route: str | None = None
    detail_note: str = ""
    error: str = ""
    sources: JsonMap = dataclass_field(default_factory=JsonMap)
    action: ActionDraft | None = None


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
