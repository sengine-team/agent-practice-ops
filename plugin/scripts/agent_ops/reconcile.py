"""Record verified unit landings reached through the primary branch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import claims, ledger, units
from agent_ops.integrate import IntegrateError, unresolved_merges
from agent_ops.integration import merged_units
from agent_ops.landing_evidence import (
    HEADS,
    Evidence,
    Landing,
    git_read,
    grouped_receipt,
    is_ancestor,
    resolve_commit,
    validate_scope,
)
from agent_ops.tiers import is_read_only_mode

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.declare import Run


def _known(entries: Sequence[ledger.Entry], unit: str, evidence: Evidence) -> bool:
    existing = [entry for entry in entries if entry.kind == ledger.MERGED]
    for entry in existing:
        fields = entry.fields
        if "target_ref" in fields and fields["target_ref"] != evidence.target:
            raise IntegrateError(
                "The primary branch differs from the recorded reconciliation target."
            )
        if fields.get("unit") == unit:
            if (
                fields.get("commit"),
                fields.get("target_ref"),
                fields.get("gate_receipt"),
                fields.get("plan_sha"),
            ) != (
                evidence.commit,
                evidence.target,
                evidence.receipt,
                evidence.plan_sha,
            ):
                raise IntegrateError(
                    f"Unit {unit} already has different merge evidence."
                )
            return True
        if fields.get("commit") == evidence.commit:
            raise IntegrateError(
                "This landing commit is already assigned to another unit."
            )
    return False


def _check_dependencies(
    repo: Path,
    state: units.PlanState,
    row: units.Unit,
    entries: Sequence[ledger.Entry],
    commit: str,
) -> None:
    if not row.depends_on:
        return
    assert state.units is not None
    merged = merged_units(repo, state.units.run, include_external=True)
    before = {
        unit
        for entry in entries
        if entry.kind == ledger.MERGED
        and isinstance(unit := entry.fields.get("unit"), str)
        and unit in merged
        and isinstance(dependency := entry.fields.get("commit"), str)
        and is_ancestor(repo, dependency, f"{commit}^1")
    }
    ready = units.satisfied_deps(state.units, before, state.done)
    missing = set(row.depends_on) - ready
    if missing:
        raise IntegrateError(
            f"Reconcile dependencies already in the landing's history first: {', '.join(sorted(missing))}."
        )


def _approved_unit(
    repo: Path, run_id: str, unit_id: str
) -> tuple[units.PlanState, units.Unit]:
    state = units.plan_state(repo, run_id)
    if state.held or state.approval is None or state.units is None:
        raise IntegrateError(state.held or "The run plan is not approved.")
    row = next(
        (unit for unit in state.approval.units.units if unit.id == unit_id), None
    )
    if row is None or is_read_only_mode(row.mode):
        raise IntegrateError(f"{unit_id} is not an approved writable unit.")
    return state, row


def _target_landing(repo: Path, requested: str) -> tuple[str, str]:
    primary = units.main_checkout(repo)
    target = (git_read(primary, "symbolic-ref", "-q", "HEAD") or "").strip()
    commit = resolve_commit(repo, requested)
    if (
        not target.startswith(HEADS)
        or target.startswith(f"{HEADS}run/")
        or not is_ancestor(repo, commit, target)
    ):
        raise IntegrateError(
            f"{commit[:12]} is not an ancestor of the primary target branch."
        )
    return commit, target


def _check_receipt(
    repo: Path,
    run: Run,
    plan: units.Units,
    landing: Landing,
    evidence: Evidence,
) -> None:
    if not grouped_receipt(repo, run, landing, evidence.target, evidence.commit):
        return
    row = next(unit for unit in plan.units if unit.id == landing.unit)
    if any(
        other.id != row.id and set(row.modules).intersection(other.modules)
        for other in plan.units
    ):
        raise IntegrateError(
            "Shared module scope requires a receipt naming the run and unit."
        )


@dataclass(frozen=True)
class _Reconcile:
    repo: Path
    folder: Path
    run: Run

    def verify(
        self, landing: Landing, state: units.PlanState, evidence: Evidence
    ) -> None:
        assert state.approval is not None
        row = next(
            unit for unit in state.approval.units.units if unit.id == landing.unit
        )
        _check_receipt(self.repo, self.run, state.approval.units, landing, evidence)
        validate_scope(self.repo, self.folder, state.approval, row, evidence.commit)
        _check_dependencies(
            self.repo, state, row, ledger.read(self.folder), evidence.commit
        )
        if not is_ancestor(self.repo, evidence.commit, evidence.target):
            raise IntegrateError("The target moved and no longer contains the landing.")


def record_landing(
    repo: Path, folder: Path, run: Run, landing: Landing, now: float
) -> str:
    state, row = _approved_unit(repo, run.id, landing.unit)
    assert state.approval is not None
    commit, target = _target_landing(repo, landing.commit)
    evidence = Evidence(commit, target, landing.receipt.id, state.approval.plan_sha)
    entries = ledger.read(folder)
    if _known(entries, row.id, evidence):
        return f"{row.id}: already reconciled at {commit[:12]}"
    if unresolved_merges(entries) or claims.live_units(repo, run.id, now):
        raise IntegrateError("Wait for active claims and interrupted merges to clear.")
    _Reconcile(repo, folder, run).verify(landing, state, evidence)
    ledger.append(
        folder,
        ledger.MERGED,
        now,
        unit=row.id,
        commit=evidence.commit,
        target_ref=evidence.target,
        gate_receipt=evidence.receipt,
        plan_sha=evidence.plan_sha,
    )
    return f"{row.id}: reconciled at {commit[:12]} on {target.removeprefix(HEADS)}"
