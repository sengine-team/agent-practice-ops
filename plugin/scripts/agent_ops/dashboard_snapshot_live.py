"""Adapt native read-only Agent Ops stores to dashboard snapshot samples."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, TypeIs

from agent_ops import (
    briefs,
    decision_dashboard,
    decision_records,
    dispatch_queue_store,
    dispatch_worktree_store,
    division_status_collect,
    divisions,
    merge_holds,
)
from agent_ops.division_status_collect import dashboard_root as dashboard_root

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.dashboard_snapshot import DashboardSnapshot
    from agent_ops.dashboard_snapshot_rows import Row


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


def _is_list(raw: object) -> TypeIs[list[object]]:
    return isinstance(raw, list)


def _ledger_rows(path: Path) -> list[decision_records.JsonObject]:
    try:
        raw: object = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=decision_records.JsonObject,
        )
    except FileNotFoundError:
        return []
    if not _is_list(raw):
        raise ValueError("Expected a JSON array of ledger rows")
    rows = [row for row in raw if isinstance(row, decision_records.JsonObject)]
    if len(rows) != len(raw):
        raise ValueError("Invalid JSON ledger row")
    return rows


def _open_decision_briefs() -> dict[str, briefs.Brief]:
    current: dict[str, briefs.Brief] = {}
    try:
        paths = sorted(briefs.briefs_dir().iterdir())
    except FileNotFoundError:
        return current
    for path in paths:
        if path.suffix != ".json":
            continue
        for row in _ledger_rows(path):
            brief = briefs.brief_from_json(row)
            if brief is None:
                raise ValueError("Invalid brief record")
            if brief.severity == "decision" and brief.resolved is None:
                current[brief.id] = brief
    return current


def _decisions(now: float) -> Sequence[Row]:
    native = _ledger_rows(decision_records.path_for_decisions())
    current_briefs = _open_decision_briefs()
    rows = [
        r
        for r in native
        if r.get("source") != "brief" or str(r.get("id")) in current_briefs
    ]
    snapshot = decision_dashboard.snapshot_now(
        (lambda: rows, lambda: tuple(current_briefs.values())),
        now,
        decision_dashboard.DashboardOptions(show_all=True),
    )
    questions = {
        r.get("id"): r.get("question") for r in rows if isinstance(r.get("id"), str)
    }
    return [
        {
            **asdict(item),
            "repo": Path(item.repo).name,
            "question": questions.get(item.id) or item.title,
        }
        for tier in snapshot.tiers
        for item in tier.items
    ]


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
        ("decisions", lambda: {"decisions": _decisions(now)}),
        ("holds", lambda: {"holds": _holds(root)}),
    ):
        try:
            snapshot.observe(source, load(), now)
        except (ValueError, OverflowError, merge_holds.HoldStoreError):
            snapshot.fail(source, "corrupt")
        except OSError:
            snapshot.fail(source, "unavailable")
