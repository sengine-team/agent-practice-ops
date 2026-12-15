"""Daily LLM-vs-determinism audit across overseer and worker transcripts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.garden_determinism_claude_agy import parse_agy, parse_claude
from agent_ops.garden_determinism_cmd import PatternKind, Role, classify_role
from agent_ops.garden_determinism_codex_grok import parse_codex, parse_grok
from agent_ops.garden_determinism_io import (
    GAP_MARKER_KEY,
    decode_lines,
    read_bounded_lines,
    resolve_activity_path,
)
from agent_ops.garden_determinism_parse import SessionActivity, TurnBuilder
from agent_ops.garden_determinism_render import (
    append_division_digests as append_division_digests,
)
from agent_ops.garden_determinism_render import append_markdown as append_markdown
from agent_ops.garden_determinism_render import (
    garden_summary_line as garden_summary_line,
)
from agent_ops.garden_determinism_render import (
    render_markdown_section as render_markdown_section,
)
from agent_ops.garden_determinism_render import report_to_dict as report_to_dict
from agent_ops.garden_determinism_rules import (
    PATTERN_RECOMMENDATIONS,
    DeterminismHit,
    evaluate_session,
)
from agent_ops.garden_determinism_shell import infer_host

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from agent_ops.garden_determinism_types import SessionLike

DEFAULT_MIN_OCCURRENCES = 2
_MAX_SAMPLE_PATHS = 5


@dataclass(frozen=True)
class DeterminismFinding:
    """One recurring unnecessary-LLM pattern eligible for garden escalation."""

    pattern: PatternKind
    role: Role
    division: str
    sessions: int
    occurrences: int
    transcript_paths: tuple[str, ...]
    recommendation: str

    def finding_line(self) -> str:
        return (
            f"determinism: {self.pattern} [{self.division} | {self.role}] "
            f"x{self.occurrences} — {self.recommendation}"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "pattern": self.pattern,
            "role": self.role,
            "division": self.division,
            "sessions": self.sessions,
            "occurrences": self.occurrences,
            "transcript_paths": list(self.transcript_paths),
            "recommendation": self.recommendation,
            "finding": self.finding_line(),
        }


@dataclass(frozen=True)
class DeterminismReport:
    """Complete deterministic pre-scan summary over overseer and worker transcripts."""

    sessions_scanned: int = 0
    overseer_sessions: int = 0
    worker_sessions: int = 0
    min_occurrences: int = DEFAULT_MIN_OCCURRENCES
    hits: tuple[DeterminismHit, ...] = ()
    recurring: tuple[DeterminismFinding, ...] = ()
    division_counts: tuple[tuple[str, int, int], ...] = ()

    def scoped(self, division_names: set[str]) -> DeterminismReport:
        """Return a report filtered to sessions and hits in ``division_names``."""
        subset = tuple(hit for hit in self.hits if hit.division in division_names)
        matched = [row for row in self.division_counts if row[0] in division_names]
        overseers = sum(row[1] for row in matched)
        workers = sum(row[2] for row in matched)
        return DeterminismReport(
            sessions_scanned=overseers + workers,
            overseer_sessions=overseers,
            worker_sessions=workers,
            min_occurrences=self.min_occurrences,
            hits=subset,
            recurring=_aggregate_recurring(subset, self.min_occurrences),
            division_counts=tuple(matched),
        )


def _aggregate_recurring(
    hits: Sequence[DeterminismHit], min_occurrences: int
) -> tuple[DeterminismFinding, ...]:
    grouped: dict[tuple[PatternKind, Role, str], list[DeterminismHit]] = {}
    for hit in hits:
        grouped.setdefault(
            (hit.pattern, hit.role, hit.division or "general"), []
        ).append(hit)
    findings: list[DeterminismFinding] = []
    for (pattern, role, division), rows in sorted(grouped.items()):
        total = sum(item.occurrences for item in rows)
        if total < min_occurrences:
            continue
        paths = tuple(
            dict.fromkeys(item.transcript_path for item in rows if item.transcript_path)
        )[:_MAX_SAMPLE_PATHS]
        findings.append(
            DeterminismFinding(
                pattern=pattern,
                role=role,
                division=division,
                sessions=len({item.session_key for item in rows}),
                occurrences=total,
                transcript_paths=paths,
                recommendation=PATTERN_RECOMMENDATIONS[pattern],
            )
        )
    findings.sort(
        key=lambda item: (-item.occurrences, item.pattern, item.role, item.division)
    )
    return tuple(findings)


def parse_activity_lines(
    lines: Iterable[str], *, host: str = "", path: Path | None = None
) -> SessionActivity:
    """Extract turn prompts, tools, and shell commands from transcript JSONL lines."""
    objects = decode_lines(lines)
    resolved = host.strip().lower() or infer_host(path, objects)
    builder = TurnBuilder()
    dispatch = {
        "claude": parse_claude,
        "codex": parse_codex,
        "agy": parse_agy,
        "grok": parse_grok,
    }
    parser = dispatch.get(resolved)
    if parser is None:
        return builder.build()
    gap_idx = next(
        (idx for idx, obj in enumerate(objects) if obj.get(GAP_MARKER_KEY) is True),
        None,
    )
    if gap_idx is None:
        parser(objects, builder)
    else:
        parser(objects[:gap_idx], builder)
        builder.mark_gap()
        parser(objects[gap_idx + 1 :], builder)
    return builder.build()


def parse_session_activity(transcript_path: str, host: str = "") -> SessionActivity:
    """Read and parse bounded turn activity from one host transcript on disk."""
    if not transcript_path:
        return SessionActivity()
    target = resolve_activity_path(transcript_path, host)
    if not target.is_file():
        return SessionActivity()
    return parse_activity_lines(read_bounded_lines(target), host=host, path=target)


def audit_sessions(
    sessions: Sequence[SessionLike],
    *,
    cutoff: float | None = None,
    min_occurrences: int = DEFAULT_MIN_OCCURRENCES,
) -> DeterminismReport:
    """Run the deterministic pre-scan over recorded overseer and worker sessions."""
    overseer_count = 0
    div_tally: dict[str, list[int]] = {}
    hits: list[DeterminismHit] = []
    for rec in sessions:
        activity = parse_session_activity(rec.transcript_path, rec.host)
        role = classify_role(rec, activity)
        bucket = div_tally.setdefault(rec.division, [0, 0])
        if role == "overseer":
            overseer_count += 1
            bucket[0] += 1
        else:
            bucket[1] += 1
        hits.extend(evaluate_session(rec, activity, cutoff=cutoff))
    hits.sort(
        key=lambda item: (
            -item.occurrences,
            item.pattern,
            item.role,
            item.division,
            item.session_key,
        )
    )
    threshold = max(1, min_occurrences)
    counts = tuple((div, pair[0], pair[1]) for div, pair in sorted(div_tally.items()))
    return DeterminismReport(
        sessions_scanned=len(sessions),
        overseer_sessions=overseer_count,
        worker_sessions=len(sessions) - overseer_count,
        min_occurrences=threshold,
        hits=tuple(hits),
        recurring=_aggregate_recurring(hits, threshold),
        division_counts=counts,
    )


def collect_findings(
    report: DeterminismReport, by_div: dict[str, list[str]]
) -> list[str]:
    """Return structured recurring finding lines and record each under its division."""
    lines: list[str] = []
    for item in report.recurring:
        line = item.finding_line()
        lines.append(line)
        by_div.setdefault(item.division or "general", []).append(line)
    return lines
