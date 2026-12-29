"""Defer lines of ready-work receipts: which still count, and what they add up to."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import briefs

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.ready_work_sources import ReadySources


def decisions(records: list[briefs.Brief]) -> list[tuple[briefs.Brief, list[str]]]:
    return [
        (b, fields)
        for b in records
        if b.severity == "decision"
        for line in b.summary.splitlines()
        if all((line.startswith("defer "), len(fields := line.split(maxsplit=3)) == 4))
    ]


def _newest_receipts(lines: list[tuple[briefs.Brief, list[str]]]) -> dict[str, float]:
    """When the newest ready-work receipt naming each item was filed."""
    newest: dict[str, float] = {}
    for brief, fields in lines:
        if brief.is_ready_work:
            item = fields[3]
            newest[item] = max(newest.get(item, brief.created), brief.created)
    return newest


def replaced(brief: briefs.Brief, item: str, newest: dict[str, float]) -> bool:
    return brief.is_ready_work and brief.created < newest.get(item, brief.created)


def replacements(
    division: str, root: Path, lines: list[tuple[briefs.Brief, list[str]]]
) -> tuple[dict[str, float], bool]:
    """Newest receipt per item, and whether the archive could confirm it.

    Archived receipts only replace older lines. They never defer anything.
    """
    newest = _newest_receipts(lines)
    if not any(
        b.resolved is None and b.is_ready_work and not replaced(b, f[3], newest)
        for b, f in lines
    ):
        return newest, True
    archived = briefs.archived_briefs(division, root)
    if archived is None:
        return newest, False
    own = [b for b in archived if b.division == division]
    for item, created in _newest_receipts(decisions(own)).items():
        newest[item] = max(newest.get(item, created), created)
    return newest, True


def _classify_deferral(
    brief: briefs.Brief,
    fields: list[str],
    evidence: ReadySources,
) -> tuple[str, str, float]:
    """Classify one defer line as ('edge', src, created), ('wait', '', 0), or ('retry', '', ts)."""
    _, reason, ref, item = fields
    self_ref = ref in (brief.id, item.split()[-1])
    if brief.resolved is not None:
        return ("retry", "", brief.resolved)
    if any((self_ref, ref not in evidence.active.get(reason, set()))):
        retired_ts = 0.0 if self_ref else evidence.retired.get(reason, {}).get(ref, 0.0)
        return ("retry", "", max(brief.created, retired_ts))
    if all(
        (reason == "dependency", ref in evidence.handoffs, item.startswith("handoff "))
    ):
        return ("edge", f"handoff {ref}", brief.created)
    return ("wait", "", 0.0)


@dataclass
class Tally:
    """What the defer lines of one division add up to."""

    evidence: ReadySources
    confirmed: bool
    moment: float
    waiting: set[str] = field(default_factory=set[str])
    edges: dict[str, list[str]] = field(
        default_factory=lambda: defaultdict[str, list[str]](list)
    )
    dependents: set[str] = field(default_factory=set[str])
    retry: dict[str, float] = field(default_factory=dict[str, float])
    resolved: dict[str, float] = field(default_factory=dict[str, float])
    ended: dict[str, list[tuple[str, float, bool]]] = field(
        default_factory=lambda: defaultdict[str, list[tuple[str, float, bool]]](list)
    )

    def retry_at(self, item: str, ts: float) -> None:
        self.retry[item] = max(self.retry.get(item, 0), ts)

    def add(self, brief: briefs.Brief, fields: list[str]) -> None:
        item = fields[3]
        kind, src, ts = _classify_deferral(brief, fields, self.evidence)
        if not self.confirmed and brief.is_ready_work and kind != "retry":
            # Like other unreadable evidence, it neither holds work nor closes.
            self.retry_at(item, brief.created)
            return
        if kind == "wait":
            self.waiting.add(item)
            return
        self.retry_at(item, ts)
        if kind == "edge":
            self.edges[src].append(item)
            self.dependents.add(item)
        elif brief.resolved is not None:
            self.resolved[item] = max(self.resolved.get(item, 0), brief.resolved)
        elif fields[1] in self.evidence.active:
            reason, ref = fields[1:3]
            vanished = all(
                (
                    reason in ("capacity", "worker"),
                    ref not in self.evidence.retired.get(reason, {}),
                )
            )
            stamp = max(ts, self.moment) if vanished else ts
            self.ended[brief.id].append((item, stamp, False))
