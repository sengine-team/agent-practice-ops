"""Classify push runs for the resolved commit."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .core import classify_ci
from .http import SourceError

if TYPE_CHECKING:
    from .draft import Draft
    from .store import FindingRecord


def check_tip(draft: Draft) -> None:
    """Resolve the consumer branch once. Later checks use that SHA."""
    try:
        tip = draft.github.branch_tip(draft.config.repo, draft.config.branch)
    except SourceError:
        return
    draft.sha = tip.sha
    draft.committed = tip.committed_at


def check_workflows(draft: Draft) -> None:
    """Classify each configured workflow against the resolved commit."""
    for workflow in draft.config.workflows:
        _one_workflow(draft, workflow)


def _one_workflow(draft: Draft, workflow: str) -> None:
    key = f"ci:{workflow}"
    if draft.sha is None or draft.committed is None:
        draft.mark_incomplete(key)
        return
    try:
        runs = draft.github.workflow_runs(draft.config.repo, workflow, draft.sha)
    except SourceError:
        draft.mark_incomplete(key)
        return
    age = max(0.0, (draft.now - draft.committed).total_seconds())
    result = classify_ci(
        workflow,
        draft.sha,
        runs,
        age_seconds=age,
        grace_seconds=draft.config.grace_seconds,
    )
    if result.status == "unavailable":
        draft.mark_incomplete(key)
        return

    def owned(row: FindingRecord) -> bool:
        return row.kind in {"ci-failure", "ci-missing"} and row.subject == workflow

    draft.drop(owned)
    if result.finding is not None:
        draft.add((result.finding,))
    draft.mark_ok(key, {"sha": draft.sha, "status": result.status})
