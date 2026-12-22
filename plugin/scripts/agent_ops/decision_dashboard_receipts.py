"""Strictly read retained dashboard receipts from decision ledgers."""

from __future__ import annotations

import json
from datetime import datetime
from itertools import chain
from typing import TYPE_CHECKING, Literal

from agent_ops import decision_records as dr
from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

type RouteState = Literal["recorded", "routed", "acknowledged"]


class DecisionSourceUnavailable(OSError):
    """The live decision source or a retained receipt cannot be read safely."""


def strict_rows(path: Path) -> list[JsonObject]:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError) as exc:
        raise DecisionSourceUnavailable("The decision ledger is unavailable") from exc
    if path.suffix == ".json":
        try:
            raw = json.loads(content, object_pairs_hook=JsonObject)
        except json.JSONDecodeError as exc:
            raise DecisionSourceUnavailable("The decision ledger is corrupt") from exc
        if not is_list(raw) or not all(isinstance(row, JsonObject) for row in raw):
            raise DecisionSourceUnavailable("The decision ledger is corrupt")
        return [row for row in raw if isinstance(row, JsonObject)]
    rows: list[JsonObject] = []
    for line in content.splitlines():
        if not line.strip():
            continue
        if (row := loads_object(line)) is None:
            raise DecisionSourceUnavailable("The decision archive is corrupt")
        rows.append(row)
    return rows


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
        divisions.state_path() / "archive" / "decisions.jsonl",
    )
    for row in chain.from_iterable(map(strict_rows, paths)):
        records = row.get("dashboard_receipts")
        if not isinstance(records, JsonObject) or request_id not in records:
            continue
        if (found := stored(records[request_id])) is None:
            raise DecisionSourceUnavailable("The dashboard receipt is corrupt")
        return found, _routing_state(row)
    return None


def _routing_state(row: JsonObject) -> RouteState:
    if row.get("acknowledged") is not None:
        return "acknowledged"
    if isinstance(route := row.get("route_receipt"), str) and route:
        return "routed"
    return "recorded"


def append(row: JsonObject, receipt: Mapping[str, object]) -> float:
    """Append the validated receipt to this row and return its commit timestamp."""
    decoded: object = json.loads(json.dumps(receipt), object_pairs_hook=JsonObject)
    parsed = stored(decoded)
    if parsed is None or not isinstance(body := parsed.get("receipt"), JsonObject):
        raise DecisionSourceUnavailable("Invalid dashboard receipt")
    if body.get("target_id") != row.get("id"):
        raise DecisionSourceUnavailable(
            "Dashboard receipt target differs from decision"
        )
    request_id, committed = str(body["request_id"]), str(body["committed_at"])
    at = datetime.fromisoformat(committed).timestamp()
    records = row.get("dashboard_receipts")
    if records is None:
        records = JsonObject()
        row["dashboard_receipts"] = records
    if not isinstance(records, JsonObject) or request_id in records:
        raise DecisionSourceUnavailable("Invalid decision receipt ledger")
    records[request_id] = parsed
    return at


def current_rows() -> list[JsonObject]:
    """Read the active decision ledger without accepting a corrupt empty result."""
    return strict_rows(dr.path_for_decisions())
