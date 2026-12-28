"""Adapt native read-only Agent Ops stores to dashboard snapshot samples."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    decision_briefs,
    decision_choices,
    decision_dashboard,
    decision_records,
    dispatch_queue_store,
    dispatch_worktree_store,
    division_status_collect,
    divisions,
    merge_holds,
)
from agent_ops.dashboard_snapshot_rows import (
    decision_notes,
    deferred_decision,
    observed_decision,
    text,
)
from agent_ops.division_status_collect import dashboard_root as dashboard_root

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.dashboard_snapshot import DashboardSnapshot
    from agent_ops.dashboard_snapshot_rows import Choice, Row


def _queue(now: float) -> Sequence[Row]:
    return [
        {
            "id": e.id,
            "label": e.task or e.id,
            "division": e.division,
            "repo": Path(e.repo).name,
            "queued_at": e.queued_at,
            "priority": dispatch_queue_store.aged(e, now),
        }
        for e in dispatch_queue_store.entries(now, read_only=True)
    ]


def _open_decision_briefs() -> dict[str, briefs.Brief]:
    current: dict[str, briefs.Brief] = {}
    try:
        paths = sorted(briefs.briefs_dir().iterdir())
    except FileNotFoundError:
        return current
    for path in paths:
        if path.suffix != ".json":
            continue
        for row in decision_records.strict_rows(path):
            brief = briefs.brief_from_json(row)
            if brief is None:
                raise ValueError("Invalid brief record")
            if brief.severity == "decision" and brief.resolved is None:
                current[brief.id] = brief
    return current


def _decisions(now: float) -> tuple[Sequence[Row], Mapping[str, Sequence[Choice]]]:
    native = decision_records.current_rows()
    current_briefs = _open_decision_briefs()
    brief_rows = {
        key: decision_briefs.brief_source(brief)
        for key, brief in current_briefs.items()
    }
    current = [
        row
        for row in native
        if row.get("source") != "brief"
        or decision_briefs.matches_reviewed_brief(
            row, brief_rows.get(text(row.get("id")))
        )
    ]
    duplicates = decision_briefs.live_duplicate_ids(native, brief_rows)
    pending = {
        text(row.get("id"))
        for row in current
        if decision_records.dashboard_eligible(row, duplicates)
        and not decision_choices.stale(row)
    }
    dashboard = decision_dashboard.snapshot_now(
        (lambda: current, lambda: tuple(current_briefs.values())),
        now,
        decision_dashboard.DashboardOptions(show_all=True),
    )
    notes = {text(row.get("id")): decision_notes(row) for row in native}
    items = [
        observed_decision(asdict(item), notes.get(item.id, {}), pending)
        for tier in dashboard.tiers
        for item in tier.items
    ]
    items.extend(
        deferred_decision(row, notes[text(row.get("id"))], now)
        for row in native
        if row.get("tabled") is not None
    )
    return items, _choices(native)


def _choices(
    native: Sequence[decision_records.JsonObject],
) -> Mapping[str, Sequence[Choice]]:
    return {
        text(row.get("id")): [{"id": key, "label": label} for key, label in options]
        for row in native
        if (options := decision_choices.current(row))
    }


def refresh_decisions(snapshot: DashboardSnapshot, now: float) -> None:
    """Refresh only the native decision sample after a dashboard action commits."""
    try:
        rows, choices = _decisions(now)
        snapshot.observe("decisions", {"decisions": rows}, now, choices=choices)
    except (
        ValueError,
        OverflowError,
        decision_records.DecisionSourceCorrupt,
        merge_holds.HoldStoreError,
    ):
        snapshot.fail("decisions", "corrupt")
    except OSError:
        snapshot.fail("decisions", "unavailable")


def _dispatches() -> Sequence[Row]:
    waiting = {
        b.run_id
        for b in briefs.list_briefs()
        if b.severity in {"decision", "blocker"} and b.run_id
    }
    return [
        {
            "id": w.dispatch_id,
            "label": w.goal or w.dispatch_id,
            "division": w.division,
            "repo": Path(w.repo).name,
            "state": "waiting on lead" if w.dispatch_id in waiting else "launched",
            "created_at": w.created_at,
        }
        for w in dispatch_worktree_store.load_worktrees()
        if w.status == "active"
    ]


def _holds(root: Path) -> Sequence[Row]:
    return [
        {
            "id": h.id,
            "target_id": h.key,
            "reason": h.reason,
            "authority": h.authority,
            "state": "open" if h.released is None else "released",
            "created_at": h.created,
            "released_at": h.released,
        }
        for h in merge_holds.load_holds(root)
    ]


def collect(snapshot: DashboardSnapshot, root: Path, now: float) -> None:
    """Refresh each source independently. Retain last-good samples on failure."""

    def runs() -> Mapping[str, Sequence[Row]]:
        return {"runs": division_status_collect.dashboard_runs(root, now)}

    def inventory() -> Mapping[str, Sequence[Row]]:
        result = division_status_collect.dashboard_herdr()
        counts = briefs.work_counter(divisions.load_divisions(), root)
        for row in result["divisions"]:
            values = counts(str(row["id"]))
            if values.get("incomplete"):
                raise ValueError("Incomplete work evidence")
            row.update(values)
        return result

    for source, load in (
        ("herdr", inventory),
        ("runs", runs),
        ("dispatches", lambda: {"dispatches": _dispatches()}),
        ("queue", lambda: {"queue": _queue(now)}),
        ("holds", lambda: {"holds": _holds(root)}),
    ):
        try:
            snapshot.observe(source, load(), now)
        except (ValueError, OverflowError, merge_holds.HoldStoreError):
            snapshot.fail(source, "corrupt")
        except OSError:
            snapshot.fail(source, "unavailable")
    refresh_decisions(snapshot, now)
