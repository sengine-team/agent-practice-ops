"""Unit progress counts and blocker extraction for run summaries."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import claims, collide, integration, ledger, run_completion, units
from agent_ops.ledger import BLOCKED, MERGED

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.declare import Run


@dataclass(frozen=True)
class UnitProgress:
    """Compact progress counts for a run with units."""

    total: int
    writable_total: int
    merged: int
    done: int
    claimed: int
    blocked: int
    todo: int

    def as_dict(self) -> dict[str, int]:
        return {
            "total": self.total,
            "writable_total": self.writable_total,
            "merged": self.merged,
            "done": self.done,
            "claimed": self.claimed,
            "blocked": self.blocked,
            "todo": self.todo,
            "active_workers": self.claimed,
        }

    def short_label(self) -> str:
        parts = [f"{self.merged}/{self.writable_total} merged"]
        if self.claimed:
            parts.append(f"{self.claimed} active")
        if self.blocked:
            parts.append(f"{self.blocked} blocked")
        return ", ".join(parts)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def latest_outcomes(entries: Sequence[ledger.Entry]) -> dict[str, ledger.Entry]:
    """Each unit's latest ``merged``, ``blocked``, or ``consult-block`` entry."""
    found: dict[str, ledger.Entry] = {}
    for entry in entries:
        unit = entry.fields.get("unit")
        if entry.kind in (MERGED, BLOCKED, "consult-block") and isinstance(unit, str):
            found[unit] = entry
    return found


def _blocked_reason(entry: ledger.Entry | None) -> str:
    if entry is None:
        return "blocked"
    return (
        _text(entry.fields.get("text"))
        or _text(entry.fields.get("reason"))
        or "blocked"
    )


def _unit_bucket(
    row: units.Unit, live: Mapping[str, claims.Claim], merged: frozenset[str]
) -> str:
    if row.id in merged:
        return "merged"
    if row.status in ("done", "blocked"):
        return row.status
    return "claimed" if row.id in live else "todo"


def _consult_blockers(
    repo: Path,
    run_id: str,
    state: units.PlanState,
    merged: frozenset[str],
    now: float,
) -> list[str]:
    if state.units is None or state.approval is None:
        return []
    ready_ids = set(
        units.claimable(state.units, now, state.approval, merged, state.done)
    )
    return [
        f"unit {row.id}: needs consult approval"
        for row in state.units.units
        if row.id in ready_ids
        and units.needs_consult(repo, run_id, row, state.approval.plan_sha)
        and not units.consult_satisfied(repo, run_id, row.id, state.approval.plan_sha)
    ]


def _ledger_blockers(
    entries: Sequence[ledger.Entry], merged: frozenset[str]
) -> list[str]:
    needs = [
        f"need ({unit}): {text}" if unit else f"need: {text}"
        for entry in entries
        if entry.kind == "need"
        and (text := _text(entry.fields.get("text")))
        and (not (unit := _text(entry.fields.get("unit"))) or unit not in merged)
    ]
    collisions = [
        f"collision: {branch} vs {other}"
        for (branch, other), paths in collide.latest(entries).items()
        if paths
    ]
    return [*needs, *collisions]


def _unit_stats(
    plan_units: units.Units,
    live: Mapping[str, claims.Claim],
    merged: frozenset[str],
    outcomes: Mapping[str, ledger.Entry],
) -> tuple[UnitProgress, list[str]]:
    counts = {"merged": 0, "done": 0, "claimed": 0, "blocked": 0, "todo": 0}
    blockers: list[str] = []
    writable = sum(
        row.mode not in ("consult", "research", "review") for row in plan_units.units
    )
    for row in plan_units.units:
        key = _unit_bucket(row, live, merged)
        counts[key] += 1
        if key == "blocked":
            blockers.append(f"unit {row.id}: {_blocked_reason(outcomes.get(row.id))}")
    progress = UnitProgress(
        total=len(plan_units.units),
        writable_total=writable,
        merged=counts["merged"],
        done=counts["done"],
        claimed=counts["claimed"],
        blocked=counts["blocked"],
        todo=counts["todo"],
    )
    return progress, blockers


def _worker_models(entries: Sequence[ledger.Entry]) -> dict[str, str]:
    models: dict[str, str] = {}
    for entry in entries:
        unit = entry.fields.get("unit")
        if entry.kind != "spawn" or not isinstance(unit, str):
            continue
        model = entry.fields.get("model")
        if isinstance(model, str):
            models[unit] = model
        else:
            _ = models.pop(unit, None)
    return models


def unit_signals(
    run: Run, now: float
) -> tuple[UnitProgress | None, list[str], dict[str, str], str]:
    """Collect unit progress, open blockers, worker models and display status."""
    if run.units_repo is None:
        return None, [], {}, run.status
    repo = Path(run.units_repo)
    state = units.plan_state(repo, run.id)
    folder = units.units_dir(repo, run.id)
    entries = ledger.read(folder) if folder is not None else []
    models = _worker_models(entries)
    blockers: list[str] = [f"plan: {state.held}"] if state.held else []
    if state.units is None:
        return None, blockers, models, run.status
    merged = integration.merged_units(repo, run.id, include_external=True)
    live = {c.unit: c for c in claims.live_claims(repo, run.id, now)}
    progress, unit_blocks = _unit_stats(
        state.units, live, merged, latest_outcomes(entries)
    )
    blockers.extend(unit_blocks)
    blockers.extend(_consult_blockers(repo, run.id, state, merged, now))
    blockers.extend(_ledger_blockers(entries, merged))
    status, reason = run_completion.completion_status(
        run, state, merged, now, external=ledger.external_units(entries)
    )
    if reason:
        blockers.append(f"completion: {reason}")
    return progress, blockers, models, status
