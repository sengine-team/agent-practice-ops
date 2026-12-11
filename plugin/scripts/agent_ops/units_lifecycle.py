"""Unit claimability, restoration, blocking, and consult lifecycle operations."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from agent_ops import ledger
from agent_ops.runs import atomic_write, file_lock, log_event
from agent_ops.tiers import is_read_only_mode
from agent_ops.units_codec import Approval, Units, skeleton_merged, units_json
from agent_ops.units_store import (
    load_approval,
    load_done,
    load_units,
    units_at,
    units_dir,
    units_path,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

    from agent_ops.unit_rows import UnitStatus

ConsultVerdict = Literal["approve", "block"]


def skeleton_open(
    units: Units, now: float, approval: Approval, merged: Collection[str]
) -> bool:
    """Whether units beyond the skeleton may be claimed after it is merged."""
    _ = (now, approval)
    return skeleton_merged(units, merged)


def satisfied_deps(
    units: Units, merged: Collection[str], done: Collection[str] = ()
) -> frozenset[str]:
    """Units that satisfy ``depends_on``: merged writable units plus done
    read-only units (which produce findings rather than merge commits)."""
    ready = set(merged)
    for unit in units.units:
        if is_read_only_mode(unit.mode) and unit.id in done:
            ready.add(unit.id)
    return frozenset(ready)


def claimable(
    units: Units,
    now: float,
    approval: Approval | None,
    merged: Collection[str],
    done: Collection[str] = (),
) -> list[str]:
    """The ids of units that may be claimed now, in plan order.

    ``merged`` is ``integration.merged_units``'s result. Writable units must
    be merged before dependents start; read-only units satisfy dependencies
    once they have a passing ``units done`` record in ``done``. Nothing is
    claimable before approval. Units that are not the skeleton wait until
    every skeleton unit is satisfied.
    """
    if approval is None:
        return []
    finished = satisfied_deps(units, merged, done)
    open_rest = skeleton_open(units, now, approval, finished)
    return [
        unit.id
        for unit in units.units
        if unit.status == "todo"
        and all(need in finished for need in unit.depends_on)
        and (unit.skeleton or open_rest)
    ]


def _restored_status(
    unit_id: str,
    done: frozenset[str],
    claimed: Collection[str],
    previous: Mapping[str, str],
) -> UnitStatus:
    if unit_id in done:
        return "done"
    if unit_id in claimed:
        return "claimed"
    return "blocked" if previous.get(unit_id) == "blocked" else "todo"


def restore_units(repo: Path, run_id: str, claimed: Collection[str]) -> Units | None:
    """Rewrite ``units.json`` from the approved copy; None before approval.

    A unit is ``done`` only with a passing ``units done`` record, and
    ``claimed`` only when it is in ``claimed``, the units with a live claim
    file. Any other unit keeps a current ``blocked`` status, or is ``todo``.
    """
    approval = load_approval(run_id)
    path = units_path(repo, run_id)
    if approval is None or path is None:
        return None
    done = load_done(run_id, approval)
    with file_lock(path):
        current = units_at(path)
        previous = {u.id: u.status for u in current.units} if current else {}
        rows = [
            replace(unit, status=_restored_status(unit.id, done, claimed, previous))
            for unit in approval.units.units
        ]
        restored = replace(approval.units, units=rows)
        atomic_write(path, units_json(restored))
    log_event("units-restored", run=run_id)
    return restored


@dataclass(frozen=True)
class ConsultRuling:
    """One consult verdict bound to a unit and timestamp."""

    unit_id: str
    verdict: ConsultVerdict
    by: str
    now: float
    note: str = ""


@dataclass(frozen=True)
class BlockRequest:
    """One block action against a unit."""

    unit_id: str
    reason: str
    by: str
    now: float
    consult: bool = False


def _transition_status(
    repo: Path,
    run_id: str,
    unit_id: str,
    new_status: UnitStatus,
    *,
    only_from: UnitStatus | None = None,
) -> tuple[UnitStatus, Path] | None:
    path = units_path(repo, run_id)
    folder = units_dir(repo, run_id)
    if path is None or folder is None:
        return None
    with file_lock(path):
        found = load_units(repo, run_id)
        row = next((u for u in found.units if u.id == unit_id), None) if found else None
        if found is None or row is None:
            return None
        before = row.status
        if only_from is not None and before != only_from:
            return before, folder
        row.status = new_status
        atomic_write(path, units_json(found))
    return before, folder


def block_unit(repo: Path, run_id: str, req: BlockRequest) -> UnitStatus | None:
    """Mark ``req.unit_id`` blocked under the units lock and log the reason."""
    done = _transition_status(repo, run_id, req.unit_id, "blocked")
    if done is None:
        return None
    before, folder = done
    ledger.append(
        folder,
        "consult-block" if req.consult else "blocked",
        req.now,
        unit=req.unit_id,
        by=req.by,
        reason=req.reason,
        text=req.reason,
    )
    return before


def unblock(
    repo: Path, run_id: str, unit_id: str, by: str, now: float
) -> UnitStatus | None:
    """Put a ``blocked`` unit back to ``todo`` under the units lock, and note
    it in the ledger. Returns the unit's status before, or None for unknown."""
    done = _transition_status(repo, run_id, unit_id, "todo", only_from="blocked")
    if done is None:
        return None
    before, folder = done
    if before == "blocked":
        ledger.append(folder, "unblock", now, unit=unit_id, by=by)
        log_event("unit-unblocked", run=run_id, unit=unit_id, by=by)
    return before


def set_status(repo: Path, run_id: str, unit_id: str, status: UnitStatus) -> bool:
    """Change one unit's status under the units lock; False when it is unknown."""
    path = units_path(repo, run_id)
    if path is None:
        return False
    with file_lock(path):
        units = load_units(repo, run_id)
        if units is None:
            return False
        for unit in units.units:
            if unit.id == unit_id:
                unit.status = status
                atomic_write(path, units_json(units))
                return True
    return False
