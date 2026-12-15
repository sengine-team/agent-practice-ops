"""Deterministic upkeep and archiving for briefs, decisions, and handoffs."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import (
    brief_records,
    divisions,
    garden_prune_decisions,
    garden_prune_handoffs,
)

if TYPE_CHECKING:
    from pathlib import Path

DEFAULT_RETENTION_DAYS = 3.0
DEFAULT_HEARTBEAT_HOURS = 24.0


@dataclass(frozen=True)
class PrunePolicy:
    """Retention thresholds and dry-run switch for deterministic garden upkeep."""

    retention_days: float = DEFAULT_RETENTION_DAYS
    heartbeat_hours: float = DEFAULT_HEARTBEAT_HOURS
    dry_run: bool = False
    enabled: bool = True

    @property
    def retention_seconds(self) -> float:
        return max(0.0, self.retention_days) * 86400.0

    @property
    def heartbeat_seconds(self) -> float:
        return min(max(0.0, self.heartbeat_hours) * 3600.0, self.retention_seconds)


DEFAULT_POLICY = PrunePolicy()


@dataclass(frozen=True)
class PruneSummary:
    """Exact counts archived, kept, and flagged stale during one upkeep pass."""

    briefs_archived: int = 0
    briefs_kept: int = 0
    briefs_flagged_stale: int = 0
    decisions_archived: int = 0
    decisions_kept: int = 0
    decisions_flagged_stale: int = 0
    handoffs_archived: int = 0
    handoffs_kept: int = 0
    stale_findings: tuple[str, ...] = ()
    stale_by_division: tuple[tuple[str, str], ...] = ()
    dry_run: bool = False

    @property
    def has_activity(self) -> bool:
        total = (
            self.briefs_archived
            + self.briefs_kept
            + self.decisions_archived
            + self.decisions_kept
            + self.handoffs_archived
            + self.handoffs_kept
        )
        return self.dry_run or total > 0

    def summary_line(self) -> str:
        tag = "upkeep (dry-run)" if self.dry_run else "upkeep"
        stale_b = (
            f" ({self.briefs_flagged_stale} stale)" if self.briefs_flagged_stale else ""
        )
        stale_d = (
            f" ({self.decisions_flagged_stale} stale)"
            if self.decisions_flagged_stale
            else ""
        )
        return (
            f"{tag}: briefs {self.briefs_archived} archived / {self.briefs_kept} kept{stale_b}; "
            f"decisions {self.decisions_archived} archived / {self.decisions_kept} kept{stale_d}; "
            f"handoffs {self.handoffs_archived} archived / {self.handoffs_kept} kept"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "briefs_archived": self.briefs_archived,
            "briefs_kept": self.briefs_kept,
            "briefs_flagged_stale": self.briefs_flagged_stale,
            "decisions_archived": self.decisions_archived,
            "decisions_kept": self.decisions_kept,
            "decisions_flagged_stale": self.decisions_flagged_stale,
            "handoffs_archived": self.handoffs_archived,
            "handoffs_kept": self.handoffs_kept,
            "stale_findings": list(self.stale_findings),
        }

    def append_markdown(self, markdown: str) -> str:
        if not self.has_activity:
            return markdown
        lines = [markdown.rstrip("\n"), "", "## Upkeep", "", f"- {self.summary_line()}"]
        return "\n".join(lines) + "\n"


def _classify_brief(
    brief: brief_records.Brief, now: float, policy: PrunePolicy
) -> tuple[str, brief_records.Brief]:
    if brief.resolved is not None:
        return "archive", brief
    age = now - brief.created
    if brief_records.is_heartbeat_brief(brief):
        return (
            ("archive", replace(brief, resolved=now))
            if age >= policy.heartbeat_seconds
            else ("keep", brief)
        )
    if brief.severity == "info":
        return (
            ("archive", replace(brief, resolved=now))
            if age >= policy.retention_seconds
            else ("keep", brief)
        )
    return ("stale" if age >= policy.retention_seconds else "keep"), brief


def _stale_brief_entry(brief: brief_records.Brief, now: float) -> tuple[str, str]:
    days = garden_prune_decisions.age_days(now, brief.created)
    line = (
        f"stale brief [{brief.division} | {brief.severity}] "
        f"{brief.title} ({brief.id}, {days}d old)"
    )
    return brief.division, line


def _prune_briefs_file(
    path: Path,
    archive_root: Path,
    now: float,
    policy: PrunePolicy,
    allowed: frozenset[str] | None,
) -> tuple[int, int, int, list[tuple[str, str]]]:
    archived_rows: list[dict[str, object]] = []
    kept_rows: list[dict[str, object]] = []
    stale_items: list[tuple[str, str]] = []
    kept_count = 0
    with divisions.file_lock(path):
        for raw in divisions.read_json_list(path):
            brief = brief_records.brief_from_json(raw)
            if brief is None:
                continue
            if allowed is not None and brief.division not in allowed:
                kept_rows.append(brief.to_dict())
                continue
            action, updated = _classify_brief(brief, now, policy)
            if action == "archive":
                archived_rows.append(updated.to_dict())
                continue
            kept_rows.append(updated.to_dict())
            kept_count += 1
            if action == "stale":
                stale_items.append(_stale_brief_entry(updated, now))
        if archived_rows and not policy.dry_run:
            garden_prune_decisions.append_archive(
                archive_root / f"{path.stem}.jsonl", archived_rows, now
            )
            divisions.write_json_list(path, kept_rows)
    return len(archived_rows), kept_count, len(stale_items), stale_items


def append_markdown(markdown: str, upkeep: PruneSummary | None) -> str:
    """Append the upkeep section when pruning ran."""
    return markdown if upkeep is None else upkeep.append_markdown(markdown)


def run_for_garden(
    state_dir: Path,
    *,
    now: float,
    policy: PrunePolicy,
    allowed_divisions: frozenset[str] | None,
    by_div: dict[str, list[str]],
) -> tuple[PruneSummary | None, tuple[str, ...]]:
    """Validate retention, collect stale findings, and prune only when enabled."""
    if policy.retention_days < 0:
        raise ValueError(
            f"invalid --retention-days {policy.retention_days!r}; must be >= 0"
        )
    upkeep = run_upkeep(
        state_dir,
        now=now,
        policy=policy,
        allowed_divisions=allowed_divisions,
    )
    for div_name, line in upkeep.stale_by_division:
        by_div.setdefault(div_name, []).append(line)
    return (upkeep if policy.enabled else None), upkeep.stale_findings


def run_upkeep(
    state_dir: Path,
    *,
    now: float,
    policy: PrunePolicy = DEFAULT_POLICY,
    allowed_divisions: frozenset[str] | None = None,
) -> PruneSummary:
    """Archive aged/resolved briefs, decisions, and handoffs while flagging stale blockers."""
    policy = policy if policy.enabled else replace(policy, dry_run=True)
    briefs_archived = 0
    briefs_kept = 0
    briefs_stale = 0
    stale_pairs: list[tuple[str, str]] = []
    briefs_folder = state_dir / "briefs"
    if briefs_folder.is_dir():
        archive_root = state_dir / "archive" / "briefs"
        for path in sorted(briefs_folder.glob("*.json")):
            b_arch, b_kept, b_stale, b_items = _prune_briefs_file(
                path, archive_root, now, policy, allowed_divisions
            )
            briefs_archived += b_arch
            briefs_kept += b_kept
            briefs_stale += b_stale
            stale_pairs.extend(b_items)
    dec = garden_prune_decisions.prune_decisions(
        state_dir, now, policy, allowed_divisions
    )
    stale_pairs.extend(dec.stale_items)
    h_arch, h_kept = garden_prune_handoffs.prune_handoffs(
        state_dir, now, policy, allowed_divisions
    )
    return PruneSummary(
        briefs_archived=briefs_archived,
        briefs_kept=briefs_kept,
        briefs_flagged_stale=briefs_stale,
        decisions_archived=dec.archived,
        decisions_kept=dec.kept,
        decisions_flagged_stale=dec.flagged_stale,
        handoffs_archived=h_arch,
        handoffs_kept=h_kept,
        stale_findings=tuple(line for _, line in stale_pairs),
        stale_by_division=tuple(stale_pairs),
        dry_run=policy.dry_run,
    )
