"""Read run-unit ledger, approval, and completion state for ``agent-ops clean``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import clean_idle_store, clean_sessions
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from pathlib import Path

_READ_ONLY_MODES = frozenset({"consult", "research", "review", "garden"})
_field = clean_idle_store.field


def _unit_row(obj: JsonObject | None, unit_id: str) -> JsonObject | None:
    rows = obj.get("units") if obj is not None else None
    if not is_list(rows):
        return None
    for row in rows:
        if isinstance(row, JsonObject) and _field(row, "id") == unit_id:
            return row
    return None


def _merge_entry(
    entry: JsonObject, default_ref: str, plan_sha: str
) -> tuple[str, str] | None:
    commit = _field(entry, "commit")
    if not commit:
        return None
    if "target_ref" not in entry:
        return commit, default_ref
    target = _field(entry, "target_ref")
    checks = (
        bool(plan_sha),
        _field(entry, "plan_sha") == plan_sha,
        target.startswith("refs/heads/"),
    )
    return (commit, target) if all(checks) else None


def _ledger_merge(
    store: Path, run_id: str, unit_id: str, plan_sha: str
) -> tuple[str, str] | None:
    try:
        lines = (store / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    default_ref = f"refs/heads/run/{run_id}/integration"
    latest: tuple[str, str] | None = None
    for line in lines:
        entry = loads_object(line)
        if entry is None or _field(entry, "unit") != unit_id:
            continue
        kind = _field(entry, "kind")
        if kind in ("blocked", "consult-block"):
            latest = None
        elif kind == "merged":
            latest = _merge_entry(entry, default_ref, plan_sha) or latest
    return latest


def _read_only_done(
    state_dir: Path, run_id: str, unit_id: str, app_unit: JsonObject | None
) -> bool:
    if app_unit is None:
        return False
    done = clean_sessions.read_obj(state_dir / "runs" / run_id / "done.json")
    rec = done.get(unit_id) if done is not None else None
    if not isinstance(rec, JsonObject):
        return False
    return all(
        (
            _field(app_unit, "mode") in _READ_ONLY_MODES,
            type(rec.get("exit")) is int,
            rec.get("exit") == 0,
            rec.get("check") == app_unit.get("check"),
        )
    )


def unit_completion(
    state_dir: Path, store: Path, run_id: str, unit_id: str
) -> tuple[str, str] | None:
    """Return ``(merge_commit, target_ref)`` for a merged or completed read-only unit."""
    u_row = _unit_row(clean_sessions.read_obj(store / "units.json"), unit_id)
    u_status = _field(u_row, "status")
    if u_row is None or u_status in ("claimed", "blocked"):
        return None
    app = clean_sessions.read_obj(state_dir / "runs" / run_id / "approval.json")
    units_obj = app.get("units") if app is not None else None
    app_unit = _unit_row(
        units_obj if isinstance(units_obj, JsonObject) else None, unit_id
    )
    if merged := _ledger_merge(store, run_id, unit_id, _field(app, "plan_sha")):
        return merged
    if u_status == "done" and _read_only_done(state_dir, run_id, unit_id, app_unit):
        return "", f"refs/heads/run/{run_id}/integration"
    return None
