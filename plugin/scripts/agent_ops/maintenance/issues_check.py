"""Reconcile open GitHub issues into the working draft."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .core import IssueClosure, reconcile_issues
from .http import SourceError

if TYPE_CHECKING:
    from .core import Issue
    from .draft import Draft


def check_issues(draft: Draft) -> None:
    """Refresh issue findings, or keep the last good poll when GitHub fails."""
    if not draft.config.issues_enabled:
        draft.drop(lambda row: row.kind == "issue")
        return
    try:
        observed = draft.github.open_issues(draft.config.repo)
        closed = _closures(draft, observed)
        nxt = reconcile_issues(
            draft.previous.issues,
            observed,
            closed=closed,
            observed_at=draft.now.isoformat(),
        )
    except SourceError:
        draft.mark_incomplete("issues")
        return
    draft.issues = nxt
    draft.drop(lambda row: row.kind == "issue")
    for node_id, issue in nxt.items():
        if issue.open:
            draft.put_issue(node_id, issue)
    open_ids = sorted(node_id for node_id, issue in nxt.items() if issue.open)
    draft.mark_ok("issues", {"open": open_ids})


def _closures(draft: Draft, observed: tuple[Issue, ...]) -> tuple[IssueClosure, ...]:
    seen = {issue.node_id for issue in observed if not issue.pull_request}
    closed: list[IssueClosure] = []
    for node_id, issue in draft.previous.issues.items():
        if not issue.open or node_id in seen:
            continue
        found = draft.github.lookup_issue(draft.config.repo, issue.number)
        if found is None or found.node_id != node_id:
            continue
        if found.open:
            raise SourceError("issue poll incomplete")
        closed.append(IssueClosure(found.number, found.node_id))
    return tuple(closed)
