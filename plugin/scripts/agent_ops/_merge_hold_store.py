"""Native merge hold records and their strict on-disk decoder."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from pathlib import Path


type Authority = Literal["owner", "lead"]
AUTHORITIES: tuple[Authority, ...] = ("owner", "lead")
_STORE = "merge-holds.json"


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
    if not is_list(receipts) or not all(
        isinstance(item, JsonObject) for item in receipts
    ):
        return None
    if not (text.get("id") and text.get("key") and text.get("reason")):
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
        tuple(item for item in receipts if isinstance(item, JsonObject)),
    )


def read_store(path: Path) -> list[Hold]:
    """Read ``path`` as merge holds. Unreadable contents raise ``HoldStoreError``."""
    try:
        raw = path.read_text(encoding="utf-8").strip()
        rows: object = json.loads(raw or "[]", object_pairs_hook=JsonObject)
    except FileNotFoundError:
        return []
    except ValueError as exc:
        raise HoldStoreError(f"{path} is unreadable; fix or remove it.") from exc
    if not is_list(rows):
        raise HoldStoreError(f"{path} is unreadable; fix or remove it.")
    holds = [
        hold
        for row in rows
        if isinstance(row, JsonObject) and (hold := _decode(row)) is not None
    ]
    if len(holds) != len(rows) or len({hold.id for hold in holds}) != len(holds):
        raise HoldStoreError(f"{path} is unreadable; fix or remove it.")
    return holds


def load_holds(state_dir: Path | None = None) -> list[Hold]:
    """Every hold, open and released, oldest first."""
    return read_store(store_path(state_dir))
