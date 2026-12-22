"""Data models, JSON codec, and pure unit predicates for parallel runs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import run_policy
from agent_ops.tiers import (
    DEFAULT_IRREVERSIBILITY,
    DEFAULT_MODE,
    DEFAULT_TIER,
    parse_irreversibility,
    parse_mode,
    parse_tier,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

    from agent_ops.run_policy import RunPolicy
    from agent_ops.unit_rows import Unit, UnitStatus

STATUSES: tuple[UnitStatus, ...] = ("todo", "claimed", "done", "blocked")


@dataclass
class Units:
    """The contents of ``units.json``."""

    run: str
    plan: str  # relative to the units repo
    plan_sha: str
    integrator_paths: list[str]
    units: list[Unit]
    run_policy: RunPolicy | None = None
    integrator_config_writes: list[str] = field(default_factory=list)


@dataclass
class Approval:
    """The owner's approval of a plan, kept only in the state folder."""

    time: float
    plan_sha: str
    prompt: str
    units: Units
    units_sha: str
    skeleton_ack: float | None = None
    plan_source: str | None = None
    approval_commit: str = ""


def file_sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def approve_phrase(units: Units) -> str:
    """The short confirmation for a revised plan."""
    _ = units
    return "approve"


def text_field(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(key)
    return value


def _texts(data: Mapping[str, object], key: str) -> list[str]:
    value = data.get(key)
    from agent_ops.jsontypes import is_list

    if not is_list(value):
        raise ValueError(key)
    found = [item for item in value if isinstance(item, str)]
    if len(found) != len(value):
        raise ValueError(key)
    return found


def _config_writes(data: Mapping[str, object], key: str) -> list[str]:
    from agent_ops.unit_rows import validate_config_writes

    try:
        return validate_config_writes(_texts(data, key)) if key in data else []
    except ValueError as exc:
        raise ValueError(key) from exc


def number_field(data: Mapping[str, object], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(key)
    return float(value)


def _status(value: object) -> UnitStatus:
    for status in STATUSES:
        if value == status:
            return status
    raise ValueError("status")


def _unit_from(raw: object) -> Unit:
    from agent_ops.jsontypes import JsonObject

    if not isinstance(raw, JsonObject):
        raise ValueError("unit")
    skeleton = raw.get("skeleton")
    if not isinstance(skeleton, bool):
        raise ValueError("skeleton")
    tier_raw, mode_raw, rev_raw = (
        raw.get("tier"),
        raw.get("mode"),
        raw.get("irreversibility"),
    )
    from agent_ops.unit_rows import Unit, placement

    return Unit(
        id=text_field(raw, "id"),
        title=text_field(raw, "title"),
        modules=_texts(raw, "modules"),
        depends_on=_texts(raw, "depends_on"),
        skeleton=skeleton,
        check=_texts(raw, "check"),
        status=_status(raw.get("status")),
        tier=DEFAULT_TIER if tier_raw is None else parse_tier(str(tier_raw)),
        mode=DEFAULT_MODE if mode_raw is None else parse_mode(str(mode_raw)),
        irreversibility=(
            DEFAULT_IRREVERSIBILITY
            if rev_raw is None
            else parse_irreversibility(rev_raw)
        ),
        config_writes=_config_writes(raw, "config_writes"),
        machine=placement(raw.get("machine", "main")),
    )


def units_from(data: Mapping[str, object]) -> Units:
    rows = data.get("units")
    from agent_ops.jsontypes import is_list

    if not is_list(rows):
        raise ValueError("units")
    raw_policy = data.get("run_policy")
    policy = None if raw_policy is None else run_policy.from_dict(raw_policy)
    integrator_config_writes = _config_writes(data, "integrator_config_writes")
    return Units(
        run=text_field(data, "run"),
        plan=text_field(data, "plan"),
        plan_sha=text_field(data, "plan_sha"),
        integrator_paths=_texts(data, "integrator_paths"),
        units=[_unit_from(row) for row in rows],
        run_policy=policy,
        integrator_config_writes=integrator_config_writes,
    )


def _unit_dict(unit: Unit) -> dict[str, object]:
    out: dict[str, object] = {
        "id": unit.id,
        "title": unit.title,
        "modules": list(unit.modules),
        "depends_on": list(unit.depends_on),
        "skeleton": unit.skeleton,
        "check": list(unit.check),
        "status": unit.status,
    }
    if unit.tier != DEFAULT_TIER:
        out["tier"] = unit.tier
    if unit.machine != "main":
        out["machine"] = unit.machine
    if unit.mode != DEFAULT_MODE:
        out["mode"] = unit.mode
    if unit.irreversibility != DEFAULT_IRREVERSIBILITY:
        out["irreversibility"] = unit.irreversibility
    if unit.config_writes:
        out["config_writes"] = list(unit.config_writes)
    return out


def units_dict(units: Units) -> dict[str, object]:
    out: dict[str, object] = {
        "run": units.run,
        "plan": units.plan,
        "plan_sha": units.plan_sha,
        "integrator_paths": list(units.integrator_paths),
        "units": [_unit_dict(unit) for unit in units.units],
    }
    if units.run_policy is not None:
        out["run_policy"] = run_policy.to_dict(units.run_policy)
    if units.integrator_config_writes:
        out["integrator_config_writes"] = list(units.integrator_config_writes)
    return out


def units_json(units: Units) -> str:
    data = units_dict(units)
    ordered: dict[str, object] = {
        "run": data["run"],
        "plan": data["plan"],
        "plan_sha": data["plan_sha"],
        "approved": None,  # approval lives in the state folder, never here
        "integrator_paths": data["integrator_paths"],
        "units": data["units"],
    }
    if "run_policy" in data:
        ordered["run_policy"] = data["run_policy"]
    if "integrator_config_writes" in data:
        ordered["integrator_config_writes"] = data["integrator_config_writes"]
    return json.dumps(ordered, indent=1)


def sha_of(units: Units) -> str:
    text = json.dumps(units_dict(units), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def done_units(units: Units, done: Collection[str]) -> set[str]:
    """Units marked done that also have a passing ``units done`` record."""
    return {u.id for u in units.units if u.status == "done" and u.id in done}


def skeleton_merged(units: Units, merged: Collection[str]) -> bool:
    """Whether every skeleton unit is merged (``integration.merged_units``)."""
    return all(unit.id in merged for unit in units.units if unit.skeleton)
