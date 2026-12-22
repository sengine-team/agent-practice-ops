"""Queue Sprawl debt as one handoff per rule and division, one line per repository."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.garden_sprawl_records import (
    Group,
    Records,
    merged,
    priority_of,
    read_records,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_sprawl import RefactorHandoff

_RULES = ("accepted-debt", "cap-pressure", "redesign-due")


def _claim(
    debt: RefactorHandoff, history: Sequence[Records], division: str
) -> str | None:
    """Return the old path-key ID to fold in, ``""`` for none, ``None`` to skip.

    A repository already listed under a rule has moved. Otherwise its old
    record keeps it: a finished one stays silent, and one with a linked run is
    left to that run.
    """
    repo = str(debt.checkout)
    if any(repo in r.stored or repo in r.finished for r in history):
        return ""
    old = handoffs.find_receipt(division, debt.dedup_key)
    if old is None:
        return ""
    return None if old.done is not None or old.runs else old.id


def _file(group: Group, ident: str, lines: dict[str, str], now: float) -> str:
    body = [lines[repo] for repo in sorted(lines)]
    priority = priority_of(body)
    title = f"[{priority} priority] Refactor Sprawl debt: {group.rule}"
    message = "\n".join(
        [
            *body,
            "Verify that the debt still applies, then plan and execute an "
            "authorized bounded refactor.",
        ]
    )
    item = handoffs.HandoffInput(
        group.division, f"{title} in {group.division}", message, priority=priority
    )
    return handoffs.add_handoff(item, now=now, receipt=ident).title


def _division(
    division: str, debts: Sequence[RefactorHandoff], now: float, preview: bool
) -> list[str]:
    history = {rule: read_records(Group(division, rule)) for rule in _RULES}
    moving = [
        (debt, old)
        for debt in debts
        if (old := _claim(debt, tuple(history.values()), division)) is not None
    ]
    out: list[str] = []
    for rule, records in history.items():
        lines = merged(records, rule, moving)
        if not any(
            found.rule == rule and str(debt.checkout) in lines
            for debt, _ in moving
            for found in debt.rules
        ):
            continue
        title = (
            f"{rule} (preview)"
            if preview
            else _file(Group(division, rule), records.ident, lines, now)
        )
        state = "intake candidate" if preview else "intake"
        out.append(f"Sprawl {state} for {division}: {title} ({records.ident})")
    if not preview:
        for _, old in moving:
            if old:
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
