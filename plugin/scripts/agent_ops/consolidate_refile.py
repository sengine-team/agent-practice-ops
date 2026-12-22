"""Filing-time dedupe: update the open record a refile would duplicate."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from agent_ops.consolidate_keys import BriefFields, brief_key, handoff_key
from agent_ops.handoff_records import decode_handoff, priority_rank

if TYPE_CHECKING:
    from agent_ops.handoff_records import Handoff
    from agent_ops.jsontypes import JsonObject


def _update_line(moment: float, text: str) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(moment))
    return f"\n\nUpdate {stamp}: {text}"


def _entries(entries: tuple[str, ...], body: str) -> tuple[str, ...]:
    """Each filed text, read from the stored list and never parsed from ``body``."""
    return entries or (body,)


class OpenBrief(BriefFields, Protocol):
    """The brief fields a refile compares, beyond those a key reads."""

    @property
    def run_id(self) -> str: ...
    @property
    def resolved(self) -> float | None: ...
    @property
    def created(self) -> float: ...
    @property
    def entries(self) -> tuple[str, ...]: ...


def refiled_summary(
    existing: OpenBrief, created: OpenBrief
) -> tuple[str, tuple[str, ...]] | None:
    """Return ``existing``'s summary and entries with ``created`` folded in.

    ``None`` means no match. The entries hold the original summary first, so
    the key and replay checks never parse update text back out of the summary.

    Only ``info`` briefs merge; decisions and blockers are never merged.
    A match is open and shares the run, severity and a non-``None`` cause key.
    It gains a dated update line unless the exact summary is already an entry.
    """
    entries = _entries(existing.entries, existing.summary)
    if (
        created.severity != "info"
        or (key := brief_key(created)) is None
        or existing.resolved is not None
        or (existing.run_id, existing.severity) != (created.run_id, created.severity)
        or brief_key(existing, summary=entries[0]) != key
    ):
        return None
    if created.summary in entries:
        return existing.summary, entries
    return (
        existing.summary + _update_line(created.created, created.summary),
        (*entries, created.summary),
    )


def refile_handoff(rows: list[JsonObject], created: Handoff) -> Handoff | None:
    """Return the open match for ``created``, updating its row in place.

    A delivered match is reused only when the refile adds nothing, because an
    appended update would never reach its desk; new text then files anew.
    """
    if created.standing or (key := handoff_key(created)) is None:
        return None
    for row in rows:
        item = decode_handoff(row)
        if item is None:
            continue
        entries = _entries(item.entries, item.message)
        if (
            item.done is not None
            or item.runs
            or item.standing
            or item.inbox != created.inbox
            or handoff_key(replace(item, message=entries[0])) != key
        ):
            continue
        if created.message in entries:
            return item
        if item.delivered is not None:
            return None
        updated = replace(
            item,
            message=item.message + _update_line(created.created, created.message),
            entries=(*entries, created.message),
            priority=min((item.priority, created.priority), key=priority_rank),
        )
        row.update(updated.to_dict())
        return updated
    return None
