"""Read merge evidence against the branches that must still contain it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import gitrun, ledger, units

if TYPE_CHECKING:
    from pathlib import Path


def integration_branch(run_id: str) -> str:
    return f"run/{run_id}/integration"


def _target_ref(
    entry: ledger.Entry, default: str, approval: units.Approval | None
) -> str | None:
    if "target_ref" not in entry.fields:
        return default
    target = entry.fields.get("target_ref")
    if (
        approval is not None
        and entry.fields.get("plan_sha") == approval.plan_sha
        and isinstance(target, str)
        and target.startswith("refs/heads/")
    ):
        return target
    return None


def _merge_candidate(
    entry: ledger.Entry, default: str, approval: units.Approval | None
) -> tuple[str, str, str] | None:
    unit, commit = entry.fields.get("unit"), entry.fields.get("commit")
    if entry.kind != ledger.MERGED or not isinstance(unit, str):
        return None
    if not isinstance(commit, str) or not commit:
        return None
    target = _target_ref(entry, default, approval)
    return (unit, commit, target) if target is not None else None


def merged_units(
    repo: Path, run_id: str, *, include_external: bool = False
) -> frozenset[str]:
    """Find ledger merges whose commit remains on the required branch.

    Callers can opt into external landings for display and reconciliation.

    Git runs through ``gitrun``, so inside a hook call it shares the call's
    budget. A commit git cannot vouch for, or a spent budget, does not
    count: a gate that asks this fails closed.
    """
    folder = units.units_dir(repo, run_id)
    if folder is None:
        return frozenset()
    ref = f"refs/heads/{integration_branch(run_id)}"
    on_branch: dict[tuple[str, str], bool] = {}
    approval = units.load_approval(run_id) if include_external else None
    found: set[str] = set()
    for entry in ledger.read(folder):
        candidate = _merge_candidate(entry, ref, approval)
        if candidate is None:
            continue
        unit, commit, target = candidate
        key = (commit, target)
        if key not in on_branch:
            done = gitrun.run_git_result(
                str(repo),
                "--no-replace-objects",
                "merge-base",
                "--is-ancestor",
                commit,
                target,
            )
            on_branch[key] = done is not None and done.returncode == 0
        if on_branch[key]:
            found.add(unit)
    return frozenset(found)
