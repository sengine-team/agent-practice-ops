"""Merge live owner-action details into dashboard read envelopes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeIs

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.dashboard_http_actions import ActionGateway
    from agent_ops.dashboard_http_routes import Route

type Read = Callable[
    [str, str | None, Mapping[str, str], float], dict[str, object] | None
]


@dataclass(frozen=True)
class DetailContext:
    read: Read
    actions: ActionGateway | None
    filters: Mapping[str, str]
    now: float


def _mapping(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def live_detail(
    context: DetailContext, data: dict[str, object] | None, route: Route
) -> dict[str, object] | None:
    if context.actions is None:
        return data
    detail = (
        context.actions.detail(route.view, route.target)
        if route.target is not None
        else None
    )
    if data is None and detail is not None:
        data = context.read(route.view, None, context.filters, context.now)
        if data is not None:
            data["data"] = detail
    if data is not None and detail is not None:
        current = data.get("data")
        if not _mapping(current):
            return None
        observed_item = current.get("item")
        live_item = detail.get("item")
        if _mapping(observed_item) and _mapping(live_item):
            detail = {**detail, "item": {**observed_item, **live_item}}
        data["data"] = {**current, **detail}
    if data is not None and isinstance(capabilities := data.get("capabilities"), dict):
        data["capabilities"] = {**capabilities, "writes": True}
    return data
