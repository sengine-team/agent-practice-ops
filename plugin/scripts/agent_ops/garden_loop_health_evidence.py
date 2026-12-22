"""Decode durable operator evidence for the loop health detectors."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops.garden_loop_health_io import parse_object
from agent_ops.garden_loop_health_recurrence import Reset
from agent_ops.garden_loop_health_turns import Turn, decode_turn, scan_turns

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

TURN_PREFIX = "Garden turn review ["


class EvidenceBrief(Protocol):
    """Read-only fields shared by active and archived briefs."""

    @property
    def id(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def severity(self) -> str: ...
    @property
    def division(self) -> str: ...
    @property
    def repo(self) -> str: ...
    @property
    def created(self) -> float: ...
    @property
    def resolved(self) -> float | None: ...
    @property
    def summary(self) -> str: ...


def reset_reviews(
    reports: Sequence[EvidenceBrief], now: float, checkout: Callable[[Path], Path]
) -> dict[tuple[str, Path], list[Reset]]:
    """Read resolved Garden structural refactor reviews for individual classes.

    Each decision names its repo and has JSON summary fields commit (full hash),
    class (path:<relative path> or failure:<signature>) and evidence (review of
    the structural change).
    """
    reviews: dict[tuple[str, Path], list[Reset]] = defaultdict(list)
    for brief in reports:
        if (
            brief.title != "Garden structural refactor review"
            or brief.severity != "decision"
            or brief.resolved is None
            or not brief.created <= brief.resolved <= now
            or not brief.repo
            or (data := parse_object(brief.summary)) is None
        ):
            continue
        commit, key, evidence = (
            data.get(name) for name in ("commit", "class", "evidence")
        )
        if all(
            isinstance(value, str) and value.strip()
            for value in (commit, key, evidence)
        ):
            reviews[brief.division, checkout(Path(brief.repo))].append(
                Reset(str(key), str(commit), brief.id)
            )
    return reviews


@dataclass(frozen=True)
class TurnEvidence:
    window: tuple[float, float]
    allowed: frozenset[str] | None
    subjects: Mapping[str, set[str]]
    native: Mapping[str, Sequence[Turn]]


def _turn_evidence(
    reports: Sequence[EvidenceBrief], scope: TurnEvidence, notes: dict[str, list[str]]
) -> dict[str, list[Turn]]:
    """Read Garden turn evidence info briefs from the owning division.

    JSON fields are id, role (desk or worker), subject (desk or dispatch/run
    ID), ended (epoch seconds), and outcome. Progress outcomes are dispatch,
    merge, hold-release, state-change, decision and evidence. Use no-op after
    verifying absence of progress. Use check-failed with stable episode and
    check IDs for an unchanged deterministic failure. A desk episode ID
    also enables thrash classification.
    """
    grouped: dict[str, list[Turn]] = defaultdict(list)
    _, hi = scope.window
    for brief in reports:
        if (
            brief.title != "Garden turn evidence"
            or brief.severity != "info"
            or brief.created > hi
            or (scope.allowed is not None and brief.division not in scope.allowed)
        ):
            continue
        raw = parse_object(brief.summary)
        turn = decode_turn(raw) if raw is not None else None
        if turn is not None:
            grouped[brief.division].append(
                turn._replace(subject=brief.division) if turn.role == "desk" else turn
            )
        elif brief.created >= scope.window[0]:
            notes[brief.division].append(f"Excluded malformed turn evidence {brief.id}")
    return grouped


def scan_turn_evidence(
    reports: Sequence[EvidenceBrief], scope: TurnEvidence, notes: dict[str, list[str]]
) -> list[str]:
    """Compare completed-turn evidence with the desk and worker inventory."""
    grouped = _turn_evidence(reports, scope, notes)
    for owner, rows in scope.native.items():
        manual_ids = {(row.subject, row.id) for row in grouped[owner]}
        grouped[owner].extend(
            row for row in rows if (row.subject, row.id) not in manual_ids
        )
    findings: list[str] = []
    for owner in sorted(scope.subjects.keys() | grouped.keys()):
        if scope.allowed is not None and owner not in scope.allowed:
            continue
        report = scan_turns(
            grouped[owner], scope.subjects.get(owner, set()), scope.window
        )
        notes[owner].extend(report.lines)
        findings.extend(f"{TURN_PREFIX}{owner}] {line}" for line in report.candidates)
    return findings
