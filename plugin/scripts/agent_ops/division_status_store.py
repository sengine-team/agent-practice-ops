"""Brief, handoff, and garden-file collectors for division status and snapshots."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


def _store_rows(root: Path, dirname: str, legacy_file: str) -> list[JsonObject]:
    rows: list[JsonObject] = []
    folder = root / dirname
    if folder.is_dir():
        for path in sorted(folder.glob("*.json")):
            rows.extend(divisions.read_json_list(path))
    legacy = root / legacy_file
    if legacy.is_file():
        rows.extend(divisions.read_json_list(legacy))
    return rows


def _is_open_brief(row: JsonObject) -> bool:
    return (
        row.get("resolved") is None
        if "resolved" in row
        else str(row.get("status") or "") != "resolved"
    )


def _is_pending_handoff(row: JsonObject) -> bool:
    return (
        row.get("done") is None
        if "done" in row
        else str(row.get("status") or "") in {"pending", "queued", "delivered"}
    )


def collect_briefs(root: Path) -> dict[str, list[str]]:
    """Collect open briefs grouped by division."""
    by_div: dict[str, list[str]] = {}
    for row in _store_rows(root, "briefs", "briefs.json"):
        div = str(row.get("division") or "")
        if _is_open_brief(row) and div:
            sev = str(row.get("severity") or "decision")
            title = str(row.get("title") or row.get("id") or "brief")
            by_div.setdefault(div, []).append(f"[{sev}] {title}")
    return by_div


def collect_handoffs(root: Path) -> dict[str, list[str]]:
    """Collect pending handoffs grouped by division."""
    by_div: dict[str, list[str]] = {}
    for row in _store_rows(root, "handoffs", "handoffs.json"):
        div = str(row.get("division") or "")
        if _is_pending_handoff(row) and div:
            hid = str(row.get("id") or "")
            state = "delivered" if row.get("delivered") is not None else "queued"
            title = str(row.get("title") or hid or "handoff")
            by_div.setdefault(div, []).append(f"{hid} [{state}] {title}")
    return by_div


def _allowed_set(division_name: str) -> set[str] | None:
    if not division_name:
        return None
    loaded = divisions.load_divisions()
    if division_name in loaded:
        return set(divisions_match.descendant_names(division_name, loaded))
    return {division_name}


def _handoff_label(row: JsonObject) -> str:
    hid = row.get("id")
    title = str(row.get("title") or hid or "item")
    return f"{hid}: {title}" if isinstance(hid, str) and hid != title else title


def snapshot_lists(root: Path, division_name: str) -> tuple[list[str], list[str]]:
    """Return ``(open_brief_titles, pending_handoff_titles)`` for Startup Snapshot."""
    allowed = _allowed_set(division_name)
    brief_rows = [
        r
        for r in _store_rows(root, "briefs", "briefs.json")
        if _is_open_brief(r) and (allowed is None or r.get("division") in allowed)
    ]
    ho_rows = [
        r
        for r in _store_rows(root, "handoffs", "handoffs.json")
        if _is_pending_handoff(r) and (allowed is None or r.get("division") in allowed)
    ]
    brief_titles = [str(r.get("title") or r.get("id") or "item") for r in brief_rows]
    return brief_titles, [_handoff_label(r) for r in ho_rows]
