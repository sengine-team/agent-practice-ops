"""Per-repo maintenance state with an exclusive lock and fsynced replacement."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from .core import IssueState, finding_id
from .jsonutil import JsonMap, as_map, int_field, read_value, text_field
from .kinds import finding_kind

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from .core import Kind

SCHEMA = 1
_TOP = frozenset(
    {"schema_version", "repo_id", "config_digest", "checks", "issues", "findings"}
)
type CheckStatus = Literal["ok", "incomplete"]
type FindingStatus = Literal["open", "acked"]


class StateRejected(Exception):
    """The state file is unreadable, newer, or for another repo. Do not replace it."""


@dataclass(frozen=True)
class CheckRecord:
    last_success_at: str | None
    status: CheckStatus
    snapshot: object


@dataclass(frozen=True)
class FindingRecord:
    kind: Kind
    subject: str
    revision: str
    status: FindingStatus
    actionable: bool
    evidence_ref: str


@dataclass(frozen=True)
class RepoState:
    schema_version: int
    repo_id: str
    config_digest: str
    checks: Mapping[str, CheckRecord]
    issues: Mapping[str, IssueState]
    findings: Mapping[str, FindingRecord]


def empty_state(repo_id: str, config_digest: str) -> RepoState:
    """A first-run state that has not observed any source."""
    return RepoState(SCHEMA, repo_id, config_digest, {}, {}, {})


@contextmanager
def file_lock(path: Path) -> Generator[None]:
    """Hold the exclusive lock for one repository state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(f"{path.name}.lock")
    descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        os.fchmod(descriptor, 0o644)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def atomic_write(path: Path, text: str) -> None:
    """Replace ``path`` after flushing the new bytes and the directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        written = Path(temp)
        written.chmod(0o644)
        written.replace(path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def load_state(path: Path, repo_id: str) -> RepoState | None:
    """Load state, or None when the file is absent.

    A present file with the wrong version or repo id raises ``StateRejected``.
    """
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise StateRejected("maintenance state is unreadable") from exc
    try:
        return _decode(text, repo_id)
    except ValueError as exc:
        raise StateRejected(
            "maintenance state version or repo id does not match"
        ) from exc


def save_state(path: Path, state: RepoState) -> None:
    """Write ``state`` by fsync and atomic replacement."""
    atomic_write(path, dump_state(state))


def _decode(text: str, repo_id: str) -> RepoState:
    payload = as_map(read_value(text), "state")
    if frozenset(payload) != _TOP or int_field(payload, "schema_version") != SCHEMA:
        raise ValueError("schema")
    if text_field(payload, "repo_id") != repo_id:
        raise ValueError("repo")
    return RepoState(
        SCHEMA,
        repo_id,
        text_field(payload, "config_digest"),
        _checks(payload.get("checks")),
        _issues(payload.get("issues")),
        _findings(payload.get("findings"), repo_id),
    )


def _checks(value: object) -> dict[str, CheckRecord]:
    table = as_map(value, "checks")
    return {key: _check(as_map(item, key)) for key, item in table.items()}


def _check(row: JsonMap) -> CheckRecord:
    if set(row) != {"last_success_at", "status", "snapshot"}:
        raise ValueError("check")
    status = _check_status(text_field(row, "status"))
    stamp = row.get("last_success_at")
    if stamp is not None and not isinstance(stamp, str):
        raise ValueError("last_success_at")
    return CheckRecord(stamp, status, row.get("snapshot"))


def _issues(value: object) -> dict[str, IssueState]:
    table = as_map(value, "issues")
    found: dict[str, IssueState] = {}
    for node_id, item in table.items():
        row = as_map(item, node_id)
        if set(row) != {
            "number",
            "seen_revision",
            "last_seen_at",
            "reviewed_revision",
            "open",
            "reopen_count",
        }:
            raise ValueError("issue")
        reviewed = row.get("reviewed_revision")
        if reviewed is not None and not isinstance(reviewed, str):
            raise ValueError("reviewed_revision")
        open_issue = row.get("open")
        if not isinstance(open_issue, bool):
            raise ValueError("open")
        found[node_id] = IssueState(
            int_field(row, "number"),
            text_field(row, "seen_revision"),
            text_field(row, "last_seen_at"),
            reviewed,
            open_issue,
            int_field(row, "reopen_count"),
        )
    return found


def _findings(value: object, repo_id: str) -> dict[str, FindingRecord]:
    table = as_map(value, "findings")
    found: dict[str, FindingRecord] = {}
    for key, item in table.items():
        row = as_map(item, key)
        record = _finding(row)
        if finding_id(repo_id, record.kind, record.subject) != key:
            raise ValueError("finding id")
        found[key] = record
    return found


def _check_status(value: str) -> CheckStatus:
    if value == "ok":
        return "ok"
    if value == "incomplete":
        return "incomplete"
    raise ValueError("check status")


def _finding_status(value: str) -> FindingStatus:
    if value == "open":
        return "open"
    if value == "acked":
        return "acked"
    raise ValueError("finding fields")


def _finding(row: JsonMap) -> FindingRecord:
    if set(row) != {
        "kind",
        "subject",
        "revision",
        "status",
        "actionable",
        "evidence_ref",
    }:
        raise ValueError("finding")
    kind = finding_kind(text_field(row, "kind"))
    actionable = row.get("actionable")
    if not isinstance(actionable, bool):
        raise ValueError("finding fields")
    return FindingRecord(
        kind,
        text_field(row, "subject"),
        text_field(row, "revision"),
        _finding_status(text_field(row, "status")),
        actionable,
        text_field(row, "evidence_ref"),
    )


def dump_state(state: RepoState) -> str:
    """Encode state as canonical JSON."""
    payload = {
        "schema_version": state.schema_version,
        "repo_id": state.repo_id,
        "config_digest": state.config_digest,
        "checks": {
            key: {
                "last_success_at": item.last_success_at,
                "status": item.status,
                "snapshot": item.snapshot,
            }
            for key, item in state.checks.items()
        },
        "issues": {
            node_id: {
                "number": issue.number,
                "seen_revision": issue.seen_revision,
                "last_seen_at": issue.last_seen_at,
                "reviewed_revision": issue.reviewed_revision,
                "open": issue.open,
                "reopen_count": issue.reopen_count,
            }
            for node_id, issue in state.issues.items()
        },
        "findings": {
            key: {
                "kind": item.kind,
                "subject": item.subject,
                "revision": item.revision,
                "status": item.status,
                "actionable": item.actionable,
                "evidence_ref": item.evidence_ref,
            }
            for key, item in state.findings.items()
        },
    }
    return json.dumps(payload, indent=1, sort_keys=True) + "\n"
