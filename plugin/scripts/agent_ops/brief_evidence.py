"""Brief evidence."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.brief_records import (
    WorkEvidence,
    brief_from_json,
    protected_ids,
)
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.brief_records import Brief


from agent_ops.brief_store import briefs_dir, division_file
from agent_ops.divisions import file_lock


def pending_handoff(row: JsonObject) -> bool:
    legacy = row.get("status") in ("pending", "queued", "delivered")
    return row.get("done", None if legacy else False) is None


def is_handoff_mirror(row: JsonObject) -> bool:
    target = row.get("merged_into")
    return row.get("inbox") is True or (
        isinstance(target, str) and bool(target.strip())
    )


def canonical_handoffs(rows: list[JsonObject]) -> list[JsonObject]:
    """Keep unidentified legacy records distinct and count each queue ID once."""
    queue: list[JsonObject] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if is_handoff_mirror(row):
            continue
        hid = row.get("id")
        if isinstance(hid, str) and hid:
            key = (str(row.get("division") or ""), hid)
            if key in seen:
                continue
            seen.add(key)
        queue.append(row)
    return queue


def work_evidence(state_dir: Path | None = None) -> WorkEvidence:
    """Read each auxiliary ledger once, without changing live or archived records."""
    root = briefs_dir(state_dir).parent
    incomplete: list[str] = []

    def rows(path: Path, identity: str = "id") -> list[JsonObject]:
        try:
            data: object = json.loads(
                path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
            )
        except FileNotFoundError:
            return []
        except (ValueError, OSError):
            data = None
        if not is_list(data):
            incomplete.append(path.name)
            return []
        records = [
            r
            for r in data
            if isinstance(r, JsonObject)
            and isinstance(key := r.get(identity), str)
            and key.strip()
        ]
        if len(records) != len(data):
            incomplete.append(path.name)
        return records

    protected = protected_ids(
        rows(root / "decisions.json"), rows(root / "merge-holds.json", "key")
    )
    pending = {
        (div, hid)
        for path in (root / "handoffs").glob("*.json")
        for r in rows(path)
        if pending_handoff(r)
        and not is_handoff_mirror(r)
        and isinstance(div := r.get("division"), str)
        and path == root / "handoffs" / f"{div}.json"
        and isinstance(hid := r.get("id"), str)
        and hid
    }
    return WorkEvidence(protected, frozenset(pending), tuple(incomplete))


def archived_briefs(division: str, state_dir: Path) -> list[Brief] | None:
    """The division's archived briefs, or None unless every record can be read.

    The read takes the archive's lock, so it never sees half of an append. Lock
    order is ledger, then archive: take no other lock while holding this one.
    """
    name = f"{division_file(division, state_dir).stem}.jsonl"
    path = briefs_dir(state_dir).parent / "archive" / "briefs" / name
    try:
        if not path.exists():
            return []
        with file_lock(path):
            text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError):
        return None
    found: list[Brief] = []
    for line in filter(str.strip, text.split("\n")):
        raw = loads_object(line)
        brief = None if raw is None else brief_from_json(raw)
        if brief is None:
            return None
        found.append(brief)
    return found


def unreadable_archives(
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
        and archived_briefs(path.stem, state_dir) is None
    ]


def retire_ready_work(existing: list[Brief], created: Brief) -> list[Brief]:
    """Resolve older open ready-work receipts that ``created`` supersedes.

    A keyed receipt yields only to the same key. A keyless one yields to any newer.
    """
    if not created.is_ready_work:
        return existing
    return [
        replace(b, resolved=created.created, merged_into=created.id)
        if b.resolved is None
        and b.division == created.division
        and b.is_ready_work
        and b.created <= created.created
        and b.ready_work_key in (None, created.ready_work_key)
        else b
        for b in existing
    ]
