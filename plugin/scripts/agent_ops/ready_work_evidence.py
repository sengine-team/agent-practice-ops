"""Read decision and hold evidence for an exact ready-work snapshot."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING

from agent_ops import briefs, merge_holds
from agent_ops.brief_store import division_file
from agent_ops.jsontypes import loads_object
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


def _replaced(brief: briefs.Brief, item: str, newest: dict[str, float]) -> bool:
    return brief.is_ready_work and brief.created < newest.get(item, brief.created)


def _archived_briefs(division: str, root: Path) -> list[briefs.Brief] | None:
    """The division's archived briefs, or None unless every record can be read."""
    name = f"{division_file(division, root).stem}.jsonl"
    try:
        text = (root / "archive" / "briefs" / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError):
        return None
    found: list[briefs.Brief] = []
    for line in filter(str.strip, text.split("\n")):
        raw = loads_object(line)
        brief = None if raw is None else briefs.brief_from_json(raw)
        if brief is None:
            return None
        found.append(brief)
    return found


def _replacements(
    division: str, root: Path, lines: list[tuple[briefs.Brief, list[str]]]
) -> tuple[dict[str, float], bool]:
    """Newest receipt per item, and whether the archive could confirm it.

    Archived receipts only replace older lines. They never defer anything.
    """
    newest = _newest_receipts(lines)
    if not any(
        b.resolved is None and b.is_ready_work and not _replaced(b, f[3], newest)
        for b, f in lines
    ):
        return newest, True
    archived = _archived_briefs(division, root)
    if archived is None:
        return newest, False
    own = [b for b in archived if b.division == division]
    for item, created in _newest_receipts(_decisions(own)).items():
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
class _Tally:
    """What the defer lines of one division add up to."""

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

    def add(
        self,
        brief: briefs.Brief,
        fields: list[str],
        evidence: ReadySources,
        confirmed: bool,
        moment: float,
    ) -> None:
        item = fields[3]
        kind, src, ts = _classify_deferral(brief, fields, evidence)
        if not confirmed and brief.is_ready_work and kind != "retry":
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
        elif fields[1] in evidence.active:
            reason, ref = fields[1:3]
            vanished = all(
                (
                    reason in ("capacity", "worker"),
                    ref not in evidence.retired.get(reason, {}),
                )
            )
            stamp = max(ts, moment) if vanished else ts
            self.ended[brief.id].append((item, stamp, False))


def deferrals(division: str, root: Path, *, moment: float = 0.0) -> Deferrals:
    """A decision may defer only named items while the cited record stays open."""
    rows = briefs.list_briefs(division, state_dir=root, include_resolved=True)
    records = [b for b in rows if b.division == division]
    lines = _decisions(records)
    reasons = {f[1] for b, f in lines if b.resolved is None}
    evidence = _sources(records, reasons, root, division)
    kinds = ("handoff ", "blocker ", "brief ", "plan ", "garden fixes for ")
    lines = [(b, f) for b, f in lines if f[3].startswith(kinds)]
    newest, confirmed = _replacements(division, root, lines)
    tally = _Tally()
    for brief, fields in lines:
        item = fields[3]
        if not _replaced(brief, item, newest):
            tally.add(brief, fields, evidence, confirmed, moment)
        elif brief.resolved is None:
            tally.ended[brief.id].append((item, newest[item], True))
    retry, resolved = tally.retry, tally.resolved
    _retire_dispositions(records, tally.ended, root, moment, (retry, resolved))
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
