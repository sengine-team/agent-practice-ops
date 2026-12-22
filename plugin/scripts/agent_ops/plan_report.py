"""Best-effort plan measurement at a pinned, landed integration commit."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    divisions,
    divisions_match,
    gitrun,
    integration,
    ledger,
    plan_provenance,
    sprawl_api,
    units,
)
from agent_ops.jsontypes import is_list
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Mapping

from agent_ops.plan_history import decode as _decode
from agent_ops.plan_history import valid as _valid

BUDGET = re.compile(
    r"(?im)^#{1,6}[ \t]+(?:complexity budget|module budgets|sprawl budget impact)[ \t#]*\r?$"
)


def _measure(repo: Path, approved: units.Approval, head: str) -> dict[str, object]:
    command = sprawl_api.sprawl_command()
    if not command:
        raise ValueError("missing plan-reconcile command")
    plan = approved.units.plan
    base = approved.approval_commit
    git = ("-c", "core.hooksPath=/dev/null", "worktree")
    with tempfile.TemporaryDirectory(prefix="ops-reconcile-") as tmp:
        # macOS reaches its temporary folder through the /var symlink.
        tree = Path(tmp).resolve() / "tip"
        try:
            if (
                gitrun.run_git(str(repo), *git, "add", "--detach", str(tree), head)
                is None
            ):
                raise ValueError("scratch checkout unavailable")
            if (
                plan_provenance.revision(tree, "HEAD") != head
                or not plan_provenance.matches(tree, head, plan, approved.plan_sha)
                or gitrun.run_git(
                    str(tree), "status", "--porcelain", "--untracked-files=all"
                )
                != ""
            ):
                raise ValueError("scratch checkout changed")
            done = subprocess.run(
                [
                    command,
                    "plan-reconcile",
                    plan,
                    "--base",
                    base,
                    "--head",
                    head,
                    "--format",
                    "json",
                ],
                cwd=tree,
                env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                timeout=30,
                check=False,
                text=True,
                capture_output=True,
            )
            return _decode(done, plan, base, head)
        finally:
            if gitrun.run_git(str(repo), *git, "remove", "--force", str(tree)) is None:
                log_event(
                    "plan-reconcile-cleanup", run=approved.units.run, path=str(tree)
                )


def _brief(repo: Path, run: str, key: str, row: Mapping[str, object]) -> None:
    code = row.get("exit")
    if code not in (1, 2, 3):
        return
    owner = divisions_match.match_local_division(repo, divisions.load_divisions())
    division = "agent-practice" if code == 2 else owner.name if owner else ""
    if not division:
        raise ValueError("no owning division")
    title = f"Plan budget report for {run}"
    if any(
        b.title == title and b.summary.startswith(key + "\n")
        for b in briefs.list_briefs(
            division, include_archived=True, include_resolved=True
        )
    ):
        return
    reason = (
        "Agent Ops called plan-reconcile incorrectly."
        if code == 2
        else "Sprawl could not read the approved plan."
        if code == 3
        else "Plan budget exceeded."
    )
    body = [key, reason, str(row.get("detail", ""))]
    if is_list(over := row.get("over")):
        body.extend(str(item) for item in over)
    _ = briefs.add_brief(
        briefs.BriefInput(
            division,
            title,
            "\n".join(body),
            "blocker" if code == 2 else "info",
            repo=str(repo),
            run_id=run,
            notify=False,
        )
    )


def reconcile(
    repo: Path, run: str, state: units.PlanState, merged: frozenset[str], now: float
) -> None:
    approved = state.approval
    if not approved:
        return
    try:
        plan = approved.units.plan
        if not BUDGET.search(approved.plan_source or (repo / plan).read_text()):
            return
        folder = units.units_dir(repo, run)
        if not folder:
            raise ValueError("missing run ledger")
        head = plan_provenance.revision(
            repo, "refs/heads/" + integration.integration_branch(run)
        )
        key = f"{run} {plan} {approved.plan_sha} {approved.units_sha} {approved.approval_commit} {head}"
        with briefs.file_lock(folder / "plan-reconcile"):
            existing = next(
                (
                    e.fields
                    for e in ledger.read(folder)
                    if e.kind == "plan-reconcile" and e.fields.get("key") == key
                ),
                None,
            )
            if existing is None:
                try:
                    if approved.units.run != run or not _valid(
                        repo, folder, approved, head, merged
                    ):
                        raise ValueError("unverified approval or landing")
                    outcome = _measure(repo, approved, head)
                    if not _valid(repo, folder, approved, head, merged):
                        raise ValueError("integration changed")
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    outcome = {"result": "not measured", "reason": str(exc)[:500]}
                existing = dict(
                    key=key,
                    run=run,
                    plan=plan,
                    plan_sha=approved.plan_sha,
                    units_sha=approved.units_sha,
                    base=approved.approval_commit,
                    head=head,
                    **outcome,
                )
                ledger.append_durable(folder, "plan-reconcile", now, **existing)
            _brief(repo, run, key, existing)
    except Exception as exc:
        import logging

        diagnostic = RuntimeError(type(exc).__name__).with_traceback(exc.__traceback__)
        logging.getLogger(__name__).debug(
            "Plan reconciliation failed", exc_info=diagnostic
        )
        log_event("plan-reconcile-failed", run=run, error=str(exc))
