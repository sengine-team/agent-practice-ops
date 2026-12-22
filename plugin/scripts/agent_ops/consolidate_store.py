"""Apply consolidation groups under the active queue locks."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops import consolidate, divisions_io
from agent_ops.consolidate_queues import locked, protection_locks, read_queue
from agent_ops.consolidate_receipts import Change, append, ledger_path, phases, receipts
from agent_ops.handoff_records import normalize_priority, priority_rank
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _changes(
    group: consolidate.Group,
    entries: dict[str, list[tuple[Path, int, JsonObject]]],
    now: float,
) -> list[Change]:
    changes: list[Change] = []
    for ident in (*group.copies, group.survivor):
        matches = entries.get(ident, [])
        if len(matches) != 1:
            raise consolidate.StateError(f"Expected one active record for {ident}")
        path, index, before = matches[0]
        changes.append(Change(path, index, before, JsonObject(before)))
    *copies, survivor = changes
    brief = survivor.path.parent.name == "briefs"
    body_field, closed_field = ("summary", "resolved") if brief else ("message", "done")
    body = str(survivor.before[body_field])
    if group.key.rule == "class-finding":
        revisions = sorted(
            {
                rev
                for change in changes
                for rev in re.findall(
                    r"\b[0-9a-fA-F]{7,64}\b",
                    str(change.before[body_field])
                    .partition(" | commits ")[2]
                    .partition(";")[0],
                )
            }
        )
        if revisions:
            body += "\n\nCommits: " + ", ".join(revisions)
    merged = [
        f"- {c.before['id']} · {c.before['title']} · {c.before['created']}"
        for c in copies
    ]
    survivor.after[body_field] = "\n".join(
        (body, "", f"## Merged items ({len(copies)})", *merged)
    )
    if not brief:
        priority = min(
            (normalize_priority(c.before.get("priority")) for c in changes),
            key=priority_rank,
        )
        if priority != normalize_priority(survivor.before.get("priority")):
            survivor.after["priority"] = priority
    for copy in copies:
        copy.after.update({closed_field: now, "merged_into": group.survivor})
    return changes


def apply(
    state: Path, division: str, decode: consolidate.BriefDecoder, now: float
) -> list[str]:
    ledger = ledger_path(state)
    ids: list[str] = []
    with (
        divisions_io.file_lock(ledger),
        protection_locks(state),
        locked(state) as paths,
    ):
        status = phases(receipts(state))
        _require_idle(status)
        groups = consolidate.plan(
            state, decode, now=now, allowed=frozenset((division,))
        )
        rows = {path: read_queue(path) for path in paths}
        entries = _index(rows)
        planned = [(group, _changes(group, entries, now)) for group in groups]
        for group, changes in planned:
            ident = divisions_io.make_id("c", now)
            while ident in status:
                ident = divisions_io.make_id("c", now)
            _apply_group(
                ledger,
                changes,
                rows,
                state=state,
                metadata={
                    "id": ident,
                    "time": now,
                    "division": division,
                    "rule": group.key.rule,
                    "key": group.key.digest,
                    "survivor": group.survivor,
                    "merged": group.copies,
                },
            )
            status[ident] = "applied"
            ids.append(ident)
    return ids


def _require_idle(status: dict[str, str]) -> None:
    for ident, phase in status.items():
        if phase in ("apply", "undo"):
            raise consolidate.StateError(
                f"Interrupted consolidation {ident}; run undo first"
            )


def _index(
    rows: dict[Path, list[JsonObject]],
) -> dict[str, list[tuple[Path, int, JsonObject]]]:
    entries: dict[str, list[tuple[Path, int, JsonObject]]] = {}
    for path, records in rows.items():
        for index, record in enumerate(records):
            if isinstance(ident := record.get("id"), str):
                entries.setdefault(ident, []).append((path, index, record))
    return entries


def _apply_group(
    ledger: Path,
    changes: Sequence[Change],
    rows: dict[Path, list[JsonObject]],
    *,
    state: Path,
    metadata: dict[str, object],
) -> None:
    append(
        ledger,
        action="apply",
        changes=[
            {
                "path": str(c.path.relative_to(state)),
                "index": c.index,
                "before": c.before,
                "after": c.after,
            }
            for c in changes
        ],
        **metadata,
    )
    for change in changes:
        rows[change.path][change.index] = change.after
    for path in dict.fromkeys(change.path for change in changes):
        divisions_io.write_json_list(path, rows[path])
    append(ledger, id=metadata["id"], action="applied", time=metadata["time"])
