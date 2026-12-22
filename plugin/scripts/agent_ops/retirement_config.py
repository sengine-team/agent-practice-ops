"""Which dispatches this machine's config retires, and which stay fenced.

The retirement tables are in agent-ops ``config.toml``::

    [retirement.pins.<dispatch-id>]
    hold_id = "..."
    repo = "..."
    retired_tip = "..."
    replacement_id = "..."
    landed_oid = "..."
    archive_ref = "..."
    [retirement.authorizations]
    <dispatch-id> = ["<drain brief>", "<lead brief>", "<expert brief>"]

Both are empty by default. A table that cannot be read in full lists nothing to
retire, and every dispatch with supersession evidence stays fenced.

A missing file or a removed entry is a valid empty table: it lifts that fence
without any message, unless the retirement already wrote its journal.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol, TypedDict, TypeGuard

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path


class RetirementExpectation(TypedDict):
    hold_id: str
    repo: str
    retired_tip: str
    replacement_id: str
    landed_oid: str
    archive_ref: str


class LedgerRow(Protocol):
    """The merge hold fields that show a dispatch was superseded."""

    @property
    def key(self) -> str: ...
    @property
    def authority(self) -> str: ...
    @property
    def reason(self) -> str: ...
    @property
    def released(self) -> float | None: ...
    @property
    def action_receipts(self) -> tuple[dict[str, object], ...]: ...


type LedgerReader = Callable[[Path], Sequence[LedgerRow]]


@dataclass(frozen=True)
class RetirementTable:
    pins: Mapping[str, RetirementExpectation] = field(
        default_factory=dict[str, RetirementExpectation]
    )
    authorizations: Mapping[str, tuple[str, str, str]] = field(
        default_factory=dict[str, tuple[str, str, str]]
    )
    error: str = ""


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _table(value: object) -> JsonObject:
    if not _is_table(value):
        raise ValueError("not a table")
    return JsonObject(value)


def _text(row: JsonObject, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _pin(value: object) -> RetirementExpectation:
    row = _table(value)
    if set(row) ^ set(RetirementExpectation.__required_keys__):
        raise ValueError("a pin needs exactly the six retirement keys")
    return RetirementExpectation(
        hold_id=_text(row, "hold_id"),
        repo=_text(row, "repo"),
        retired_tip=_text(row, "retired_tip"),
        replacement_id=_text(row, "replacement_id"),
        landed_oid=_text(row, "landed_oid"),
        archive_ref=_text(row, "archive_ref"),
    )


def _authorization(value: object) -> tuple[str, str, str]:
    if not is_list(value):
        raise ValueError("an authorization is a list")
    drained, lead, expert = (_text(JsonObject(id=item), "id") for item in value)
    return drained, lead, expert


def _parse(value: object) -> RetirementTable:
    table = _table(value)
    if set(table) - {"pins", "authorizations"}:
        raise ValueError("unknown retirement key")
    pins = _table(table.get("pins", {}))
    approved = _table(table.get("authorizations", {}))
    return RetirementTable(
        {ident: _pin(row) for ident, row in pins.items()},
        {ident: _authorization(row) for ident, row in approved.items()},
    )


def _broken(path: Path, exc: Exception) -> RetirementTable:
    error = f"{path}: {exc}"
    log_event("config-error", key="retirement", error=error)
    return RetirementTable(error=error)


@lru_cache(maxsize=1)
def _read_table(path: Path, _stamp: tuple[int, int, int]) -> RetirementTable:
    """Parse once per file generation, so a broken table is logged once."""
    try:
        raw: dict[str, object] = tomllib.loads(path.read_text(encoding="utf-8"))
        return _parse(raw.get("retirement", {}))
    except (OSError, ValueError) as exc:
        return _broken(path, exc)


def retirement_table() -> RetirementTable:
    path = divisions.config_path()
    try:
        info = path.stat()
    except FileNotFoundError:
        return RetirementTable()
    except OSError as exc:
        return _broken(path, exc)
    return _read_table(path, (info.st_ino, info.st_mtime_ns, info.st_ctime_ns))


@lru_cache(maxsize=1)
def _superseded_ids(
    path: Path, _stamp: tuple[int, int, int], read: LedgerReader
) -> frozenset[str]:
    return frozenset(
        row.key.removeprefix("dispatch/")
        for row in read(path)
        if row.authority == "lead"
        and row.reason.startswith("superseded by ")
        and (row.released is None or row.action_receipts)
    )


def _superseded(ident: str, ledger: Path, read: LedgerReader) -> bool:
    """Ledger evidence that ``ident`` may be fenced; an unreadable ledger counts."""
    try:
        info = ledger.stat()
        stamp = info.st_ino, info.st_mtime_ns, info.st_ctime_ns
        return ident in _superseded_ids(ledger, stamp, read)
    except FileNotFoundError:
        return False
    except (RuntimeError, OSError, UnicodeError):
        return True


def is_fenced(ident: str, ledger: Path, read: LedgerReader) -> bool:
    """Listed for retirement, already started, or unknowable and superseded."""
    table = retirement_table()
    # The journal outlives its config entry, so removing the entry lifts nothing.
    journal = divisions.state_path() / f"retirement-{ident}.json"
    return (
        ident in table.pins
        or journal.is_file()
        or (bool(table.error) and _superseded(ident, ledger, read))
    )
