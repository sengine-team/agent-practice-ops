"""Brief, handoff, and garden-file collectors for division status and snapshots."""

from __future__ import annotations

from itertools import chain
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, divisions_match

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


def store_rows(root: Path, dirname: str, *extra: Path) -> list[JsonObject]:
    paths = (*sorted((root / dirname).glob("*.json")), *extra)
    return list(chain.from_iterable(map(divisions.read_json_list, paths)))


def classified_rows(
    root: Path, evidence: briefs.WorkEvidence
) -> list[tuple[JsonObject, str]]:
    return classify(store_rows(root, "briefs", root / "briefs.json"), evidence)


def classify(
    rows: list[JsonObject], evidence: briefs.WorkEvidence
) -> list[tuple[JsonObject, str]]:
    result: list[tuple[JsonObject, str]] = []
    for row in rows:
        if item := briefs.brief_from_json(row):
            state = evidence.classify(item)
        else:
            legacy = True if row.get("status") == "resolved" else None
            state = "open" if row.get("resolved", legacy) is None else "resolved"
        result.append((row, state))
    return result


def row_division(row: JsonObject, loaded: dict[str, divisions.Division]) -> str:
    raw = str(row.get("division") or "").strip()
    if not raw.startswith("agent:"):
        return raw
    found = divisions.find_desk(raw.removeprefix("agent:"), loaded)
    return found.name if found is not None else raw


def _is_mirror(row: JsonObject, pending_ids: set[str]) -> bool:
    msg = str(row.get("message") or "")
    return any(f"- {hid}:" in msg for hid in pending_ids)


def handoff_rows(root: Path) -> list[tuple[JsonObject, bool]]:
    rows = store_rows(root, "handoffs", root / "handoffs.json")
    queue = briefs.canonical_handoffs(list(filter(briefs.pending_handoff, rows)))
    q_ids = {hid for r in queue if isinstance(hid := r.get("id"), str) and hid}
    inbox = [
        r
        for r in store_rows(root, "handoffs/inbox")
        if briefs.pending_handoff(r)
        and r.get("delivered") is None
        and not _is_mirror(r, q_ids)
    ]
    return [*((r, False) for r in queue), *((r, True) for r in inbox)]


def _allowed_set(
    division_name: str, loaded: dict[str, divisions.Division]
) -> set[str] | None:
    if not division_name:
        return None
    if division_name in loaded:
        return set(divisions_match.descendant_names(division_name, loaded))
    return {division_name}


def _handoff_label(row: JsonObject) -> str:
    hid = row.get("id")
    title = str(row.get("title") or hid or "item")
    return f"{hid}: {title}" if isinstance(hid, str) and hid != title else title


def snapshot_lists(root: Path, division_name: str) -> tuple[list[str], list[str]]:
    """Return ``(open_brief_titles, pending_handoff_titles)`` for Startup Snapshot."""
    loaded = divisions.load_divisions()
    allowed = _allowed_set(division_name, loaded)
    brief_rows = [
        r
        for r, state in classified_rows(root, briefs.work_evidence(root))
        if state == "open" and (allowed is None or r.get("division") in allowed)
    ]
    ho_rows = [
        r
        for r, _ in handoff_rows(root)
        if (allowed is None or row_division(r, loaded) in allowed)
        and (not r.get("after_handoff") or r.get("delivered") is not None)
    ]
    brief_titles = [str(r.get("title") or r.get("id") or "item") for r in brief_rows]
    return brief_titles, [_handoff_label(r) for r in ho_rows]
