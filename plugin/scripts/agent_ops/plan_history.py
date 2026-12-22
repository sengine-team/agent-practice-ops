"""Plan history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    gitrun,
    integration,
    plan_provenance,
    units,
    units_store,
)
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    import subprocess
    from pathlib import Path


def _ancestor(repo: Path, older: str, newer: str) -> bool:
    outcome = gitrun.run_git_result(
        str(repo), "--no-replace-objects", "merge-base", "--is-ancestor", older, newer
    )
    return bool(outcome and outcome.returncode == 0)


def valid(
    repo: Path,
    folder: Path,
    approved: units.Approval,
    head: str,
    merged: frozenset[str],
) -> bool:
    run = approved.units.run
    base = approved.approval_commit
    plan = approved.units.plan
    primary = units.main_checkout(repo)
    target = (gitrun.run_git(str(primary), "symbolic-ref", "-q", "HEAD") or "").strip()
    meta = units_store.load_object(folder / integration.INTEGRATION_FILE)
    if not head or not base or not meta:
        return False
    if (meta.get("run"), meta.get("branch"), meta.get("integration_base")) != (
        run,
        integration.integration_branch(run),
        base,
    ):
        return False
    if not target or target.startswith(f"refs/heads/run/{run}/"):
        return False
    return (
        _valid_history(repo, base, head, primary, target)
        and all(
            plan_provenance.matches(repo, c, plan, approved.plan_sha)
            for c in (base, head)
        )
        and units.plan_state(repo, run).approval == approved
        and merged <= integration.merged_units(repo, run)
        and plan_provenance.revision(
            repo, "refs/heads/" + integration.integration_branch(run)
        )
        == head
    )


def _valid_history(
    repo: Path, base: str, head: str, primary: Path, target: str
) -> bool:
    return (
        plan_provenance.revision(repo, base) == base
        and _ancestor(repo, base, head)
        and _ancestor(primary, head, target)
    )


def _overages(rows: list[object]) -> list[str]:
    over: list[str] = []
    for row in rows:
        if (
            not isinstance(row, JsonObject)
            or not isinstance(row.get("item"), str)
            or row.get("state") not in ("ok", "over", "unreadable", "not measured")
            or any(
                key not in row or (row[key] is not None and type(row[key]) is not int)
                for key in ("planned", "limit", "measured")
            )
        ):
            raise ValueError("invalid plan-reconcile row")
        if row["state"] == "over":
            over.append(
                f"{row['item']} measured {row['measured']} against limit {row['limit']}"
            )
    return over


def decode(
    done: subprocess.CompletedProcess[str], plan: str, base: str, head: str
) -> dict[str, object]:
    code = done.returncode
    diagnostic = done.stderr.strip()[:500]
    if code == 2:
        return {
            "result": "not measured",
            "reason": "usage error",
            "detail": diagnostic,
            "exit": code,
        }
    report = loads_object(done.stdout)
    expected = {0: "ok", 1: "over", 3: "unreadable"}.get(code)
    if (
        not expected
        or not report
        or tuple(report.get(k) for k in ("result", "plan", "base", "head"))
        != (expected, plan, base, head)
        or not is_list(rows := report.get("rows"))
    ):
        raise ValueError("invalid plan-reconcile response")
    over = _overages(rows)
    if code in (0, 1) and bool(over) != (code == 1):
        raise ValueError("inconsistent plan-reconcile rows")
    return {
        "result": "not measured" if code == 3 else expected,
        "reason": "unreadable" if code == 3 else "",
        "exit": code,
        "report": report,
        "detail": diagnostic,
        "over": over,
    }
