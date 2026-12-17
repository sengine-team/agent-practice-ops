"""Read bounded local evidence for Garden's selected usage sessions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.garden_usage_signals import Report, Request, Session, Window, identifier
from agent_ops.garden_usage_signals_claude import children
from agent_ops.garden_usage_signals_prompts import (
    inventory,
    loads,
    read_config,
    unique_loads,
)
from agent_ops.usage_event_fields import blocks, int_value, is_array, object_mapping
from agent_ops.usage_events_io import bounded_records

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.token_usage import SessionRecord

_LIMIT = 64


def _request(record: Mapping[str, object]) -> Request | None:
    usage = object_mapping(object_mapping(record.get("message")).get("usage"))
    native = object_mapping(usage.get("input_token_components"))
    basis, cache = (
        identifier(native.get("token_basis")),
        identifier(native.get("cache_treatment")),
    )
    denominator = int_value(native.get("input_tokens"))
    # Require a denominator on the same request and in the same provider token basis.
    fields = ("input_tokens",)
    if cache == "total":
        fields += ("cache_read_input_tokens", "cache_creation_input_tokens")
    reported = [int_value(usage.get(field)) for field in fields]
    bad_counts = any(value is None or value < 0 for value in reported)
    expected = sum(value for value in reported if value is not None)
    if bad_counts or not denominator or denominator != expected:
        return None
    request_id = identifier(record.get("requestId"))
    if (
        basis != "input_tokens"
        or cache not in ("uncached", "total")
        or not request_id
        or native.get("request_id") != request_id
    ):
        return None
    rows = _component_rows(native.get("rows"), denominator)
    return Request(basis, cache, denominator, rows) if rows else None


def _component_rows(raw: object, denominator: int) -> dict[str, int]:
    if not is_array(raw):
        return {}
    rows: dict[str, int] = {}
    totals: dict[str, int] = {}
    for component in blocks(raw):
        kind = identifier(component.get("kind"))
        name = identifier(component.get("name")) or (
            "input" if kind == "unallocated" else ""
        )
        value = int_value(component.get("input_tokens"))
        valid_label = name and kind in ("plugin", "skill", "unallocated")
        if not valid_label or value is None or value < 0:
            return {}
        key = f"{kind}/{name}"
        total = totals.get(kind, 0) + value
        if key in rows or total > denominator:
            return {}
        rows[key], totals[kind] = value, total
    return rows if len(rows) == len(raw) else {}


def _requests(
    records: Sequence[Mapping[str, object]], window: Window
) -> tuple[Request | None, ...]:
    requests: dict[str, Request | None] = {}
    for row in records:
        if row.get("type") != "assistant" or not window.eligible(row.get("timestamp")):
            continue
        request = (
            _request(row)
            if window.includes(Window.timestamp(row.get("timestamp")))
            else None
        )
        key = identifier(row.get("requestId")) or identifier(
            object_mapping(row.get("message")).get("id")
        )
        key = key or f"?{len(requests)}"
        requests[key] = request if requests.get(key, request) == request else None
    return tuple(requests.values())


def collect(
    sessions: Sequence[SessionRecord],
    window: Window,
    *,
    config_path: Path,
) -> Report:
    config, config_partial = read_config(config_path)
    files, inventory_partial = inventory(config)
    policies = {
        role: model
        for role, raw in object_mapping(config.get("claude_lighter_models")).items()
        if identifier(role)
        and (model := identifier(raw))
        and model.startswith(("claude-sonnet-", "claude-haiku-"))
    }
    observed: dict[str, Session] = {}
    for session in sessions:
        if session.session_key in observed:
            continue
        base = Session(session.session_key, session.division, session.host, True)
        observed[session.session_key] = base
        if (
            len(observed) > _LIMIT
            or session.host != "claude"
            or not session.transcript_path
        ):
            continue
        path = Path(session.transcript_path)
        records, partial = bounded_records(path)
        scoped_files = {
            f.path
            for f in files
            if (not f.scope or f.scope == session.division) and f.contained
        }
        agents, child_loads = children(
            path,
            records,
            window,
            partial=partial,
            prompt_files=scoped_files,
        )
        observed[session.session_key] = Session(
            base.key,
            base.division,
            base.host,
            partial,
            agents,
            _requests(records, window),
            unique_loads((*loads(records, window, scoped_files), *child_loads)),
        )
    return Report(
        window,
        tuple(observed.values()),
        files,
        policies,
        inventory_partial or config_partial,
    )
