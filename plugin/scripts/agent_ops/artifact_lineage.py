"""Evaluate evidence and read selected verdicts from immutable scratch snapshots."""

from __future__ import annotations

import re
from collections import Counter
from functools import cache
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from operator import itemgetter
from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable


class Key(NamedTuple):
    run_id: str
    unit_id: str
    artifact_name: str


class Ref(NamedTuple):
    key: Key
    attempt_id: str


class Unit(NamedTuple):
    key: Key
    slots: tuple[tuple[str, Key], ...]


class Declaration(NamedTuple):
    run_id: str
    units: tuple[Unit, ...]


class Input(NamedTuple):
    slot: str
    ref: Ref
    digest: str


class Receipt(NamedTuple):
    ref: Ref
    digest: str
    inputs: tuple[Input, ...] | None


class Snapshot(NamedTuple):
    declaration: Declaration | None
    receipts: tuple[Receipt, ...] = ()
    payloads: tuple[tuple[Ref, bytes], ...] = ()
    selections: tuple[tuple[Key, Ref], ...] = ()


type Status = Literal["fresh", "stale", "unknown"]
type Reason = Literal["producer_stale", "producer_unknown", "digest_changed"]


class BlockedSlot(NamedTuple):
    slot: str
    producer: Key
    reason: Reason


class Output(NamedTuple):
    key: Key
    status: Status
    ref: Ref | None = None
    digest: str | None = None
    blocked: tuple[BlockedSlot, ...] = ()


class Report(NamedTuple):
    scope: Literal["evaluated", "out_of_scope", "invalid_snapshot"]
    outputs: tuple[Output, ...] = ()


def _identifier(value: str) -> bool:
    return re.fullmatch(r"[\x00-\x7f]{1,64}", value) is not None


def _within_limits(snapshot: Snapshot, declaration: Declaration) -> bool:
    if max(len(declaration.units), len(snapshot.selections)) > 8:
        return False
    if max(len(snapshot.receipts), len(snapshot.payloads)) > 32:
        return False
    widths = [len(unit.slots) for unit in declaration.units]
    slots_fit = sum(widths) <= 24, max(widths, default=0) <= 4
    receipts_fit = all(len(row.inputs or ()) <= 4 for row in snapshot.receipts)
    bytes_fit = all(len(payload) <= 65536 for _, payload in snapshot.payloads)
    return all((*slots_fit, receipts_fit, bytes_fit))


def _graph(declaration: Declaration) -> dict[Key, dict[str, Key]] | None:
    graph = {unit.key: dict(unit.slots) for unit in declaration.units}
    unit_ids = {unit.key.unit_id for unit in declaration.units}
    names = [declaration.run_id]
    run_ids = {declaration.run_id}
    producers: set[Key] = set()
    duplicate_slots = False
    for key, slots in declaration.units:
        run_ids.add(key.run_id)
        names.extend((key.unit_id, key.artifact_name, *graph[key]))
        producers.update(graph[key].values())
        duplicate_slots |= len(slots) != len(graph[key])
    keys_fit = len(unit_ids) == len(declaration.units), len(run_ids) == 1
    slots_fit = not duplicate_slots, producers <= graph.keys()
    if all((*keys_fit, *slots_fit, all(map(_identifier, names)))):
        return graph
    return None


def _unique[K, V](rows: tuple[tuple[K, V], ...]) -> dict[K, V]:
    counts = Counter(map(itemgetter(0), rows))
    return {key: value for key, value in rows if counts[key] == 1}


def _compare(recorded: Input, producer: Output) -> Reason | None:
    reasons: dict[Status, Reason | None] = {
        "unknown": "producer_unknown",
        "stale": "producer_stale",
        "fresh": "digest_changed" if recorded.digest != producer.digest else None,
    }
    return reasons[producer.status]


def _output(
    ref: Ref, digest: str, inputs: tuple[Input, ...], outputs: dict[Key, Output]
) -> Output:
    blocked = tuple(
        BlockedSlot(item.slot, item.ref.key, reason)
        for item in sorted(inputs)
        if (reason := _compare(item, outputs[item.ref.key])) is not None
    )
    reasons = {slot.reason for slot in blocked}
    status: Status = "unknown" if blocked else "fresh"
    if reasons - {"producer_unknown"}:
        status = "stale"
    return Output(ref.key, status, ref, digest, blocked)


def _lineage_check(
    snapshot: Snapshot, graph: dict[Key, dict[str, Key]]
) -> Callable[[Ref], tuple[str, tuple[Input, ...]] | None]:
    receipts = _unique(tuple((row.ref, row) for row in snapshot.receipts))
    payloads = _unique(snapshot.payloads)

    @cache
    def checked(ref: Ref) -> tuple[str, tuple[Input, ...]] | None:
        row = receipts.get(ref)
        payload = payloads.get(ref)
        if row is None or row.inputs is None or payload is None:
            return None
        # Equality with hexdigest also rejects malformed digest strings.
        digest_ok = sha256(payload).hexdigest() == row.digest
        declared = Counter(graph[ref.key].items())
        slots = Counter((item.slot, item.ref.key) for item in row.inputs)
        if not all((_identifier(ref.attempt_id), digest_ok, slots == declared)):
            return None
        for item in row.inputs:
            upstream = checked(item.ref)
            if upstream is None or upstream[0] != item.digest:
                return None
        return row.digest, row.inputs

    return checked


def evaluate(snapshot: Snapshot) -> Report:
    """Evaluate selected outputs from producers to consumers."""
    declaration = snapshot.declaration
    if declaration is None:
        return Report("out_of_scope")
    graph = _graph(declaration) if _within_limits(snapshot, declaration) else None
    if graph is None:
        return Report("invalid_snapshot")
    dependencies = {key: slots.values() for key, slots in graph.items()}
    try:
        order = tuple(TopologicalSorter(dependencies).static_order())
    except CycleError:
        return Report("invalid_snapshot")
    checked = _lineage_check(snapshot, graph)
    selections = {
        key: ref for key, ref in _unique(snapshot.selections).items() if key == ref.key
    }
    outputs: dict[Key, Output] = {}
    for key in order:
        outputs[key] = Output(key, "unknown")
        ref = selections.get(key)
        if ref and (valid := checked(ref)):
            outputs[key] = _output(ref, *valid, outputs)
    return Report("evaluated", tuple(sorted(outputs.values())))


def read_verdict(snapshot: Snapshot, requested: Ref) -> bytes | None:
    """Return verified bytes only for the exact selected fresh receipt."""
    fresh = {out.ref for out in evaluate(snapshot).outputs if out.status == "fresh"}
    return dict(snapshot.payloads).get(requested) if requested in fresh else None
