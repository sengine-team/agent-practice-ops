"""Dashboard v1 route shapes and strict query parameter parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl

_DETAILS = frozenset(
    {"divisions", "workers", "runs", "dispatches", "queue", "decisions", "holds"}
)
_DIVISION_FILTER = _DETAILS - {"holds"}
_USAGE_FILTERS = frozenset(
    {"window", "group", "division", "repo", "role", "model", "limit"}
)
_USAGE_GROUPS = frozenset(
    {"role", "model", "role_model", "plugin", "skill", "tool", "context"}
)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}", re.ASCII)


@dataclass(frozen=True)
class Route:
    view: str
    target: str | None = None

    def fields(self) -> frozenset[str]:
        if self.target is not None or self.view == "overview":
            return frozenset()
        if self.view == "usage":
            return _USAGE_FILTERS
        if self.view == "decisions":
            return frozenset({"q", "limit", "offset", "division", "state"})
        return frozenset(
            {"q", "limit", "division"}
            if self.view in _DIVISION_FILTER
            else {"q", "limit"}
        )


def route_for(path: str) -> Route | None:
    parts = path.removeprefix("/api/v1/").split("/")
    view = parts[0]
    if len(parts) == 1 and view in _DETAILS | {"overview", "usage"}:
        return Route(view)
    if len(parts) == 2 and view in _DETAILS and _ID.fullmatch(parts[1]):
        return Route(view, parts[1])
    return None


def _valid_value(key: str, value: str) -> bool:
    if key == "limit":
        return (
            value.isascii()
            and value.isdecimal()
            and len(value) <= 3
            and 1 <= int(value) <= 100
        )
    if key == "offset":
        return value.isascii() and value.isdecimal() and len(value) <= 9
    if key == "state":
        return value in {"pending", "deferred", "triage"}
    if key == "window":
        return value in {"6h", "24h", "7d"}
    if key == "group":
        return value in _USAGE_GROUPS
    return len(value) <= 128 and all(character.isprintable() for character in value)


def parse_filters(route: Route, query: object) -> dict[str, str]:
    if not isinstance(query, str) or len(query) > 4096:
        raise ValueError("invalid query length")
    if re.search(r"%(?![0-9a-fA-F]{2})", query):
        raise ValueError("invalid query escape")
    allowed = route.fields()
    result: dict[str, str] = {}
    for key, value in parse_qsl(
        query,
        keep_blank_values=True,
        strict_parsing=True,
        errors="strict",
        max_num_fields=8,
    ):
        if key not in allowed or key in result or not _valid_value(key, value):
            raise ValueError("invalid query field")
        result[key] = value
    return result
