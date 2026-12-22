from __future__ import annotations

from hashlib import sha256
from typing import TYPE_CHECKING

import pytest
from agent_ops import artifact_lineage as lineage

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

A = lineage.Key("run", "evidence-a", "evidence")
B = lineage.Key("run", "evidence-b", "evidence")
LEFT = lineage.Key("run", "draft-a", "draft")
RIGHT = lineage.Key("run", "draft-b", "draft")
REVIEW = lineage.Key("run", "review", "verdict")
DECLARATION = lineage.Declaration(
    "run",
    (
        lineage.Unit(A, ()),
        lineage.Unit(B, ()),
        lineage.Unit(LEFT, (("source", A),)),
        lineage.Unit(RIGHT, (("source", B),)),
        lineage.Unit(REVIEW, (("left", LEFT), ("right", RIGHT))),
    ),
)
ACCEPTED = b"approve:draft:a|draft:b"


class Scratch:
    def __init__(self, directory: Path) -> None:
        self.directory: Path = directory
        self.snapshot: lineage.Snapshot = lineage.Snapshot(DECLARATION)

    def publish(self, snapshot: lineage.Snapshot) -> None:
        self.snapshot = snapshot

    def run(
        self, key: lineage.Key, task: Callable[[dict[str, bytes]], bytes]
    ) -> lineage.Ref:
        snapshot = self.snapshot
        slots = next(unit.slots for unit in DECLARATION.units if unit.key == key)
        outputs = {row.key: row for row in lineage.evaluate(snapshot).outputs}
        inputs: list[lineage.Input] = []
        captured: dict[str, bytes] = {}
        for slot, producer in slots:
            output = outputs[producer]
            if output.status != "fresh" or output.ref is None or output.digest is None:
                raise ValueError(f"Unusable input: {slot}")
            payload = dict(snapshot.payloads)[output.ref]
            captured[slot] = payload
            inputs.append(lineage.Input(slot, output.ref, output.digest))
        ref = lineage.Ref(key, str(len(snapshot.receipts)))
        path = self.directory / ref.attempt_id
        path.write_bytes(task(captured))
        payload = path.read_bytes()
        receipt = lineage.Receipt(ref, sha256(payload).hexdigest(), tuple(inputs))
        selections = dict(snapshot.selections)
        selections[key] = ref
        self.publish(
            lineage.Snapshot(
                DECLARATION,
                (*snapshot.receipts, receipt),
                (*snapshot.payloads, (ref, payload)),
                tuple(selections.items()),
            )
        )
        return ref

    def read(self, ref: lineage.Ref) -> bytes | None:
        return lineage.read_verdict(self.snapshot, ref) if ref.key == REVIEW else None


def draft(inputs: dict[str, bytes]) -> bytes:
    return b"draft:" + inputs["source"]


def verdict(inputs: dict[str, bytes]) -> bytes:
    return b"approve:" + inputs["left"] + b"|" + inputs["right"]


@pytest.fixture
def replay(tmp_path: Path) -> Scratch:
    scratch = Scratch(tmp_path)
    scratch.run(A, lambda _: b"a")
    scratch.run(B, lambda _: b"b")
    scratch.run(LEFT, draft)
    scratch.run(RIGHT, draft)
    scratch.run(REVIEW, verdict)
    return scratch


def output(snapshot: lineage.Snapshot, key: lineage.Key) -> lineage.Output:
    return next(row for row in lineage.evaluate(snapshot).outputs if row.key == key)


def selected(snapshot: lineage.Snapshot, key: lineage.Key = REVIEW) -> lineage.Ref:
    return dict(snapshot.selections)[key]


def assert_same_fresh(
    before: lineage.Snapshot, after: lineage.Snapshot, key: lineage.Key
) -> None:
    ref = selected(before, key)
    assert selected(after, key) == ref
    assert output(after, key) == output(before, key)
    assert output(after, key).status == "fresh"
    assert dict(after.payloads)[ref] == dict(before.payloads)[ref]


def test_fork_join_replay(replay: Scratch) -> None:
    initial = replay.snapshot
    first, _, first_left, _, review = initial.receipts
    assert replay.read(review.ref) == ACCEPTED
    assert replay.read(first_left.ref) is None
    same = replay.run(A, lambda _: b"a")
    assert selected(replay.snapshot, A) == same != first.ref
    assert all(
        row.status == "fresh" for row in lineage.evaluate(replay.snapshot).outputs
    )
    assert replay.read(review.ref) == ACCEPTED
    assert replay.snapshot.receipts[2].inputs == (
        lineage.Input("source", first.ref, first.digest),
    )

    changed = replay.run(A, lambda _: b"updated")
    left = output(replay.snapshot, LEFT)
    assert left.status == "stale"
    assert left.blocked == (lineage.BlockedSlot("source", A, "digest_changed"),)
    stale = output(replay.snapshot, REVIEW)
    assert stale.status == "stale"
    assert stale.blocked == (lineage.BlockedSlot("left", LEFT, "producer_stale"),)
    assert_same_fresh(initial, replay.snapshot, RIGHT)
    assert review.inputs is not None
    assert left.digest == review.inputs[0].digest
    assert replay.read(review.ref) is None

    new_left = replay.run(LEFT, draft)
    stale = output(replay.snapshot, REVIEW)
    assert stale.status == "stale"
    assert stale.blocked == (lineage.BlockedSlot("left", LEFT, "digest_changed"),)
    assert replay.read(review.ref) is None
    before_review = replay.snapshot
    new_review = replay.run(REVIEW, verdict)
    assert replay.read(new_review) == b"approve:draft:updated|draft:b"
    assert replay.read(review.ref) is None
    assert replay.snapshot.receipts[:5] == initial.receipts
    assert replay.snapshot.receipts[:-1] == before_review.receipts
    assert replay.snapshot.payloads[:-1] == before_review.payloads
    assert tuple(row.ref for row in replay.snapshot.receipts[5:]) == (
        same,
        changed,
        new_left,
        new_review,
    )


def test_equal_draft_recovers_original_verdict(replay: Scratch) -> None:
    review = selected(replay.snapshot)
    assert replay.read(review) == ACCEPTED
    replay.run(A, lambda _: b"updated")
    assert output(replay.snapshot, REVIEW).status == "stale"
    assert replay.read(review) is None
    replay.run(
        LEFT, lambda inputs: b"draft:a" if inputs["source"] == b"updated" else b"wrong"
    )
    assert (
        output(replay.snapshot, LEFT).status
        == output(replay.snapshot, REVIEW).status
        == "fresh"
    )
    assert replay.read(review) == ACCEPTED


def assert_left_fault(
    intact: lineage.Snapshot,
    broken: lineage.Snapshot,
    *,
    left: lineage.Status = "unknown",
) -> None:
    assert output(broken, LEFT).status == left
    if left == "fresh":
        assert_same_fresh(intact, broken, LEFT)
    assert output(broken, REVIEW).status == "unknown"
    assert lineage.read_verdict(broken, selected(intact)) is None
    assert_same_fresh(intact, broken, RIGHT)


def replace_receipt(
    snapshot: lineage.Snapshot, receipt: lineage.Receipt
) -> lineage.Snapshot:
    return snapshot._replace(
        receipts=tuple(
            receipt if row.ref == receipt.ref else row for row in snapshot.receipts
        )
    )


def test_conflicting_dangling_and_foreign_selections(replay: Scratch) -> None:
    old = selected(replay.snapshot, LEFT)
    current = replay.run(LEFT, draft)
    snapshot = replay.snapshot
    missing = current._replace(attempt_id="absent")
    foreign = current._replace(key=LEFT._replace(run_id="other"))
    others = tuple(row for row in snapshot.selections if row[0] != LEFT)
    for selections in (
        (*snapshot.selections, (LEFT, old)),
        (*others, (LEFT, missing)),
        (*others, (LEFT, foreign)),
    ):
        assert_left_fault(snapshot, snapshot._replace(selections=selections))


def test_bad_current_slot_maps(replay: Scratch) -> None:
    snapshot = replay.snapshot
    root, _, left, _, _ = snapshot.receipts
    extra = lineage.Input("extra", root.ref, root.digest)
    for row in (
        root._replace(inputs=None),
        left._replace(inputs=None),
        left._replace(inputs=(*(left.inputs or ()), extra)),
    ):
        assert_left_fault(snapshot, replace_receipt(snapshot, row))


def test_equal_draft_requires_original_receipt(replay: Scratch) -> None:
    root, _, old_left, right, review = replay.snapshot.receipts
    assert replay.read(review.ref) == ACCEPTED
    new_left = replay.run(LEFT, draft)
    snapshot = replay.snapshot
    payloads = dict(snapshot.payloads)
    assert new_left != old_left.ref
    assert payloads[new_left] == payloads[old_left.ref]
    assert review.inputs is not None
    recorded, right_read = review.inputs
    assert recorded == lineage.Input("left", old_left.ref, old_left.digest)
    assert output(snapshot, REVIEW).status == "fresh"
    assert replay.read(review.ref) == ACCEPTED

    bad_slots = (None, (), (lineage.Input("wrong", root.ref, root.digest),))
    absent = tuple(row for row in snapshot.receipts if row.ref != old_left.ref)
    ambiguous = (*snapshot.receipts, old_left)
    wrong_producer = recorded._replace(ref=right.ref, digest=right.digest)
    wrong_digest = recorded._replace(digest=sha256(b"wrong").hexdigest())
    faults = (
        *(
            replace_receipt(snapshot, old_left._replace(inputs=slots))
            for slots in bad_slots
        ),
        snapshot._replace(receipts=absent),
        snapshot._replace(receipts=ambiguous),
        *(
            replace_receipt(snapshot, review._replace(inputs=(item, right_read)))
            for item in (wrong_producer, wrong_digest)
        ),
    )
    for fault in faults:
        assert_left_fault(snapshot, fault, left="fresh")


def test_equal_root_and_draft_require_original_root(replay: Scratch) -> None:
    old_root, _, old_left, _, review = replay.snapshot.receipts
    new_root = replay.run(A, lambda _: b"a")
    new_left = replay.run(LEFT, draft)
    snapshot = replay.snapshot
    assert snapshot.receipts[-1].inputs == (
        lineage.Input("source", new_root, old_root.digest),
    )
    payloads = dict(snapshot.payloads)
    assert payloads[new_root] == payloads[old_root.ref]
    assert payloads[new_left] == payloads[old_left.ref]
    assert replay.read(review.ref) == ACCEPTED
    broken = replace_receipt(snapshot, old_root._replace(inputs=None))
    assert_same_fresh(snapshot, broken, A)
    assert_left_fault(snapshot, broken, left="fresh")


@pytest.mark.parametrize("historical", [False, True], ids=["current", "historical"])
def test_left_payload_faults(replay: Scratch, historical: bool) -> None:
    ref = selected(replay.snapshot, LEFT)
    if historical:
        replay.run(LEFT, draft)
    snapshot = replay.snapshot
    assert replay.read(selected(snapshot)) == ACCEPTED
    row = (ref, dict(snapshot.payloads)[ref])
    remaining = tuple(item for item in snapshot.payloads if item != row)
    for payloads in (
        remaining,
        (*snapshot.payloads, row),
        (*remaining, (ref, b"wrong")),
    ):
        fault = snapshot._replace(payloads=payloads)
        assert_left_fault(snapshot, fault, left="fresh" if historical else "unknown")


def test_stale_slot_wins_over_unknown(replay: Scratch) -> None:
    review = selected(replay.snapshot)
    unknown_right = lineage.BlockedSlot("right", RIGHT, "producer_unknown")
    for expected in ("unknown", "stale"):
        snapshot = replay.snapshot
        selections = tuple(row for row in snapshot.selections if row[0] != RIGHT)
        broken = snapshot._replace(selections=selections)
        blocked = (
            (unknown_right,)
            if expected == "unknown"
            else (lineage.BlockedSlot("left", LEFT, "producer_stale"), unknown_right)
        )
        verdict_output = output(broken, REVIEW)
        assert verdict_output.status == expected
        assert verdict_output.blocked == blocked
        assert lineage.read_verdict(broken, review) is None
        if expected == "unknown":
            replay.run(A, lambda _: b"updated")


def with_units(snapshot: lineage.Snapshot, *units: lineage.Unit) -> lineage.Snapshot:
    return snapshot._replace(declaration=lineage.Declaration("run", units))


def assert_invalid(snapshot: lineage.Snapshot, ref: lineage.Ref) -> None:
    assert lineage.evaluate(snapshot) == lineage.Report("invalid_snapshot")
    assert lineage.read_verdict(snapshot, ref) is None


def test_invalid_declarations(replay: Scratch) -> None:
    snapshot = replay.snapshot
    root, branch, left, right, verdict_unit = DECLARATION.units
    cycle = root._replace(slots=(("back", LEFT),))
    duplicate_unit = lineage.Unit(A._replace(artifact_name="second"), ())
    for units in (
        (cycle, branch, left, right, verdict_unit),
        (*DECLARATION.units, duplicate_unit),
        *(
            (root, branch, left._replace(slots=slots), right, verdict_unit)
            for slots in (
                left.slots * 2,
                (("source", A._replace(run_id="other")),),
                (("source", A._replace(unit_id="missing")),),
            )
        ),
    ):
        assert_invalid(with_units(snapshot, *units), selected(snapshot))


def assert_boundary(
    at_limit: lineage.Snapshot, over: lineage.Snapshot, ref: lineage.Ref
) -> None:
    assert lineage.evaluate(at_limit).scope == "evaluated"
    assert lineage.read_verdict(at_limit, ref) is not None
    assert_invalid(over, ref)


def test_graph_boundaries(replay: Scratch) -> None:
    snapshot = replay.snapshot
    review = selected(snapshot)
    extra = tuple(
        lineage.Key("run", f"extra-{index}", "evidence") for index in range(4)
    )
    units = (*DECLARATION.units, *(lineage.Unit(key, ()) for key in extra))
    assert_boundary(
        with_units(snapshot, *units[:8]), with_units(snapshot, *units), review
    )

    # Six four-slot consumers yield 24 edges. Their slots may read the same producer.
    slots = tuple((f"slot-{index}", REVIEW) for index in range(4))
    children = tuple(lineage.Unit(key, slots) for key in (LEFT, RIGHT, *extra))
    root = lineage.Unit(REVIEW, ())
    receipt = snapshot.receipts[-1]._replace(inputs=())
    evidence = snapshot._replace(receipts=(receipt,))
    dense = with_units(evidence, root, lineage.Unit(A, ()), *children)
    extra_edge = lineage.Unit(A, (("edge-25", REVIEW),))
    assert_boundary(dense, with_units(evidence, root, extra_edge, *children), review)
    too_wide = lineage.Unit(LEFT, (*slots, ("slot-4", REVIEW)))
    assert_boundary(
        with_units(evidence, root, children[0]),
        with_units(evidence, root, too_wide),
        review,
    )


def test_receipt_slot_boundary(replay: Scratch) -> None:
    snapshot = replay.snapshot
    source, *_, review = snapshot.receipts
    slots = tuple((f"slot-{i}", A) for i in range(4))
    snapshot = with_units(snapshot, lineage.Unit(A, ()), lineage.Unit(REVIEW, slots))
    inputs = tuple(lineage.Input(slot, source.ref, source.digest) for slot, _ in slots)
    at_limit = replace_receipt(snapshot, review._replace(inputs=inputs))
    extra = lineage.Input("slot-4", source.ref, source.digest)
    over = replace_receipt(snapshot, review._replace(inputs=(*inputs, extra)))
    assert_boundary(at_limit, over, review.ref)


def test_row_boundaries(replay: Scratch) -> None:
    snapshot = replay.snapshot
    review = snapshot.receipts[-1]
    refs = tuple(review.ref._replace(attempt_id=f"h{i}") for i in range(28))
    rows = (*snapshot.receipts, *(review._replace(ref=ref) for ref in refs))
    payloads = (*snapshot.payloads, *((ref, b"history") for ref in refs))
    extra = tuple(lineage.Key("run", f"extra-{i}", "evidence") for i in range(3))
    roots = tuple(lineage.Ref(key, "first") for key in extra)
    source = snapshot.receipts[0]
    full = with_units(
        snapshot, *DECLARATION.units, *(lineage.Unit(key, ()) for key in extra)
    )
    full = full._replace(
        receipts=(*full.receipts, *(source._replace(ref=ref) for ref in roots)),
        payloads=(*full.payloads, *((ref, b"a") for ref in roots)),
        selections=(*full.selections, *((ref.key, ref) for ref in roots)),
    )
    assert all(row.status == "fresh" for row in lineage.evaluate(full).outputs)
    nine = full._replace(selections=(*full.selections, full.selections[-1]))
    assert_boundary(full, nine, review.ref)
    for at_limit, over in (
        (snapshot._replace(receipts=rows[:32]), snapshot._replace(receipts=rows)),
        (
            snapshot._replace(payloads=payloads[:32]),
            snapshot._replace(payloads=payloads),
        ),
    ):
        assert_boundary(at_limit, over, review.ref)


def test_payload_byte_boundary(replay: Scratch) -> None:
    snapshot = replay.snapshot
    review = snapshot.receipts[-1]
    variants: list[lineage.Snapshot] = []
    for size in (65536, 65537):
        payload = b"x" * size
        changed = replace_receipt(
            snapshot, review._replace(digest=sha256(payload).hexdigest())
        )
        variants.append(
            changed._replace(payloads=(*changed.payloads[:-1], (review.ref, payload)))
        )
    at_limit, over = variants
    assert_boundary(at_limit, over, review.ref)
    assert lineage.read_verdict(at_limit, review.ref) == b"x" * 65536


@pytest.mark.parametrize("field", ["run", "unit", "artifact", "slot", "attempt"])
@pytest.mark.parametrize("bad", ["x" * 65, "é", ""], ids=["long", "non-ascii", "empty"])
def test_identifier_boundaries(field: str, bad: str) -> None:
    for name in ("x" * 64, bad):
        labels = {
            "run": "run",
            "unit": "review",
            "artifact": "verdict",
            "slot": "source",
            "attempt": "1",
        }
        labels[field] = name
        run, unit, artifact, slot, attempt = labels.values()
        root, key = A._replace(run_id=run), lineage.Key(run, unit, artifact)
        source, review = lineage.Ref(root, "1"), lineage.Ref(key, attempt)
        digest = sha256(b"bytes").hexdigest()
        reads = (lineage.Input(slot, source, digest),)
        declaration = lineage.Declaration(
            run, (lineage.Unit(root, ()), lineage.Unit(key, ((slot, root),)))
        )
        snapshot = lineage.Snapshot(
            declaration,
            (
                lineage.Receipt(source, digest, ()),
                lineage.Receipt(review, digest, reads),
            ),
            ((source, b"bytes"), (review, b"bytes")),
            ((root, source), (key, review)),
        )
        if name != bad:
            assert lineage.read_verdict(snapshot, review) == b"bytes"
        elif field == "attempt":
            assert lineage.evaluate(snapshot).scope == "evaluated"
            assert output(snapshot, key).status == "unknown"
            assert lineage.read_verdict(snapshot, review) is None
        else:
            assert_invalid(snapshot, review)


def test_digest_boundaries(replay: Scratch) -> None:
    snapshot = replay.snapshot
    left, _, review = snapshot.receipts[2:]
    assert replay.read(review.ref) == ACCEPTED
    assert review.inputs is not None
    recorded, right = review.inputs
    digest = left.digest
    for bad in (digest[:-1], digest + "0", digest.upper(), "g" + digest[1:]):
        assert_left_fault(
            snapshot, replace_receipt(snapshot, left._replace(digest=bad))
        )
        fault = review._replace(inputs=(recorded._replace(digest=bad), right))
        assert_left_fault(snapshot, replace_receipt(snapshot, fault), left="fresh")


def test_task_and_publication_failures(
    replay: Scratch, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = replay.snapshot
    review = selected(original)

    def fail_task(inputs: dict[str, bytes]) -> bytes:
        assert inputs == {"source": b"a"}
        raise RuntimeError("task failed")

    def fail_publication(candidate: lineage.Snapshot) -> None:
        assert replay.snapshot is original
        assert candidate.receipts[:-1] == original.receipts
        assert candidate.payloads[:-1] == original.payloads
        assert (
            selected(candidate, LEFT)
            == candidate.receipts[-1].ref
            != selected(original, LEFT)
        )
        assert lineage.read_verdict(candidate, review) == ACCEPTED
        raise OSError("publication failed")

    with pytest.raises(RuntimeError, match="task failed"):
        replay.run(LEFT, fail_task)
    assert replay.snapshot is original
    with monkeypatch.context() as patch:
        patch.setattr(replay, "publish", fail_publication)
        with pytest.raises(OSError, match="publication failed"):
            replay.run(LEFT, draft)
    assert replay.snapshot is original
    assert replay.read(review) == ACCEPTED

    root = selected(original, A)
    payloads = tuple(
        (ref, b"wrong" if ref == root else data) for ref, data in original.payloads
    )
    corrupted = replay.snapshot = original._replace(payloads=payloads)
    # Entering fail_task would raise a different exception.
    with pytest.raises(ValueError, match="Unusable input: source"):
        replay.run(LEFT, fail_task)
    assert replay.snapshot is corrupted


def test_stable_evaluation_and_verdict_bytes(replay: Scratch) -> None:
    snapshot = replay.snapshot
    review = selected(snapshot)
    input_paths = [
        replay.directory / ref.attempt_id
        for key, ref in snapshot.selections
        if key != REVIEW
    ]
    first = lineage.evaluate(snapshot), tuple(path.read_bytes() for path in input_paths)
    second = (
        lineage.evaluate(snapshot),
        tuple(path.read_bytes() for path in input_paths),
    )
    assert first == second
    assert first[1] == (b"a", b"b", b"draft:a", b"draft:b")
    assert replay.snapshot is snapshot
    replay.snapshot = snapshot._replace(
        payloads=(*snapshot.payloads[:-1], (review, b"swapped"))
    )
    assert replay.read(review) is None
