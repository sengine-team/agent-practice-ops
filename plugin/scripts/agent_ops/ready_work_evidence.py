"""Read decision and hold evidence for an exact ready-work snapshot."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING

from agent_ops import briefs, merge_holds
from agent_ops.ready_work_sources import ReadySources
from agent_ops.ready_work_sources import collect_sources as _sources

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class Deferrals:
    waiting: frozenset[str]
    reconsider: dict[str, float]
    cyclic: frozenset[str] = frozenset()
    resolved: dict[str, float] = field(default_factory=dict[str, float])


def _peel_cycle(edges: dict[str, list[str]], waiting: set[str]) -> frozenset[str]:
    remaining = {src: set(children) for src, children in edges.items()}
    while True:
        sources = set(remaining)
        next_remaining: dict[str, set[str]] = {}
        for src, children in remaining.items():
            waiting.update(children - sources)
            kept = children & sources
            if kept:
                next_remaining[src] = kept
        if next_remaining == remaining:
            return frozenset(remaining)
        remaining = next_remaining


def _propagate(
    edges: dict[str, list[str]], waiting: set[str], dependents: set[str]
) -> frozenset[str]:
    # Only propagate waits from a real prerequisite or another proven hold.
    pending = (edges.keys() - dependents) | waiting
    while pending:
        for child in edges.pop(pending.pop(), ()):
            waiting.add(child)
            pending.add(child)
    # A downstream item still has to wait even if its prerequisite is cyclic.
    descendants: TopologicalSorter[str] = TopologicalSorter(edges)
    try:
        descendants.prepare()
    except CycleError:
        return _peel_cycle(edges, waiting)
    while descendants.is_active():
        waiting.update(leaves := descendants.get_ready())
        descendants.done(*leaves)
    return frozenset()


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
    evidence: ReadySources,
    moment: float,
) -> tuple[str, str, float]:
    """Classify one defer line as ('edge', src, created), ('wait', '', 0), or ('retry', '', ts)."""
    _, reason, ref, item = fields
    self_ref = ref in (brief.id, item.split()[-1])
    if brief.resolved is not None:
        return ("retry", "", brief.resolved)
    if self_ref or ref not in evidence.active.get(reason, set()):
        retired_ts = 0.0 if self_ref else evidence.retired.get(reason, {}).get(ref, 0.0)
        vanished = (
            not self_ref and retired_ts <= 0.0 and reason in ("capacity", "worker")
        )
        return ("retry", "", max(brief.created, moment if vanished else retired_ts))
    if (
        reason == "dependency"
        and ref in evidence.handoffs
        and item.startswith("handoff ")
    ):
        return ("edge", f"handoff {ref}", brief.created)
    return ("wait", "", 0.0)


def deferrals(division: str, root: Path, *, moment: float = 0.0) -> Deferrals:
    """A decision may defer only named items while the cited record stays open."""
    waiting: set[str] = set()
    edges: dict[str, list[str]] = defaultdict(list)
    starts: dict[str, float] = {}
    retry: dict[str, float] = {}
    resolved: dict[str, float] = {}
    rows = briefs.list_briefs(division, state_dir=root, include_resolved=True)
    records = [b for b in rows if b.division == division]
    lines = _decisions(records)
    reasons = {f[1] for b, f in lines if b.resolved is None}
    evidence = _sources(records, reasons, root, division)
    kinds = ("handoff ", "blocker ", "brief ", "plan ", "garden fixes for ")
    for brief, fields in lines:
        item = fields[3]
        if not item.startswith(kinds):
            continue
        kind, src, ts = _classify_deferral(brief, fields, evidence, moment)
        if kind == "edge":
            edges[src].append(item)
            starts[item] = max(starts.get(item, 0), ts)
        elif kind == "wait":
            waiting.add(item)
        else:
            retry[item] = max(retry.get(item, 0), ts)
            if brief.resolved is not None:
                resolved[item] = max(resolved.get(item, 0), brief.resolved)
    cyclic = _propagate(edges, waiting, set(starts))
    for item in starts.keys() - waiting:
        retry[item] = max(retry.get(item, 0), starts[item])
    for item in waiting:
        retry.pop(item, None)
        resolved.pop(item, None)
    return Deferrals(frozenset(waiting), retry, cyclic, resolved)


def ready_work_keys(division: str, state_dir: Path) -> set[str]:
    """Preserve explicit holds. A decision alone cannot suppress every item."""
    try:
        return {h.key for h in merge_holds.load_holds(state_dir) if h.released is None}
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return set()


def released_ready_work_keys(division: str, state_dir: Path) -> dict[str, float]:
    """Return released ready-work hold keys mapped to their latest release timestamp."""
    prefix = f"ready-work:{division}:"
    released: dict[str, float] = {}
    try:
        for h in merge_holds.load_holds(state_dir):
            if h.released is not None and h.key.startswith(prefix):
                released[h.key] = max(released.get(h.key, 0.0), h.released)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return {}
    return released
