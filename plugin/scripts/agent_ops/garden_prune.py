"""Deterministic upkeep and archiving for briefs, decisions, and handoffs."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import (
    brief_records,
    briefs,
    consolidate,
    divisions,
    garden_prune_decisions,
    garden_prune_handoffs,
)

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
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

    def write_lock(self, path: Path) -> AbstractContextManager[None]:
        """Only a mutating sweep needs to create and lock a sibling file."""
        return nullcontext() if self.dry_run else divisions.file_lock(path)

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
    consolidation: tuple[str, ...] | None = None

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
        if self.consolidation is None and not self.has_activity:
            return markdown
        lines = [markdown.rstrip("\n")]
        if self.consolidation is not None:
            lines.extend(("", "## Consolidation (report only)", ""))
            lines.extend(f"- {line}" for line in self.consolidation)
        if self.has_activity:
            lines.extend(("", "## Upkeep", "", f"- {self.summary_line()}"))
        return "\n".join(lines) + "\n"


def _classify_brief(brief: brief_records.Brief, now: float, policy: PrunePolicy) -> str:
    if brief.resolved is not None:
        return "archive"
    age = now - brief.created
    if brief.severity != "info" or brief.work == "action" or brief.has_hold:
        return "stale" if age >= policy.retention_seconds else "keep"
    if brief.handoff_id or brief.work not in ("", "history"):
        return "keep"
    limit = (
        policy.heartbeat_seconds
        if brief_records.is_heartbeat_brief(brief)
        else policy.retention_seconds
    )
    return "archive" if age >= limit else "keep"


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
    sweep: brief_records.Retention,
) -> tuple[int, int, int, list[tuple[str, str]]]:
    archived_rows: list[dict[str, object]] = []
    kept_rows: list[dict[str, object]] = []
    stale_items: list[tuple[str, str]] = []
    kept_count = 0
    with policy.write_lock(path):
        for raw in brief_records.checked_ledger(path):
            brief = brief_records.brief_from_json(raw)
            if brief is None:
                kept_rows.append(raw)
                continue
            retained = sweep.retain(brief)
            if sweep.allowed is not None and brief.division not in sweep.allowed:
                kept_rows.append(raw)
                continue
            action = _classify_brief(brief, now, policy)
            if action == "archive" and not retained:
                archived_rows.append(raw)
                continue
            kept_rows.append(raw)
            kept_count += 1
            if action == "stale":
                stale_items.append(_stale_brief_entry(brief, now))
        if archived_rows and not policy.dry_run:
            garden_prune_decisions.append_archive(
                archive_root / f"{path.stem}.jsonl", archived_rows, now
            )
            divisions.write_json_list(path, kept_rows)
    return len(archived_rows), kept_count, len(stale_items), stale_items


def _unreadable_archives(
    state_dir: Path, allowed: frozenset[str] | None
) -> list[tuple[str, str]]:
    """One finding per division whose brief archive cannot be read in full."""
    return [
        (
            path.stem,
            f"unreadable brief archive [{path.stem}] archive/briefs/{path.name}: "
            "its ready-work receipts stay open until it is repaired",
        )
        for path in sorted((state_dir / "archive" / "briefs").glob("*.jsonl"))
        if (allowed is None or path.stem in allowed)
        and briefs.archived_briefs(path.stem, state_dir) is None
    ]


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
    consolidation = (
        consolidate.garden_report(
            state_dir,
            brief_records.brief_from_json,
            now=now,
            allowed=allowed_divisions,
        )
        if policy.enabled
        else None
    )
    try:
        sweep = brief_records.Retention.load(
            state_dir,
            allowed_divisions,
            garden_prune_handoffs.handoff_queue_files(state_dir / "handoffs"),
        )
    except (ValueError, OSError, OverflowError) as exc:
        return PruneSummary(
            dry_run=True, stale_findings=(str(exc),), consolidation=consolidation
        )
    briefs_archived = 0
    briefs_kept = 0
    briefs_stale = 0
    stale_pairs: list[tuple[str, str]] = []
    briefs_folder = state_dir / "briefs"
    archive_root = state_dir / "archive" / "briefs"
    for path in sorted(briefs_folder.glob("*.json")):
        b_arch, b_kept, b_stale, b_items = _prune_briefs_file(
            path, archive_root, now, policy, sweep
        )
        briefs_archived += b_arch
        briefs_kept += b_kept
        briefs_stale += b_stale
        stale_pairs.extend(b_items)
    stale_pairs.extend(_unreadable_archives(state_dir, allowed_divisions))
    dec = garden_prune_decisions.prune_decisions(
        state_dir, now, policy, allowed_divisions
    )
    stale_pairs.extend(dec.stale_items)
    h_arch, h_kept = garden_prune_handoffs.prune_handoffs(
        state_dir, now, policy, allowed_divisions, frozenset(sweep.linked)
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
        consolidation=consolidation,
    )
