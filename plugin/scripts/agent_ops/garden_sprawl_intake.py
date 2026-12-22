"""Queue Sprawl debt as one handoff per rule and division, one line per repository."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.garden_sprawl_records import (
    Group,
    Record,
    priority_of,
    read_records,
    refreshed,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_sprawl import RefactorHandoff

_RULES = ("accepted-debt", "cap-pressure", "redesign-due")


def _claim(debt: RefactorHandoff, listed: bool, division: str) -> str | None:
    """Return the old path-key ID to fold in, ``""`` for none, ``None`` to skip.

    An old record stays in charge of an unlisted repository when it is finished,
    linked to a run, or holds a redesign finding this scan could not re-read.
    """
    old = handoffs.find_receipt(division, debt.dedup_key)
    if old is None:
        return ""
    if old.done is not None or old.runs or not debt.redesign_known:
        return "" if listed else None
    return old.id


def _file(group: Group, ident: str, lines: dict[str, str], now: float) -> None:
    body = [lines[repo] for repo in sorted(lines)]
    priority = priority_of(body)
    closing = (
        "Verify that the debt still applies, then plan and execute an authorized "
        "bounded refactor."
        if body
        else "No repository still has this debt; close this handoff."
    )
    item = handoffs.HandoffInput(
        group.division,
        f"[{priority} priority] Refactor Sprawl debt: {group.rule} in {group.division}",
        "\n".join([*body, closing]),
        priority=priority,
    )
    _ = handoffs.add_handoff(item, now=now, receipt=ident)


def _save(
    group: Group, record: Record, lines: dict[str, str], *, writable: bool, now: float
) -> None:
    """Store ``lines``, closing an unseen record that no longer lists anything."""
    if not lines and record.item is None:
        return
    _file(group, record.ident, lines, now)
    if not lines and writable:
        _ = handoffs.mark_done(record.ident, now=now)


def _rule(
    group: Group,
    records: Sequence[Record],
    moving: Sequence[tuple[RefactorHandoff, str]],
    *,
    now: float,
    preview: bool,
) -> list[str]:
    """Bring one rule's records up to date and return their digest lines."""
    taken = frozenset(repo for record in records[:-1] for repo in record.lines)
    scanned = {str(debt.checkout) for debt, _ in moving}
    out: list[str] = []
    state = "intake candidate" if preview else "intake"
    for record in records:
        if record.item is not None and record.item.done is not None:
            continue
        writable = record is records[-1]
        lines = refreshed(record, group.rule, moving, taken if writable else None)
        if not preview:
            _save(group, record, lines, writable=writable, now=now)
        if scanned & lines.keys():
            out.append(
                f"Sprawl {state} for {group.division}: {group.rule} ({record.ident})"
            )
    return out


def _division(
    division: str, debts: Sequence[RefactorHandoff], now: float, preview: bool
) -> list[str]:
    history = {rule: read_records(Group(division, rule)) for rule in _RULES}
    listed = {repo for found in history.values() for r in found for repo in r.lines}
    moving = [
        (debt, old)
        for debt in debts
        if (old := _claim(debt, str(debt.checkout) in listed, division)) is not None
    ]
    out: list[str] = []
    for rule, records in history.items():
        out += _rule(Group(division, rule), records, moving, now=now, preview=preview)
    if not preview:
        for debt, old in moving:
            if old and debt.rules:
                _ = handoffs.mark_done(old, now=now)
    return out


def queue(
    debts: Sequence[tuple[str, RefactorHandoff]], *, now: float, preview: bool
) -> list[tuple[str, str]]:
    """Queue each division's debt and return ``(division, digest line)`` pairs.

    Repositories outside ``debts`` keep their stored lines, so a scoped scan
    never drops another repository.
    """
    out: list[tuple[str, str]] = []
    for division in sorted({owner for owner, _ in debts}):
        mine = [debt for owner, debt in debts if owner == division]
        try:
            found = _division(division, mine, now, preview)
        except (OSError, ValueError) as exc:
            found = [f"Sprawl intake for {division} could not queue ({exc})"]
        out.extend((division, f"{division}: {line}") for line in found)
    return out
