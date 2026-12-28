"""Strictly read retained dashboard receipts from decision ledgers."""

from __future__ import annotations

import json
from datetime import datetime
from itertools import chain
from typing import TYPE_CHECKING, Literal

from agent_ops import decision_records as dr
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping

type RouteState = Literal["recorded", "routed", "acknowledged"]


def stored(value: object) -> JsonObject | None:
    if not isinstance(value, JsonObject):
        return None
    receipt = value.get("receipt")
    fields = ("request_id", "kind", "target_id", "committed_at", "result_id", "state")
    return (
        value
        if isinstance(value.get("fingerprint"), str)
        and isinstance(receipt, JsonObject)
        and all(isinstance(receipt.get(name), str) for name in fields)
        else None
    )


def find(request_id: str) -> tuple[JsonObject, RouteState] | None:
    """Return one immutable receipt and its independently advancing route state."""
    paths = (
        dr.path_for_decisions(),
        dr.path_for_decisions().parent / "archive" / "decisions.jsonl",
    )
    for row in chain.from_iterable(map(dr.strict_rows, paths)):
        records = row.get("dashboard_receipts")
        if not isinstance(records, JsonObject) or request_id not in records:
            continue
        if (found := stored(records[request_id])) is None:
            raise dr.DecisionSourceUnavailable("The dashboard receipt is corrupt")
        dispositions = row.get("dashboard_dispositions")
        entry = (
            dispositions.get(request_id)
            if isinstance(dispositions, JsonObject)
            else None
        )
        if isinstance(entry, JsonObject):
            return found, _routing_state(entry, "handoff_id")
        return found, _routing_state(row, "route_receipt")
    return None


def _routing_state(row: JsonObject, route_key: str) -> RouteState:
    if row.get("acknowledged") is not None:
        return "acknowledged"
    if isinstance(route := row.get(route_key), str) and route:
        return "routed"
    return "recorded"


def append(row: JsonObject, receipt: Mapping[str, object]) -> tuple[float, JsonObject]:
    """Append the validated receipt to this row and return its commit timestamp."""
    decoded: object = json.loads(json.dumps(receipt), object_pairs_hook=JsonObject)
    parsed = stored(decoded)
    if parsed is None or not isinstance(body := parsed.get("receipt"), JsonObject):
        raise dr.DecisionSourceUnavailable("Invalid dashboard receipt")
    if body.get("target_id") != row.get("id"):
        raise dr.DecisionSourceUnavailable(
            "Dashboard receipt target differs from decision"
        )
    request_id, committed = str(body["request_id"]), str(body["committed_at"])
    at = datetime.fromisoformat(committed).timestamp()
    records = row.get("dashboard_receipts")
    if records is None:
        records = JsonObject()
        row["dashboard_receipts"] = records
    if not isinstance(records, JsonObject) or request_id in records:
        raise dr.DecisionSourceUnavailable("Invalid decision receipt ledger")
    records[request_id] = parsed
    return at, body
