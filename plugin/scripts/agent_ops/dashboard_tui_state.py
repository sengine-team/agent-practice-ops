"""Terminal selection, filter, and detail state."""

from __future__ import annotations

import json
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import TypeGuard
from uuid import uuid4

VIEWS = ("overview", "work", "decisions", "usage")
DECISION_PAGE_SIZE = 50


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
    view: str = "decisions"
    focus: str = "list"
    selected_id: str | None = None
    selected_index: int = 0
    scroll: int = 0
    query: str = ""
    page: int = 0
    page_total: int | None = None
    filter_text: str | None = None
    detail: JsonMap | None = None
    detail_route: str | None = None
    detail_note: str = ""
    receipt_note: str = ""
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


def view_status(state: DashboardState) -> str:
    if state.filter_text is not None:
        return _filter_status(state.filter_text)
    if state.action is not None and not state.error:
        return f"Review {state.action.kind}. Ctrl+S confirms. Ctrl+B cancels."
    notice = " · ".join(filter(None, (state.detail_note, state.receipt_note)))
    return _page_status(state, state.error or notice)


def _filter_status(text: str) -> str:
    return f"Filter (text, id:ID, division=NAME, state=deferred): {text}"


def _page_status(state: DashboardState, notice: str) -> str:
    if state.view != "decisions" or state.page_total is None:
        return notice
    first = state.page * DECISION_PAGE_SIZE + 1 if state.page_total else 0
    last = min((state.page + 1) * DECISION_PAGE_SIZE, state.page_total)
    page = f"Decisions {first}-{last} of {state.page_total}"
    return " · ".join(value for value in (notice, page) if value)


def row_label(row: JsonMap) -> str:
    if "active_decision_id" in row:
        return f"Fleet: {row.get('counts')}"
    return _label_with_context(row, _label_value(row))


def _label_value(row: JsonMap) -> str:
    for key in ("label", "title", "question", "target_id", "id"):
        if value := row.get(key):
            return str(value)
    return str(row)


def _label_with_context(row: JsonMap, value: str) -> str:
    if "route" in row:
        keys = ("division", "repo", "state", "age")
    elif row.get("division") or row.get("priority"):
        keys = ("division", "priority", "state", "age")
    else:
        return value
    extra = (row.get(key) for key in keys)
    return " · ".join(str(part) for part in (value, *extra) if part)
