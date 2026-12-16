"""Run one repository maintenance check and store its state."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .ci_check import check_tip, check_workflows
from .core import IssueState, acknowledge_issue, digest, finding_id, validate_config
from .dep_check import check_locks
from .draft import Draft
from .github import GitHub
from .issues_check import check_issues
from .jsonutil import is_object_dict
from .paths import config_path, state_path
from .registries import Registries
from .store import (
    SCHEMA,
    FindingRecord,
    RepoState,
    StateRejected,
    dump_state,
    empty_state,
    file_lock,
    load_state,
    save_state,
)
from .upstream_check import check_upstreams

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from .core import MaintenanceConfig
    from .http import HttpClient
    from .paths import Roots

__all__ = [
    "RepoReport",
    "RunOptions",
    "StateRejected",
    "acknowledge",
    "config_files",
    "dumps_reports",
    "load_config_file",
    "read_status",
    "run_repo",
]


@dataclass(frozen=True)
class RunOptions:
    """Inputs for one maintenance run besides the validated config."""

    roots: Roots
    http: HttpClient
    token: str | None
    now: datetime
    dry_run: bool


@dataclass(frozen=True)
class RepoReport:
    """One repository's findings after a run."""

    repo_id: str
    dry_run: bool
    sha: str | None
    incomplete: tuple[str, ...]
    findings: tuple[FindingRecord, ...]


def config_files(roots: Roots) -> tuple[Path, ...]:
    """Return configured repository files in name order."""
    directory = roots.config_dir
    if not directory.is_dir():
        return ()
    return tuple(sorted(path for path in directory.glob("*.toml") if path.is_file()))


def load_config_file(path: Path) -> MaintenanceConfig:
    """Load and validate one repository TOML file. The file stem is the repo id."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"maintenance config {path.name} is unreadable") from exc
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"maintenance config {path.name} is invalid") from exc
    return validate_config(path.stem, _toml_table(raw))


def config_digest(config: MaintenanceConfig) -> str:
    """Hash the fields that change what a run compares."""
    return digest(
        config.repo_id,
        config.repo,
        config.branch,
        config.issues_enabled,
        [(item.repo, item.branch) for item in config.upstream],
        list(config.lockfiles),
        [(item.ecosystem, item.name) for item in config.updates],
        list(config.workflows),
        config.grace_seconds,
    )


def run_repo(config: MaintenanceConfig, options: RunOptions) -> RepoReport:
    """Check one repository. A dry run returns the report and leaves state untouched."""
    path = state_path(options.roots, config.repo_id)
    with file_lock(path):
        loaded = load_state(path, config.repo_id)
        previous = (
            loaded
            if loaded is not None
            else empty_state(config.repo_id, config_digest(config))
        )
        report, nxt = _evaluate(config, previous, options)
        if not options.dry_run:
            save_state(path, nxt)
        return report


def acknowledge(
    repo_id: str, finding: str, revision: str, *, roots: Roots
) -> FindingRecord:
    """Mark one stored finding reviewed when the revision is still current."""
    path = state_path(roots, repo_id)
    with file_lock(path):
        state = load_state(path, repo_id)
        record = None if state is None else state.findings.get(finding)
        if state is None or record is None or record.revision != revision:
            raise ValueError(
                "acknowledgement must match the current open issue revision"
            )
        issues: Mapping[str, IssueState] = state.issues
        if record.kind == "issue":
            issues = acknowledge_issue(issues, record.subject, revision)
        updated = FindingRecord(
            record.kind,
            record.subject,
            record.revision,
            "acked",
            False,
            record.evidence_ref,
        )
        findings = dict(state.findings)
        findings[finding] = updated
        save_state(
            path,
            RepoState(
                state.schema_version,
                state.repo_id,
                state.config_digest,
                state.checks,
                issues,
                findings,
            ),
        )
        return updated


def read_status(repo_id: str, *, roots: Roots) -> RepoState:
    """Return stored state. This does not contact GitHub or a registry."""
    if not config_path(roots, repo_id).is_file():
        raise ValueError("maintenance config is missing")
    path = state_path(roots, repo_id)
    with file_lock(path):
        state = load_state(path, repo_id)
    if state is None:
        raise ValueError("maintenance state is missing")
    return state


def dumps_reports(reports: Sequence[RepoReport]) -> str:
    """Encode run reports as JSON."""
    payload = {"repos": [_repo_payload(report) for report in reports]}
    return json.dumps(payload, indent=1, sort_keys=True) + "\n"


def dumps_status(state: RepoState) -> str:
    """Encode stored state as JSON."""
    return dump_state(state)


def _evaluate(
    config: MaintenanceConfig, previous: RepoState, options: RunOptions
) -> tuple[RepoReport, RepoState]:
    draft = Draft(
        config,
        previous,
        GitHub(options.http, options.token),
        Registries(options.http),
        options.now,
    )
    check_tip(draft)
    check_issues(draft)
    check_upstreams(draft)
    check_locks(draft)
    check_workflows(draft)
    _drop_retired(draft)
    return _finish(draft, options.dry_run)


def _drop_retired(draft: Draft) -> None:
    config = draft.config
    branches = {f"{item.repo}:{item.branch}" for item in config.upstream}
    repos = {item.repo for item in config.upstream}
    workflows = set(config.workflows)
    watched = {f"{item.ecosystem}:{item.name}" for item in config.updates}
    locks = bool(config.lockfiles)

    def retired(row: FindingRecord) -> bool:
        kind, subject = row.kind, row.subject
        if kind == "upstream-branch":
            return subject not in branches
        if kind == "upstream-release":
            return subject not in repos
        if kind in {"ci-failure", "ci-missing"}:
            return subject not in workflows
        if kind == "dependency-update":
            return not locks or subject not in watched
        if kind in {"advisory", "coverage-gap"}:
            return not locks
        return False

    draft.drop(retired)


def _finish(draft: Draft, dry_run: bool) -> tuple[RepoReport, RepoState]:
    repo_id = draft.config.repo_id
    findings = _sorted_findings(repo_id, draft.findings)
    state = RepoState(
        SCHEMA,
        repo_id,
        config_digest(draft.config),
        draft.checks,
        draft.issues,
        draft.findings,
    )
    report = RepoReport(
        repo_id, dry_run, draft.sha, tuple(sorted(draft.incomplete)), findings
    )
    return report, state


def _sorted_findings(
    repo_id: str, findings: Mapping[str, FindingRecord]
) -> tuple[FindingRecord, ...]:
    rows = list(findings.values())
    rows.sort(
        key=lambda item: (
            item.kind,
            item.subject,
            finding_id(repo_id, item.kind, item.subject),
        )
    )
    return tuple(rows)


def _repo_payload(report: RepoReport) -> dict[str, object]:
    return {
        "dry_run": report.dry_run,
        "findings": [
            _finding_payload(report.repo_id, item) for item in report.findings
        ],
        "incomplete": list(report.incomplete),
        "repo_id": report.repo_id,
        "sha": report.sha,
    }


def _finding_payload(repo_id: str, item: FindingRecord) -> dict[str, object]:
    return {
        "actionable": item.actionable,
        "evidence_ref": item.evidence_ref,
        "id": finding_id(repo_id, item.kind, item.subject),
        "kind": item.kind,
        "revision": item.revision,
        "status": item.status,
        "subject": item.subject,
    }


def _toml_table(value: object) -> dict[str, object]:
    if not is_object_dict(value):
        raise ValueError("maintenance config must be a TOML table")
    return dict(value)
