"""Persist and reconcile worker slots against the claim ledger."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from agent_ops import ledger, paths, unit_scope
from agent_ops.jsontypes import JsonObject
from agent_ops.unit_scope import record, require
from agent_ops.worker_slot_identity import exited

SLOTS = "worker-slots.json"


def pending(run_id: str, folder: Path) -> set[str]:
    """Advisory count for ticks. The locked admission repeats this decision."""
    data = record(paths.run_dir(run_id) / SLOTS)
    if data is None:
        require(not occupied(run_id), "worker inventory missing")
        return set()
    rows = data.get("slots")
    if not isinstance(rows, JsonObject):
        raise ValueError("invalid worker inventory")
    return {
        key
        for key, slot in rows.items()
        if not isinstance(slot, JsonObject) or not drained(folder, key, slot)
    }


def can_release(run_id: str, unit: str, holder: str) -> bool:
    """An idle inventory row alone cannot cancel an admitted worker."""
    try:
        data = record(paths.run_dir(run_id) / SLOTS)
        if data is None:
            return not occupied(run_id)
        rows = data.get("slots")
        if not isinstance(rows, JsonObject):
            return False
        slot = rows.get(unit)
        return slot is None or (
            isinstance(slot, JsonObject)
            and slot.get("holder") == holder
            and _finished(slot)
        )
    except (ValueError, OSError):
        return False


def drained(folder: Path, key: str, slot: JsonObject) -> bool:
    return _finished(slot) and not (folder / "claims" / f"{key}.json").exists(
        follow_symlinks=False
    )


def _finished(slot: JsonObject) -> bool:
    identity = slot.get("process")
    return bool(
        isinstance(identity, str)
        and identity
        and slot.get("phase") == "active"
        and slot.get("tools") == []
        and exited(identity)
    )


def occupied(run_id: str) -> bool:
    data = record(paths.run_dir(run_id) / SLOTS)
    if data is None:
        return (
            record((paths.run_dir(run_id) / SLOTS).with_suffix(".required")) is not None
        )
    return data.get("slots") != {}


def save(path: Path, data: JsonObject) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            _ = stream.write(unit_scope.encode(data))
            stream.flush()
            os.fsync(stream.fileno())
        _ = Path(name).replace(path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def account(
    slots: JsonObject, retired: JsonObject, folder: Path, writable: set[str]
) -> None:
    retired_units: set[str] = set()
    for row_data in retired.values():
        if (
            not isinstance(row_data, JsonObject)
            or not row_data.get("unit")
            or not row_data.get("process")
        ):
            raise ValueError("bad retirement evidence")
        retired_units.add(str(row_data["unit"]))
    for entry in ledger.read(folder):
        key = entry.fields.get("unit")
        if (
            entry.kind in {"spawn", "claim", "takeover"}
            and isinstance(key, str)
            and key in writable
        ):
            require(
                key in slots or key in retired_units, "unaccounted worker in ledger"
            )
    for path in (folder / "claims").glob("*.json"):
        if path.stem not in writable:
            continue
        claim = record(path)
        slot = slots.get(path.stem)
        require(
            claim
            and isinstance(slot, JsonObject)
            and claim.get("holder") == slot.get("holder"),
            "unaccounted worker claim",
        )
