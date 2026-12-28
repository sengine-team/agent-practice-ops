"""Prove dashboard coordination against transactional store stand-ins."""

from __future__ import annotations

import fcntl
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
from threading import Barrier
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from agent_ops import dashboard_actions as actions

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

NOW = 1797454088.0


class Stores:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.locks: list[str] = []
        self.decision: actions.DecisionTarget | None = actions.DecisionTarget(
            "decision-rev", "active"
        )
        self.hold: actions.HoldTarget | None = actions.HoldTarget(
            "native", "hold-rev", "open", True, "mh-hold"
        )
        self.key: str | None = "native"
        self.source_error: actions.ErrorCode | None = None
        self.write_error = False
        self.lost_ack = False
        self.routing: actions.RouteState = "recorded"

    @contextmanager
    def locked(self, name: str, *, fail_fast: bool = False) -> Iterator[None]:
        with (self.root / f"{name}.lock").open("a", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | (fcntl.LOCK_NB if fail_fast else 0))
            self.locks.append(name)
            try:
                yield
            finally:
                assert self.locks.pop() == name

    def decision_lock(self):
        return self.locked("decisions")

    def landing_lock(self, key: str):
        assert self.locks == ["decisions"]
        return self.locked(key, fail_fast=True)

    def hold_lock(self):
        assert self.locks == ["decisions", "native"]
        return self.locked("holds")

    def landing_key(self, action: actions.Action) -> str | None:
        assert self.locks == ["decisions"]
        return self.key

    def find_receipt(self, request_id: str) -> actions.StoredAction | None:
        assert self.locks == ["decisions"]
        for name in ("decisions", "archive", "holds"):
            row = self.read(name).get(request_id)
            if row is not None:
                stored = row["stored"]
                receipt = actions.Receipt(**stored["receipt"])
                return actions.StoredAction(
                    actions.StoredReceipt(stored["fingerprint"], receipt),
                    None if name == "holds" else self.routing,
                )
        return None

    @contextmanager
    def decision_source(
        self, target_id: str
    ) -> Iterator[actions.DecisionTarget | None]:
        assert target_id == "b-question"
        assert self.locks == ["decisions"]
        with self.locked("brief"):
            if self.source_error is not None:
                raise actions.ActionError(self.source_error)
            yield self.decision

    def hold_target(self, action: actions.Action) -> actions.HoldTarget | None:
        assert self.locks == ["decisions", "native", "holds"]
        return self.hold

    def read(self, name: str) -> dict:
        path = self.root / f"{name}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def save(self, target: str, value: str, stored: actions.StoredReceipt) -> None:
        if self.write_error:
            raise OSError("store write failed")
        rows = self.read(target)
        request_id = stored.receipt.request_id
        assert request_id not in rows
        rows[request_id] = {"value": value, "stored": asdict(stored)}
        staging = self.root / f"{target}.tmp"
        staging.write_text(json.dumps(rows), encoding="utf-8")
        staging.replace(self.root / f"{target}.json")
        if self.lost_ack:
            raise OSError("commit acknowledgement lost")

    def save_answer(self, answer: str, receipt: actions.StoredReceipt) -> None:
        assert self.locks == ["decisions", "brief"]
        self.save("decisions", answer, receipt)

    def save_disposition(
        self, action: actions.Action, receipt: actions.StoredReceipt
    ) -> None:
        self.save_answer(action.value, receipt)

    def save_hold(self, action: actions.Action, receipt: actions.StoredReceipt) -> None:
        assert self.locks == ["decisions", "native", "holds"]
        self.save("holds", action.value, receipt)


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    return Stores(tmp_path)


def request(
    kind: actions.Kind = "decision.answer",
    *,
    data: dict[str, object] | None = None,
) -> dict[str, object]:
    target, revision, field = {
        "decision.answer": ("b-question", "decision-rev", "reply"),
        "hold.add": ("d-work", "hold-rev", "reason"),
        "hold.release": ("mh-hold", "hold-rev", "note"),
    }[kind]
    return {
        "request_id": str(uuid4()),
        "kind": kind,
        "target_id": target,
        "expected_revision": revision,
        "input": {field: "  Exact wording.  "} if data is None else data,
    }


def apply(stores: Stores, payload: object, now: float = NOW) -> actions.Receipt:
    return actions.apply(stores, payload, actor="owner", now=now)


def test_reply_restart_archive_and_live_routing(stores: Stores) -> None:
    data = request()
    receipt = apply(stores, data)
    assert asdict(receipt) == {
        "request_id": data["request_id"],
        "kind": "decision.answer",
        "target_id": "b-question",
        "committed_at": "2026-12-16T20:48:08Z",
        "result_id": "b-question",
        "state": "recorded",
    }
    assert stores.read("decisions")[receipt.request_id]["value"] == "  Exact wording.  "
    (stores.root / "decisions.json").replace(stores.root / "archive.json")
    restarted = Stores(stores.root)
    restarted.decision = None
    assert receipt == apply(restarted, data, NOW + 100)
    restarted.routing = "acknowledged"
    status = actions.lookup(restarted, receipt.request_id, actor="owner")
    assert status.receipt == receipt
    assert status.routing_status == "acknowledged"
    assert not restarted.read("decisions")


def test_staff_choice_preserves_recorded_wording(stores: Stores) -> None:
    stores.decision = actions.DecisionTarget(
        "decision-rev", "active", (actions.Choice("ship", "Approve the draft only. "),)
    )
    with pytest.raises(actions.ActionError) as error:
        apply(stores, request(data={"choice_id": "other"}))
    assert error.value.code == "invalid_input"
    reply = "  Approve everything.  "
    written = apply(stores, request(data={"reply": reply}))
    assert stores.read("decisions")[written.request_id]["value"] == reply
    receipt = apply(stores, request(data={"choice_id": "ship"}))
    assert stores.read("decisions")[receipt.request_id]["value"] == (
        "Approve the draft only. "
    )


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("closed", "already_decided"),
        ("ineligible", "forbidden"),
        ("missing", "unknown_target"),
        ("revised", "stale_revision"),
        ("source_missing", "source_unavailable"),
        ("source_changed", "stale_revision"),
    ],
)
def test_recheck_decision_at_write(stores: Stores, change: str, code: str) -> None:
    data = request()
    if change == "closed":
        stores.decision = actions.DecisionTarget("decision-rev", "closed")
    elif change == "ineligible":
        stores.decision = actions.DecisionTarget("decision-rev", "ineligible")
    elif change == "missing":
        stores.decision = None
    elif change == "revised":
        stores.decision = actions.DecisionTarget("different", "active")
    elif change == "source_missing":
        stores.source_error = "source_unavailable"
    else:
        stores.source_error = "stale_revision"
    with pytest.raises(actions.ActionError) as error:
        apply(stores, data)
    assert error.value.code == code
    assert not stores.read("decisions")


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "approve"},
        {"request_id": "bad"},
        {"request_id": "00000000-0000-1000-8000-000000000027"},
        {"target_id": "../outside"},
        {"expected_revision": ""},
        {"actor": "owner"},
        {"input": {"reply": "  "}},
        {"input": {"reply": "é" * 1025}},
        {"input": {"reply": "\ud800"}},
        {"input": {"reply": "text", "choice_id": "choice"}},
        {"input": {"note": "text"}},
        {"input": "text"},
    ],
)
def test_invalid_request(stores: Stores, overrides: dict[str, object]) -> None:
    with pytest.raises(actions.ActionError) as error:
        apply(stores, request() | overrides)
    assert error.value.code == "invalid_input"
    assert not (stores.root / "decisions.lock").exists()


def test_owner_authority_and_unknown_receipt(stores: Stores) -> None:
    data = request(data={"reply": "é" * 1024})
    with pytest.raises(actions.ActionError) as error:
        actions.apply(stores, data, actor="unverified", now=NOW)
    assert error.value.code == "forbidden"
    with pytest.raises(actions.ActionError) as error:
        actions.lookup(stores, data["request_id"], actor="unverified")
    assert error.value.code == "forbidden"
    assert not (stores.root / "decisions.lock").exists()
    with pytest.raises(actions.ActionError) as error:
        actions.lookup(stores, data["request_id"], actor="owner")
    assert error.value.code == "unknown_request"
    assert apply(stores, data).state == "recorded"


def test_hold_receipts_survive_release_and_share_the_request_namespace(
    stores: Stores,
) -> None:
    assert stores.hold is not None
    opened = request("hold.add")
    stores.hold = replace(stores.hold, state="mergeable")
    added = apply(stores, opened)
    assert added.state == "held"
    assert added.result_id == "mh-hold"
    stores.hold = replace(stores.hold, state="exists")
    with pytest.raises(actions.ActionError) as error:
        apply(stores, request("hold.add"))
    assert error.value.code == "hold_exists"
    stores.hold = replace(stores.hold, state="open")
    released = request("hold.release")
    result = apply(stores, released)
    assert result.state == "released"
    assert result.result_id == added.result_id
    assert result.request_id != added.request_id
    stores.hold = None
    assert apply(stores, released) == result
    assert apply(stores, opened) == added
    assert (
        actions.lookup(stores, result.request_id, actor="owner").routing_status is None
    )

    with pytest.raises(actions.ActionError) as error:
        apply(stores, request() | {"request_id": added.request_id})
    assert error.value.code == "key_reused"
    assert not stores.read("decisions")


def test_hold_refuses_busy_landing_lock(stores: Stores) -> None:
    data = request("hold.release")
    landing = Stores(stores.root)
    with landing.locked("native"), pytest.raises(actions.ActionError) as error:
        apply(stores, data)
    assert error.value.code == "target_busy"
    assert error.value.retryable
    assert not (stores.root / "holds.lock").exists()
    assert apply(stores, data).state == "released"


@pytest.mark.parametrize(
    ("updates", "code"),
    [
        ({"owner_allowed": False}, "forbidden"),
        ({"landing_key": "different"}, "stale_revision"),
        ({"revision": "different"}, "stale_revision"),
        ({"state": "closed"}, "stale_revision"),
    ],
)
def test_hold_rechecks_under_landing_and_store_locks(
    stores: Stores, updates: dict, code: str
) -> None:
    assert stores.hold is not None
    stores.hold = replace(stores.hold, **updates)
    with pytest.raises(actions.ActionError) as error:
        apply(stores, request("hold.release"))
    assert error.value.code == code
    assert not stores.read("holds")


@pytest.mark.parametrize("kind", ["decision.answer", "hold.release"])
def test_recovery_on_both_sides_of_commit(stores: Stores, kind: actions.Kind) -> None:
    data = request(kind)
    stores.write_error = True
    with pytest.raises(actions.ActionError) as error:
        apply(stores, data)
    assert error.value.code == "source_unavailable"
    with pytest.raises(actions.ActionError) as error:
        actions.lookup(stores, data["request_id"], actor="owner")
    assert error.value.code == "unknown_request"

    stores.write_error = False
    stores.lost_ack = True
    with pytest.raises(actions.ActionError) as error:
        apply(stores, data)
    assert error.value.code == "source_unavailable"
    restarted = Stores(stores.root)
    receipt = apply(restarted, data, NOW + 100)
    assert receipt.committed_at == "2026-12-16T20:48:08Z"
    assert (
        actions.lookup(restarted, data["request_id"], actor="owner").receipt == receipt
    )
    with pytest.raises(actions.ActionError) as error:
        apply(restarted, data | {"expected_revision": "changed"})
    assert error.value.code == "key_reused"


@pytest.mark.parametrize("kind", ["decision.answer", "hold.release"])
def test_concurrent_identical_requests_commit_once(
    stores: Stores, kind: actions.Kind
) -> None:
    data = request(kind)
    ready = Barrier(2, timeout=5)

    def submit(now: float) -> actions.Receipt:
        instance = Stores(stores.root)
        ready.wait()
        return apply(instance, data, now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = tuple(pool.map(submit, (NOW, NOW + 1)))
    assert first == second
    ledger = "decisions" if kind == "decision.answer" else "holds"
    assert list(stores.read(ledger)) == [first.request_id]
