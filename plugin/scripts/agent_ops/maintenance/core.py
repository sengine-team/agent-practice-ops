"""Classify maintenance observations without reading sources or writing state."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from ._config import Ecosystem, MaintenanceConfig, Package, Upstream, validate_config
from ._dependencies import (
    Advisory,
    LockedVersion,
    RegistryVersion,
    VersionOrder,
    advisory_findings,
    coverage_gaps,
    dependency_update,
)
from ._finding import Finding, Kind, Snapshot, digest, finding_id

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "Advisory",
    "CIResult",
    "CIStatus",
    "Ecosystem",
    "Finding",
    "Issue",
    "IssueClosure",
    "IssueState",
    "Kind",
    "LockedVersion",
    "MaintenanceConfig",
    "Package",
    "RegistryVersion",
    "Release",
    "Snapshot",
    "Upstream",
    "UpstreamSnapshot",
    "VersionOrder",
    "WorkflowRun",
    "acknowledge_issue",
    "advisory_findings",
    "classify_ci",
    "compare_upstream",
    "coverage_gaps",
    "dependency_update",
    "finding_id",
    "issue_findings",
    "reconcile_issues",
    "validate_config",
]


@dataclass(frozen=True, kw_only=True)
class Issue:
    node_id: str
    number: int
    updated_at: str
    title: str
    body: str | None = None
    labels: tuple[str, ...] = ()
    assignees: tuple[str, ...] = ()
    milestone: str | None = None
    pull_request: bool = False


@dataclass(frozen=True)
class IssueState:
    number: int
    seen_revision: str
    last_seen_at: str
    reviewed_revision: str | None = None
    open: bool = True
    reopen_count: int = 0


@dataclass(frozen=True)
class IssueClosure:
    """A direct lookup of a closed issue, keyed by the returned number and node ID."""

    number: int
    node_id: str


def _observe_issue(issue: Issue, previous: IssueState | None, now: str) -> IssueState:
    reopen_count = (
        0 if previous is None else previous.reopen_count + int(not previous.open)
    )
    revision = digest(
        issue.updated_at,
        issue.title,
        issue.body or "",
        sorted(set(issue.labels)),
        sorted(set(issue.assignees)),
        issue.milestone,
        reopen_count,
    )
    reviewed = (
        previous.reviewed_revision
        if previous and revision == previous.seen_revision
        else None
    )
    return IssueState(issue.number, revision, now, reviewed, reopen_count=reopen_count)


def reconcile_issues(
    previous: Mapping[str, IssueState],
    observed: Snapshot[Issue],
    *,
    closed: Iterable[IssueClosure] = (),
    observed_at: str,
) -> dict[str, IssueState]:
    """Update state from a complete open-issue poll and confirmed closures."""
    state = dict(previous)
    if observed is not None:
        seen = {issue.node_id: issue for issue in observed if not issue.pull_request}
        for closure in closed:
            prior = previous.get(closure.node_id)
            if prior and prior.number == closure.number and closure.node_id not in seen:
                state[closure.node_id] = replace(prior, open=False)
        for node_id, issue in seen.items():
            state[node_id] = _observe_issue(issue, previous.get(node_id), observed_at)
    return state


def issue_findings(state: Mapping[str, IssueState]) -> tuple[Finding, ...]:
    return tuple(
        Finding("issue", node_id, issue.seen_revision, actionable=True)
        for node_id, issue in sorted(state.items())
        if issue.open and issue.seen_revision != issue.reviewed_revision
    )


def acknowledge_issue(
    state: Mapping[str, IssueState], node_id: str, revision: str
) -> dict[str, IssueState]:
    """Record review of the currently open revision, or reject a stale request."""
    issue = state.get(node_id)
    if issue is None or not issue.open or revision != issue.seen_revision:
        raise ValueError("acknowledgement must match the current open issue revision")
    return dict(state) | {node_id: replace(issue, reviewed_revision=revision)}


@dataclass(frozen=True)
class Release:
    id: str
    tag: str
    peeled_sha: str


@dataclass(frozen=True)
class UpstreamSnapshot:
    branch_sha: str
    release: Release | None


def compare_upstream(
    upstream: Upstream,
    previous: UpstreamSnapshot | None,
    current: UpstreamSnapshot | None,
) -> Snapshot[Finding]:
    """Compare successful snapshots. None means unavailable. The first poll sets a baseline."""
    if current is None:
        return None
    changes: list[Finding] = []
    if previous is not None:
        if previous.branch_sha != current.branch_sha:
            changes.append(
                Finding(
                    "upstream-branch",
                    f"{upstream.repo}:{upstream.branch}",
                    current.branch_sha,
                    actionable=False,
                )
            )
        if previous.release != current.release:
            release = current.release
            revision = (
                digest()
                if release is None
                else digest(release.id, release.tag, release.peeled_sha)
            )
            changes.append(
                Finding(
                    "upstream-release",
                    upstream.repo,
                    revision,
                    actionable=release is not None,
                )
            )
    return tuple(changes)


type CIStatus = Literal["pass", "fail", "pending", "missing", "unavailable"]


@dataclass(frozen=True, kw_only=True)
class WorkflowRun:
    head_sha: str
    event: str
    number: int
    attempt: int
    status: str
    conclusion: str | None = None


@dataclass(frozen=True)
class CIResult:
    status: CIStatus
    finding: Finding | None = None


def _run_result(workflow: str, run: WorkflowRun) -> CIResult:
    if run.status != "completed":
        return CIResult("pending")
    if run.conclusion is None:
        return CIResult("unavailable")
    if run.conclusion == "success":
        return CIResult("pass")
    revision = digest(run.head_sha, run.number, run.attempt, run.conclusion)
    return CIResult("fail", Finding("ci-failure", workflow, revision, actionable=True))


def classify_ci(
    workflow: str,
    head_sha: str,
    runs: Snapshot[WorkflowRun],
    *,
    age_seconds: float,
    grace_seconds: int,
) -> CIResult:
    """Classify one workflow using only its latest exact-SHA push run and attempt."""
    if runs is None:
        return CIResult("unavailable")
    push_runs = (
        run for run in runs if run.head_sha == head_sha and run.event == "push"
    )
    latest = max(push_runs, key=lambda run: (run.number, run.attempt), default=None)
    if latest is not None:
        return _run_result(workflow, latest)
    if age_seconds < grace_seconds:
        return CIResult("pending")
    return CIResult(
        "missing", Finding("ci-missing", workflow, head_sha, actionable=False)
    )
