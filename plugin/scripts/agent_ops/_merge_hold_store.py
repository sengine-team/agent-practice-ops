"""Native merge hold records and their strict on-disk decoder."""

from __future__ import annotations

import json
from dataclasses import dataclass
from math import isfinite
from typing import TYPE_CHECKING, Literal, TypedDict

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from contextlib import AbstractContextManager
    from pathlib import Path


type Authority = Literal["owner", "lead"]
AUTHORITIES: tuple[Authority, ...] = ("owner", "lead")
_STORE = "merge-holds.json"
_RETIREMENT = "agent_ops.retirement.v1"


class HoldStoreError(RuntimeError):
    """``merge-holds.json`` exists but cannot be read."""


@dataclass(frozen=True)
class Hold:
    """One merge hold and, once released, who released it."""

    id: str
    key: str
    reason: str
    authority: Authority
    created: float
    source: str = "cli"
    detail: str = ""
    released: float | None = None
    released_by: str = ""
    release_note: str = ""
    action_receipts: tuple[dict[str, object], ...] = ()

    def describe(self) -> str:
        """Say what holds the merge and how to release it."""
        what = f"{self.reason}: {self.detail}" if self.detail else self.reason
        if self.source == "receipt":
            return what
        if self.source == "store":
            return f"merge holds {what}"
        return (
            f"merge hold {self.id} on {self.key} ({what}); {self.authority} "
            f"releases it with agent-ops hold release {self.id}"
        )


def store_path(state_dir: Path | None = None) -> Path:
    return (divisions.state_path() if state_dir is None else state_dir) / _STORE


def hold_lock(path: Path) -> AbstractContextManager[None]:
    return divisions.file_lock(path)


def _decode(row: JsonObject) -> Hold | None:
    text = {k: v for k, v in row.items() if isinstance(v, str)}
    created, released = row.get("created"), row.get("released")
    authority = text.get("authority", "")
    receipts = row.get("action_receipts", [])
    if not is_list(receipts):
        return None
    objects = tuple(item for item in receipts if isinstance(item, JsonObject))
    if len(objects) != len(receipts):
        return None
    if not all(map(text.get, ("id", "key", "reason"))):
        return None
    if authority not in AUTHORITIES or not isinstance(created, int | float):
        return None
    return Hold(
        text["id"],
        text["key"],
        text["reason"],
        "owner" if authority == "owner" else "lead",
        float(created),
        text.get("source", "cli"),
        text.get("detail", ""),
        float(released) if isinstance(released, int | float) else None,
        text.get("released_by", ""),
        text.get("release_note", ""),
        objects,
    )


def _unique_object(pairs: Sequence[tuple[str, object]]) -> JsonObject:
    obj = JsonObject(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate hold ledger key")
    return obj


def _has_boolean_timestamp(row: JsonObject) -> bool:
    return any(isinstance(row.get(field), bool) for field in ("created", "released"))


def read_store(path: Path, *, exact: bool = False) -> list[Hold]:
    """Read ``path`` as merge holds. Unreadable contents raise ``HoldStoreError``."""
    try:
        raw = path.read_text(encoding="utf-8").strip()
        rows: object = json.loads(
            raw or "[]", object_pairs_hook=_unique_object if exact else JsonObject
        )
    except FileNotFoundError:
        return []
    except ValueError as exc:
        raise HoldStoreError(f"{path} is unreadable; fix or remove it.") from exc
    if not is_list(rows):
        raise HoldStoreError(f"{path} is unreadable; fix or remove it.")
    holds = [
        hold
        for row in rows
        if isinstance(row, JsonObject)
        and not (exact and _has_boolean_timestamp(row))
        and (hold := _decode(row)) is not None
    ]
    if len({hold.id for hold in holds}) != len(rows):
        raise HoldStoreError(f"{path} is unreadable; fix or remove it.")
    return holds


def load_holds(state_dir: Path | None = None) -> list[Hold]:
    """Every hold, open and released, oldest first."""
    return read_store(store_path(state_dir))


class RetirementExpectation(TypedDict):
    hold_id: str
    repo: str
    retired_tip: str
    replacement_id: str
    landed_oid: str
    archive_ref: str


def retirement_evidence(
    path: Path, predecessor: str, expected: Mapping[str, RetirementExpectation]
) -> Literal["unlisted", "verified", "unavailable"]:
    """Read exact evidence for an independently listed predecessor without writing."""
    pin = expected.get(predecessor)
    if pin is None:
        return "unlisted"
    try:
        holds = read_store(path, exact=True)
    except (HoldStoreError, OSError, OverflowError, RecursionError):
        return "unavailable"
    evidence = dict(pin, predecessor=predecessor, archive_oid=pin["retired_tip"])
    matches = [
        (hold, raw)
        for hold in holds
        for raw in hold.action_receipts
        if _RETIREMENT in raw
        and _names_predecessor(hold, raw[_RETIREMENT], predecessor, pin["hold_id"])
    ]
    if len(matches) != 1:
        return "unavailable"
    [(hold, raw)] = matches
    if raw != {"receipt": {}, _RETIREMENT: evidence} or hold.released is None:
        return "unavailable"
    row = (hold.id, hold.key, hold.authority, hold.source, hold.reason)
    pinned_row = (
        pin["hold_id"],
        predecessor,
        "lead",
        pin["replacement_id"],
        f"superseded by {pin['replacement_id']}",
    )
    return (
        "verified"
        if all(
            (
                row == pinned_row,
                isfinite(hold.created),
                isfinite(hold.released),
                hold.released >= hold.created,
                hold.released_by.strip(),
            )
        )
        else "unavailable"
    )


def _names_predecessor(
    hold: Hold, evidence: object, predecessor: str, hold_id: str
) -> bool:
    return any(
        (
            hold.id == hold_id,
            hold.key == predecessor,
            isinstance(evidence, JsonObject)
            and evidence.get("predecessor") == predecessor,
        )
    )
