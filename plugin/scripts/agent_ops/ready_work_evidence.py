"""Read decision and hold evidence for an exact ready-work snapshot."""

from __future__ import annotations

from collections import defaultdict
from contextlib import suppress
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING

from agent_ops import briefs, merge_holds
from agent_ops.ready_work_sources import collect_sources as _sources

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class Deferrals:
    waiting: frozenset[str]
    reconsider: dict[str, float]


def _propagate(
    edges: dict[str, list[str]], waiting: set[str], dependents: set[str]
) -> None:
    # Only propagate waits from a real prerequisite or another proven hold.
    pending = (edges.keys() - dependents) | waiting
    while pending:
        for child in edges.pop(pending.pop(), ()):
            waiting.add(child)
            pending.add(child)
    # A downstream item still has to wait even if its prerequisite is cyclic.
    descendants: TopologicalSorter[str] = TopologicalSorter(edges)
    with suppress(CycleError):
        descendants.prepare()
    while descendants.is_active():
        waiting.update(leaves := descendants.get_ready())
        descendants.done(*leaves)


def _decisions(records: list[briefs.Brief]) -> list[tuple[briefs.Brief, list[str]]]:
    return [
        (b, fields)
        for b in records
        if b.severity == "decision"
        for line in b.summary.splitlines()
        if line.startswith("defer ") and len(fields := line.split(maxsplit=3)) == 4
    ]


def _classify_deferral(
    brief: briefs.Brief,
    fields: list[str],
    sources: dict[str, set[str]],
    handoffs: set[str],
) -> tuple[str, str, float]:
    """Classify one defer line as ('edge', src, created), ('wait', '', 0), or ('retry', '', ts)."""
    _, reason, ref, item = fields
    active = (
        brief.resolved is None
        and ref not in (brief.id, item.split()[-1])
        and ref in sources.get(reason, set())
    )
    if not active:
        return ("retry", "", brief.resolved or brief.created)
    if reason == "dependency" and ref in handoffs and item.startswith("handoff "):
        return ("edge", f"handoff {ref}", brief.created)
    return ("wait", "", 0.0)


def deferrals(division: str, root: Path) -> Deferrals:
    """A decision may defer only named items while the cited record stays open."""
    waiting: set[str] = set()
    edges: dict[str, list[str]] = defaultdict(list)
    starts: dict[str, float] = {}
    retry: dict[str, float] = {}
    rows = briefs.list_briefs(division, state_dir=root, include_resolved=True)
    records = [b for b in rows if b.division == division]
    lines = _decisions(records)
    reasons = {f[1] for b, f in lines if b.resolved is None}
    sources, handoffs = _sources(records, reasons, root, division)
    kinds = ("handoff ", "blocker ", "brief ", "plan ", "garden fixes for ")
    for brief, fields in lines:
        item = fields[3]
        if not item.startswith(kinds):
            continue
        kind, src, ts = _classify_deferral(brief, fields, sources, handoffs)
        if kind == "edge":
            edges[src].append(item)
            starts[item] = max(starts.get(item, 0), ts)
        elif kind == "wait":
            waiting.add(item)
        else:
            retry[item] = max(retry.get(item, 0), ts)
    _propagate(edges, waiting, set(starts))
    for item in starts.keys() - waiting:
        retry[item] = max(retry.get(item, 0), starts[item])
    for item in waiting:
        retry.pop(item, None)
    return Deferrals(frozenset(waiting), retry)


def ready_work_keys(division: str, state_dir: Path) -> set[str]:
    """Preserve explicit holds. A decision alone cannot suppress every item."""
    try:
        return {h.key for h in merge_holds.load_holds(state_dir) if h.released is None}
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return set()


def released_ready_work_keys(division: str, state_dir: Path) -> set[str]:
    """Return released ready-work hold keys for this division."""
    prefix = f"ready-work:{division}:"
    try:
        return {
            h.key
            for h in merge_holds.load_holds(state_dir)
            if h.released is not None and h.key.startswith(prefix)
        }
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return set()
