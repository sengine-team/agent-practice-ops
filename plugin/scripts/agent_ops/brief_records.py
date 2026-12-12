"""Structured briefs and their on-disk representation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject

Severity = Literal["info", "decision", "blocker"]
SEVERITIES: tuple[Severity, ...] = ("info", "decision", "blocker")


@dataclass(frozen=True)
class BriefInput:
    """Parameters for filing a new division brief."""

    division: str
    title: str
    summary: str
    severity: Severity = "decision"
    repo: str = ""
    run_id: str = ""


@dataclass(frozen=True)
class Brief:
    """One structured status, decision, or blocker filed by a division leader."""

    id: str
    division: str
    title: str
    summary: str
    severity: Severity
    created: float
    repo: str = ""
    run_id: str = ""
    resolved: float | None = None

    @property
    def status(self) -> str:
        return "resolved" if self.resolved is not None else "open"

    @property
    def is_worker_result(self) -> bool:
        """Identify dispatch results without counting the automatic Stop notice."""
        legacy = (
            f"Worker {self.run_id} stopped without filing a manual brief; "
            "inspect its pane or git status if action is needed."
        )
        return bool(self.run_id) and self.summary not in {
            stop_summary(self.run_id),
            legacy,
        }

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "division": self.division,
            "title": self.title,
            "summary": self.summary,
            "severity": self.severity,
            "repo": self.repo,
            "run_id": self.run_id,
            "created": self.created,
            "resolved": self.resolved,
        }


def parse_severity(text: str) -> Severity:
    for sev in SEVERITIES:
        if sev == text:
            return sev
    raise ValueError(
        f"invalid severity {text!r}; expected one of {', '.join(SEVERITIES)}"
    )


def filter_briefs(
    items: list[Brief], status: str, severities: frozenset[str]
) -> list[Brief]:
    return [
        item
        for item in items
        if status in ("all", item.status)
        and (not severities or item.severity in severities)
    ]


def parse_severity_filter(text: str) -> frozenset[str]:
    return frozenset(parse_severity(word.strip()) for word in text.split(","))


def brief_from_json(raw: JsonObject) -> Brief | None:
    bid, div = raw.get("id"), raw.get("division")
    title, summary = raw.get("title"), raw.get("summary")
    sev_raw, created = raw.get("severity"), raw.get("created")
    if not (
        isinstance(bid, str)
        and isinstance(div, str)
        and isinstance(title, str)
        and isinstance(summary, str)
        and isinstance(sev_raw, str)
        and isinstance(created, (int, float))
    ):
        return None
    try:
        sev = parse_severity(sev_raw)
    except ValueError:
        sev = "decision"
    resolved_raw = raw.get("resolved")
    resolved = float(resolved_raw) if isinstance(resolved_raw, (int, float)) else None
    repo_raw, run_raw = raw.get("repo"), raw.get("run_id")
    return Brief(
        id=bid,
        division=div,
        title=title,
        summary=summary,
        severity=sev,
        created=float(created),
        repo=repo_raw if isinstance(repo_raw, str) else "",
        run_id=run_raw if isinstance(run_raw, str) else "",
        resolved=resolved,
    )


_HEARTBEAT_PREFIX = "Dispatched worker ended a turn"
ACTIONABLE_SEVERITIES: frozenset[str] = frozenset({"blocker", "decision"})


@dataclass(frozen=True)
class BriefFilterResult:
    """Filtered briefs plus exact counts omitted by deterministic context rules."""

    items: tuple[Brief, ...]
    collapsed_counts: dict[str, int]
    omitted_heartbeats: int = 0
    omitted_info: int = 0
    omitted_superseded: int = 0

    def omitted_notes(self) -> list[str]:
        notes: list[str] = []
        if self.omitted_info:
            notes.append(f"{self.omitted_info:,} routine info")
        if self.omitted_heartbeats:
            notes.append(f"{self.omitted_heartbeats:,} heartbeats")
        if self.omitted_superseded:
            notes.append(f"{self.omitted_superseded:,} superseded")
        return notes


def is_heartbeat_brief(brief: Brief) -> bool:
    """Identify automatic end-of-turn worker heartbeat notices."""
    if brief.title.startswith(_HEARTBEAT_PREFIX):
        return True
    return bool(brief.run_id) and not brief.is_worker_result


def _subject_key(brief: Brief) -> tuple[str, ...]:
    if brief.run_id:
        return (brief.division, "run", brief.run_id)
    normalized = " ".join(brief.title.lower().split())
    return (brief.division, "subject", brief.repo.lower(), normalized)


def filter_context_briefs(
    items: list[Brief],
    *,
    include_heartbeats: bool = False,
    actionable_only: bool = False,
    collapse_duplicates: bool = True,
) -> BriefFilterResult:
    """Filter heartbeats, routine info (for oversee), and collapse superseded items."""
    omitted_hb = 0
    omitted_info = 0
    omitted_dup = 0
    kept: list[Brief] = []
    counts: dict[str, int] = {}
    seen: dict[tuple[str, ...], str] = {}
    for brief in items:
        if not include_heartbeats and is_heartbeat_brief(brief):
            omitted_hb += 1
            continue
        if actionable_only and brief.severity not in ACTIONABLE_SEVERITIES:
            omitted_info += 1
            continue
        if collapse_duplicates:
            key = _subject_key(brief)
            if key in seen:
                counts[seen[key]] = counts.get(seen[key], 1) + 1
                omitted_dup += 1
                continue
            seen[key] = brief.id
            counts[brief.id] = 1
        kept.append(brief)
    return BriefFilterResult(tuple(kept), counts, omitted_hb, omitted_info, omitted_dup)


def stop_summary(dispatch_id: str) -> str:
    return (
        f"Worker {dispatch_id} ended a turn without filing a manual brief. "
        "Completion is unconfirmed."
    )
