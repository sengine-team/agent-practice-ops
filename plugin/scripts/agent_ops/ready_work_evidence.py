"""Read decision and hold evidence for an exact ready-work snapshot."""

from __future__ import annotations

from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING

from agent_ops import briefs, merge_holds, ready_work_receipts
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


def deferrals(division: str, root: Path, *, moment: float = 0.0) -> Deferrals:
    """A decision may defer only named items while the cited record stays open."""
    rows = briefs.list_briefs(division, state_dir=root, include_resolved=True)
    records = [b for b in rows if b.division == division]
    lines = ready_work_receipts.decisions(records)
    reasons = {f[1] for b, f in lines if b.resolved is None}
    evidence = _sources(records, reasons, root, division)
    kinds = ("handoff ", "blocker ", "brief ", "plan ", "garden fixes for ")
    lines = [(b, f) for b, f in lines if f[3].startswith(kinds)]
    newest, readable = ready_work_receipts.replacements(division, root, lines)
    tally = ready_work_receipts.Tally(evidence, moment)
    for brief, fields in lines:
        item = fields[3]
        if not ready_work_receipts.replaced(brief, item, newest):
            tally.add(brief, fields)
        elif brief.resolved is None:
            tally.ended[brief.id].append((item, newest[item], True))
    retry, resolved = tally.retry, tally.resolved
    # An unreadable archive leaves every ready-work receipt open.
    closable = records if readable else [b for b in records if not b.is_ready_work]
    _retire_dispositions(closable, tally.ended, root, moment, (retry, resolved))
    cyclic = _propagate(tally.edges, tally.waiting, tally.dependents)
    for item in tally.waiting:
        retry.pop(item, None)
        resolved.pop(item, None)
    return Deferrals(frozenset(tally.waiting), retry, cyclic, resolved)


def _retire_dispositions(
    records: list[briefs.Brief],
    ended: dict[str, list[tuple[str, float, bool]]],
    root: Path,
    moment: float,
    epochs: tuple[dict[str, float], dict[str, float]],
) -> None:
    if moment <= 0:
        return
    retry, resolved = epochs
    # A standalone disposition can close once every line is a finished deferral.
    for brief in records:
        done = ended.get(brief.id, [])
        # The receipt's own key line is not a deferral.
        count = len(brief.summary.strip().splitlines()) - bool(brief.ready_work_key)
        if not all((done, len(done) == count)):
            continue
        stamp = max(ts for _, ts, _ in done)
        if briefs.resolve_brief(brief.id, now=stamp, state_dir=root):
            for item, ts, replaced in done:
                if not replaced:
                    retry[item] = max(retry.get(item, 0), ts)
                    resolved[item] = max(resolved.get(item, 0), stamp)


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
