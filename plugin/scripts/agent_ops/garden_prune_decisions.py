"""Decision archiving and shared JSONL archive writer for deterministic garden upkeep."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.garden_prune import PrunePolicy


@dataclass(frozen=True)
class DecisionPruneResult:
    archived: int = 0
    kept: int = 0
    flagged_stale: int = 0
    stale_items: tuple[tuple[str, str], ...] = ()


def append_archive(
    dest: Path, rows: Sequence[Mapping[str, object]], archived_at: float
) -> None:
    """Append archived records to a JSONL file under its lock."""
    if not rows:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with divisions.file_lock(dest), dest.open("a", encoding="utf-8") as handle:
        for row in rows:
            record = dict(row)
            record["archived_at"] = archived_at
            _ = handle.write(json.dumps(record, sort_keys=True) + "\n")


def age_days(now: float, created: float) -> int:
    return max(1, int((now - created) // 86400.0))


def _decision_stamp(row: JsonObject) -> float:
    stamps = [
        float(val)
        for key in ("answered", "cleared", "reappeared", "seen", "created")
        if isinstance((val := row.get(key)), (int, float)) and not isinstance(val, bool)
    ]
    return max(stamps, default=float("inf"))


def _dashboard_routing_pending(row: JsonObject) -> bool:
    if (
        row.get("dashboard_answer_request") is not None
        and row.get("acknowledged") is None
    ):
        return True
    dispositions = row.get("dashboard_dispositions")
    return isinstance(dispositions, JsonObject) and any(
        action.get("acknowledged") is None
        for action in dispositions.values()
        if isinstance(action, JsonObject)
    )


def _classify_decision(row: JsonObject, now: float, policy: PrunePolicy) -> str:
    if row.get("active") is True or _dashboard_routing_pending(row):
        return "keep"
    answered = row.get("answer") is not None
    terminal_fields: tuple[str, ...] = ("cleared", "local_disposition")
    if answered:
        terminal_fields += ("acknowledged",)
    if any(row.get(key) is not None for key in terminal_fields):
        return "archive"
    if not now - _decision_stamp(row) >= policy.retention_seconds:
        return "keep"
    return "archive" if answered or row.get("kind") != "question" else "stale"


def _stale_decision_entry(row: JsonObject, div: str, now: float) -> tuple[str, str]:
    stamp = _decision_stamp(row)
    did = str(row.get("id") or "?")
    subject = str(row.get("title") or row.get("pane") or "decision")
    return div, f"stale decision [{div}] {subject} ({did}, {age_days(now, stamp)}d old)"


def _row_division(row: JsonObject) -> str:
    raw = row.get("division")
    return raw if isinstance(raw, str) and raw else "general"


def prune_decisions(
    state_dir: Path,
    now: float,
    policy: PrunePolicy,
    allowed: frozenset[str] | None,
) -> DecisionPruneResult:
    """Archive resolved/aged decisions into ``archive/decisions.jsonl``."""
    path = state_dir / "decisions.json"
    if not path.is_file():
        return DecisionPruneResult()
    archived_rows: list[JsonObject] = []
    kept_rows: list[JsonObject] = []
    stale_items: list[tuple[str, str]] = []
    kept_count = 0
    with policy.write_lock(path):
        for row in divisions.read_json_list(path):
            div = _row_division(row)
            if allowed is not None and div not in allowed:
                kept_rows.append(row)
                continue
            action = _classify_decision(row, now, policy)
            if action == "archive":
                archived_rows.append(row)
                continue
            kept_rows.append(row)
            kept_count += 1
            if action == "stale":
                stale_items.append(_stale_decision_entry(row, div, now))
        if archived_rows and not policy.dry_run:
            append_archive(
                state_dir / "archive" / "decisions.jsonl", archived_rows, now
            )
            divisions.write_json_list(path, kept_rows)
    return DecisionPruneResult(
        len(archived_rows), kept_count, len(stale_items), tuple(stale_items)
    )


_DELIVERED = re.compile(r"New handoff queued for division[^\n]*\n- (h-[^:\s]+):")


def spent_deliveries(files: Sequence[Path]) -> set[str]:
    """Inbox delivery notices whose announced handoff is no longer open."""
    rows = [raw for path in files for raw in divisions.read_json_list(path)]
    live = {raw.get("id") for raw in rows if raw.get("done") is None}
    return {
        str(raw.get("id"))
        for raw in rows
        if raw.get("inbox") is True
        and str(raw.get("id")).startswith("h-message-")
        and (found := _DELIVERED.search(str(raw.get("message") or "")))
        and found.group(1) not in live
    }
