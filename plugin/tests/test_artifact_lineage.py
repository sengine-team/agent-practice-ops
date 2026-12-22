from hashlib import sha256

import pytest
from agent_ops import artifact_lineage as lineage

ROOT = lineage.Key("run", "root", "evidence")
VERDICT = lineage.Key("run", "review", "verdict")
SOURCE = lineage.Ref(ROOT, "first")
REVIEW = lineage.Ref(VERDICT, "first")
DIGEST = sha256(b"evidence").hexdigest()
VERDICT_DIGEST = sha256(b"verdict").hexdigest()
READ = lineage.Input("source", SOURCE, DIGEST)
ROOT_ROW = lineage.Receipt(SOURCE, DIGEST, ())
REVIEW_ROW = lineage.Receipt(REVIEW, VERDICT_DIGEST, (READ,))
DECLARATION = lineage.Declaration(
    "run", (lineage.Unit(ROOT, ()), lineage.Unit(VERDICT, (("source", ROOT),)))
)
CYCLE = lineage.Declaration("run", (lineage.Unit(ROOT, (("self", ROOT),)),))
SNAPSHOT = lineage.Snapshot(
    DECLARATION,
    (ROOT_ROW, REVIEW_ROW),
    ((SOURCE, b"evidence"), (REVIEW, b"verdict")),
    ((ROOT, SOURCE), (VERDICT, REVIEW)),
)


def test_snapshot_contract() -> None:
    report = lineage.evaluate(SNAPSHOT)
    assert report.outputs == (
        lineage.Output(VERDICT, "fresh", REVIEW, VERDICT_DIGEST),
        lineage.Output(ROOT, "fresh", SOURCE, DIGEST),
    )
    assert lineage.read_verdict(SNAPSHOT, REVIEW) == b"verdict"
    assert lineage.read_verdict(SNAPSHOT, REVIEW._replace(attempt_id="other")) is None

    second = SOURCE._replace(attempt_id="second")
    same_bytes = SNAPSHOT._replace(
        receipts=(*SNAPSHOT.receipts, ROOT_ROW._replace(ref=second)),
        payloads=(*SNAPSHOT.payloads, (second, b"evidence")),
        selections=((ROOT, second), (VERDICT, REVIEW)),
    )
    assert lineage.read_verdict(same_bytes, REVIEW) == b"verdict"
    changed_root = lineage.Receipt(second, sha256(b"changed").hexdigest(), ())
    changed = same_bytes._replace(
        receipts=(*SNAPSHOT.receipts, changed_root),
        payloads=(*SNAPSHOT.payloads, (second, b"changed")),
    )
    output = lineage.evaluate(changed).outputs[0]
    assert output.status == "stale"
    assert output.blocked == (lineage.BlockedSlot("source", ROOT, "digest_changed"),)
    assert lineage.read_verdict(changed, REVIEW) is None

    broken_history = same_bytes._replace(
        receipts=(ROOT_ROW._replace(inputs=None), *same_bytes.receipts[1:])
    )
    review, root = lineage.evaluate(broken_history).outputs
    assert (review.status, root.status) == ("unknown", "fresh")
    assert lineage.read_verdict(broken_history, REVIEW) is None

    unscoped = SNAPSHOT._replace(declaration=None)
    assert lineage.evaluate(unscoped) == lineage.Report("out_of_scope")
    assert lineage.read_verdict(unscoped, REVIEW) is None


@pytest.mark.parametrize(
    "snapshot",
    [
        SNAPSHOT._replace(selections=((ROOT, SOURCE),)),
        SNAPSHOT._replace(selections=(*SNAPSHOT.selections, (VERDICT, REVIEW))),
        SNAPSHOT._replace(selections=((ROOT, SOURCE), (VERDICT, SOURCE))),
        SNAPSHOT._replace(receipts=(*SNAPSHOT.receipts, REVIEW_ROW)),
        SNAPSHOT._replace(receipts=(ROOT_ROW, REVIEW_ROW._replace(digest="INVALID"))),
        SNAPSHOT._replace(
            receipts=(ROOT_ROW, REVIEW_ROW._replace(inputs=(READ, READ)))
        ),
        SNAPSHOT._replace(receipts=(ROOT_ROW, REVIEW_ROW._replace(inputs=()))),
        SNAPSHOT._replace(payloads=((SOURCE, b"evidence"), (REVIEW, b"wrong"))),
        SNAPSHOT._replace(payloads=(*SNAPSHOT.payloads, (SOURCE, b"evidence"))),
    ],
)
def test_unknown_evidence(snapshot: lineage.Snapshot) -> None:
    assert lineage.evaluate(snapshot).outputs[0].status == "unknown"
    assert lineage.read_verdict(snapshot, REVIEW) is None


@pytest.mark.parametrize(
    "snapshot",
    [
        SNAPSHOT._replace(declaration=CYCLE),
        SNAPSHOT._replace(
            declaration=DECLARATION._replace(units=DECLARATION.units * 2)
        ),
        SNAPSHOT._replace(selections=((ROOT, SOURCE),) * 9),
        SNAPSHOT._replace(receipts=(ROOT_ROW,) * 33),
        SNAPSHOT._replace(payloads=((SOURCE, b"x" * 65537),)),
    ],
)
def test_invalid_snapshot(snapshot: lineage.Snapshot) -> None:
    assert lineage.evaluate(snapshot) == lineage.Report("invalid_snapshot")
    assert lineage.read_verdict(snapshot, REVIEW) is None
