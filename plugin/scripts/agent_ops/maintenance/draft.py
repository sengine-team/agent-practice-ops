"""Mutable working copy of one repository's maintenance state."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .core import Finding as CoreFinding
from .report import evidence
from .store import CheckRecord, FindingRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from datetime import datetime

    from .core import Finding, IssueState, MaintenanceConfig
    from .github import GitHub
    from .registries import Registries
    from .store import RepoState


@dataclass
class Draft:
    """Checks fill this copy. The caller stores it only after a real run."""

    config: MaintenanceConfig
    previous: RepoState
    github: GitHub
    registries: Registries
    now: datetime
    sha: str | None = None
    committed: datetime | None = None
    checks: dict[str, CheckRecord] = field(default_factory=dict)
    issues: dict[str, IssueState] = field(default_factory=dict)
    findings: dict[str, FindingRecord] = field(default_factory=dict)
    incomplete: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.issues = dict(self.previous.issues)
        self.findings = dict(self.previous.findings)

    def mark_incomplete(self, key: str) -> None:
        prior = self.previous.checks.get(key)
        if prior is None:
            self.checks[key] = CheckRecord(None, "incomplete", None)
        else:
            self.checks[key] = CheckRecord(
                prior.last_success_at, "incomplete", prior.snapshot
            )
        self.incomplete.append(key)

    def mark_ok(self, key: str, snapshot: object) -> None:
        self.checks[key] = CheckRecord(self.now.isoformat(), "ok", snapshot)

    def drop(self, owned: Callable[[FindingRecord], bool]) -> None:
        self.findings = {
            key: row for key, row in self.findings.items() if not owned(row)
        }

    def add(self, rows: Iterable[Finding]) -> None:
        for finding in rows:
            self._put(finding, evidence(self.config, finding))

    def put_issue(self, node_id: str, issue: IssueState) -> None:
        acked = issue.reviewed_revision == issue.seen_revision
        finding = CoreFinding(
            "issue", node_id, issue.seen_revision, actionable=not acked
        )
        self.findings[finding.id_for(self.config.repo_id)] = FindingRecord(
            "issue",
            node_id,
            issue.seen_revision,
            "acked" if acked else "open",
            not acked,
            f"github:{self.config.repo}#{issue.number}",
        )

    def _put(self, finding: Finding, evidence_ref: str) -> None:
        prior = self.previous.findings.get(finding.id_for(self.config.repo_id))
        acked = (
            prior is not None
            and prior.revision == finding.revision
            and prior.status == "acked"
        )
        self.findings[finding.id_for(self.config.repo_id)] = FindingRecord(
            finding.kind,
            finding.subject,
            finding.revision,
            "acked" if acked else "open",
            finding.actionable if not acked else False,
            evidence_ref,
        )
