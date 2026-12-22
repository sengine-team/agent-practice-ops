"""Keep a single owner question for each original Intake graph request."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.brief_records import Brief, BriefInput, brief_from_json
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from pathlib import Path

QUEUE = "agent-practice"
PREFIX = "intake-proposed:"
_LIMIT = 5


class BackfillFull(ValueError):
    """The source division already has its five open backfill questions."""


def validate(item: BriefInput) -> None:
    if not re.fullmatch(r"intake-proposed:\S+", item.key):
        raise ValueError("Use --key intake-proposed:<original graph ID>")
    if (item.division, item.severity, item.run_id) != (QUEUE, "decision", ""):
        raise ValueError("Intake requires an Agent Practice decision without a run")
    if not re.fullmatch(r"[\w.-]+", item.source_division):
        raise ValueError("Specify the owning --source-division")
    if not all(x.strip() for x in (item.title, item.summary, item.repo)):
        raise ValueError("Intake requires a title, summary and repository")


def _read(path: Path) -> list[Brief]:
    """Fail closed on a damaged live store or archive instead of filing twice."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    if path.suffix == ".jsonl":
        text = "[" + ",".join(s for s in text.splitlines() if s.strip()) + "]"
    rows: object = json.loads(text, object_pairs_hook=JsonObject)
    if not is_list(rows):
        raise ValueError(f"Invalid brief ledger {path}")
    items: list[Brief] = []
    for row in rows:
        if not isinstance(row, JsonObject) or not (item := brief_from_json(row)):
            raise ValueError(f"Invalid brief in {path}")
        items.append(item)
    return items


def _archive(target: Path) -> Path:
    return target.parents[1] / "archive" / "briefs" / target.with_suffix(".jsonl").name


def lookup(target: Path, created: Brief) -> tuple[list[Brief], Brief | None]:
    """Called under the canonical queue lock, including the eventual insertion."""
    current = _read(target)
    for rows in (current, _read(_archive(target))):
        for old in rows:
            if old.key == created.key:
                return current, old
            if (
                not old.key
                and old.severity == "decision"
                and old.repo == created.repo
                and created.key in old.summary.splitlines()
            ):
                return current, old
    if created.backfill:
        pending = sum(
            b.backfill
            and b.resolved is None
            and b.source_division == created.source_division
            for b in current
        )
        if pending >= _LIMIT:
            raise BackfillFull(f"Backfill full for {created.source_division}")
    return current, None


def proposed_dispositions(state_dir: Path | None = None) -> set[str]:
    """Return original request IDs already resolved or answered through Oversee."""
    root = state_dir if state_dir is not None else divisions.state_path()
    target = root / "briefs" / f"{QUEUE}.json"
    items = _read(target) + _read(_archive(target))
    decisions = divisions.read_json_list(root / "decisions.json")
    decisions.extend(divisions.read_json_lines(root / "archive" / "decisions.jsonl"))
    answered = {
        row.get("id")
        for row in decisions
        if row.get("source") == "brief"
        and row.get("answer")
        and not row.get("withdrawal")
    }
    return {
        item.key.removeprefix(PREFIX)
        for item in items
        if item.key.startswith(PREFIX)
        and (item.resolved is not None or item.id in answered)
    }
