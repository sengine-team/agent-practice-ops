from __future__ import annotations

import ast
import json
import threading
from pathlib import Path

import pytest
from agent_ops import inbox_delivery as ledger
from agent_ops.inbox_delivery import OPEN_STATES, STATES, SchemaError, TransitionError

QUEUE = "agent:ovr-sys"
NOW = 1_000.0


ORIGIN = ledger.Origin("practice:ovr", "wake_agent:handoff-deliver", "r-1")


@pytest.fixture(autouse=True)
def _handoffs_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "_handoff_exists", lambda _: True)


def _queue(tmp_path: Path, message_id: str, *, now: float = NOW) -> ledger.Delivery:
    return ledger.record_queued(QUEUE, message_id, ORIGIN, now=now, state_dir=tmp_path)


def test_ledger_sits_beside_the_inbox(tmp_path: Path) -> None:
    assert ledger.ledger_file(QUEUE, tmp_path) == (
        tmp_path / "handoffs" / "inbox" / "agent:ovr-sys.delivery.json"
    )


def test_file_is_schema_v1_with_caller_provenance(tmp_path: Path) -> None:
    ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    _queue(tmp_path, "h-1")
    raw = json.loads(ledger.ledger_file(QUEUE, tmp_path).read_text())
    assert raw["schema_version"] == 1
    assert raw["queue"] == QUEUE
    record = raw["messages"]["h-1"]
    assert record["sender"] == "practice:ovr"
    assert record["provenance"] == "wake_agent:handoff-deliver"
    assert record["session"] == {"host": "claude", "session_id": "s1", "generation": 1}
    assert record["state"] == "queued"
    assert raw["sessions"]["s1"] == {
        "host": "claude",
        "generation": 1,
        "enrolled": False,
        "lease": "",
    }


@pytest.mark.parametrize("old", STATES)
@pytest.mark.parametrize("new", STATES)
def test_transition_table(old: ledger.State, new: ledger.State) -> None:
    expected = {
        ("queued", "offered"),
        ("offered", "accepted"),
        ("offered", "unknown"),
        ("accepted", "unknown"),
        ("unknown", "offered"),
        ("failed", "acknowledged"),
    } | {(s, t) for s in OPEN_STATES for t in ("acknowledged", "failed")}
    assert ledger.allowed(old, new) is ((old, new) in expected)


def test_full_lifecycle_and_refusals(tmp_path: Path) -> None:
    ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    _queue(tmp_path, "h-1")
    with pytest.raises(TransitionError):
        ledger.accept(QUEUE, "h-1", now=NOW, state_dir=tmp_path)
    offered = ledger.offer(QUEUE, "s1", now=NOW + 1, state_dir=tmp_path)
    assert offered is not None
    assert offered.state == "offered"
    assert offered.lease_until == NOW + 1 + ledger.LEASE_SECONDS
    assert (
        ledger.accept(QUEUE, "h-1", now=NOW + 2, state_dir=tmp_path).state == "accepted"
    )
    done = ledger.acknowledge(QUEUE, "h-1", now=NOW + 3, state_dir=tmp_path)
    assert done.state == "acknowledged"
    assert done.lease_until is None
    assert ledger.load(QUEUE, tmp_path).sessions["s1"].lease == ""
    with pytest.raises(TransitionError):
        ledger.fail(QUEUE, "h-1", "late", now=NOW + 4, state_dir=tmp_path)
    with pytest.raises(TransitionError):
        ledger.acknowledge(QUEUE, "h-1", now=NOW + 4, state_dir=tmp_path)


def test_unknown_message_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ledger.LedgerError):
        ledger.acknowledge(QUEUE, "h-missing", now=NOW, state_dir=tmp_path)


def test_missing_handoff_records_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ledger, "_handoff_exists", lambda _: False)
    item = _queue(tmp_path, "h-x")
    assert (item.state, item.detail) == ("failed", ledger.MISSING_RECORD)


def test_repeat_queue_keeps_first_record(tmp_path: Path) -> None:
    first = _queue(tmp_path, "h-1")
    again = _queue(tmp_path, "h-1", now=NOW + 50)
    assert again == first


def test_unbound_queue_shows_queued_message(tmp_path: Path) -> None:
    item = _queue(tmp_path, "h-1")
    assert item.session is None
    assert ledger.load(QUEUE, tmp_path).messages["h-1"].state == "queued"


def test_one_lease_per_session(tmp_path: Path) -> None:
    ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    _queue(tmp_path, "h-1")
    _queue(tmp_path, "h-2", now=NOW + 1)
    first = ledger.offer(QUEUE, "s1", now=NOW + 2, state_dir=tmp_path)
    assert first is not None
    assert first.id == "h-1"
    assert ledger.offer(QUEUE, "s1", now=NOW + 3, state_dir=tmp_path) is None


def test_one_lease_under_concurrent_writers(tmp_path: Path) -> None:
    ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    for index in range(4):
        _queue(tmp_path, f"h-{index}", now=NOW + index)
    barrier = threading.Barrier(8)
    taken: list[str] = []

    def race() -> None:
        barrier.wait()
        got = ledger.offer(QUEUE, "s1", now=NOW + 10, state_dir=tmp_path)
        if got is not None:
            taken.append(got.id)

    threads = [threading.Thread(target=race) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert taken == ["h-0"]
    state = ledger.load(QUEUE, tmp_path)
    assert [m.id for m in state.messages.values() if m.state == "offered"] == ["h-0"]
    assert state.sessions["s1"].lease == "h-0"


def test_lease_expiry_retries_same_id(tmp_path: Path) -> None:
    ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    _queue(tmp_path, "h-1")
    first = ledger.offer(
        QUEUE, "s1", now=NOW, lease=ledger.Lease(seconds=10), state_dir=tmp_path
    )
    assert first is not None
    lapsed = ledger.expire(QUEUE, now=NOW + 10, state_dir=tmp_path)
    assert [(m.id, m.state) for m in lapsed] == [("h-1", "unknown")]
    assert ledger.load(QUEUE, tmp_path).sessions["s1"].lease == ""
    retry = ledger.offer(QUEUE, "s1", now=NOW + 11, state_dir=tmp_path)
    assert retry is not None
    assert (retry.id, retry.state, retry.attempts) == ("h-1", "offered", 2)
    assert list(ledger.load(QUEUE, tmp_path).messages) == ["h-1"]


def test_retry_budget_spent_fails(tmp_path: Path) -> None:
    ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    _queue(tmp_path, "h-1")
    clock = NOW
    for _ in range(ledger.MAX_ATTEMPTS):
        assert ledger.offer(
            QUEUE, "s1", now=clock, lease=ledger.Lease(seconds=1), state_dir=tmp_path
        )
        clock += 2
    assert (
        ledger.offer(
            QUEUE, "s1", now=clock, lease=ledger.Lease(seconds=1), state_dir=tmp_path
        )
        is None
    )
    item = ledger.load(QUEUE, tmp_path).messages["h-1"]
    assert (item.state, item.detail) == ("failed", ledger.RETRY_BUDGET_SPENT)


def test_generation_mismatch_fails_and_stays_visible(tmp_path: Path) -> None:
    old = ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    _queue(tmp_path, "h-1")
    new = ledger.bind_session(QUEUE, "claude", "s2", state_dir=tmp_path)
    assert (old.generation, new.generation) == (1, 2)
    assert ledger.offer(QUEUE, "s2", now=NOW + 1, state_dir=tmp_path) is None
    item = ledger.load(QUEUE, tmp_path).messages["h-1"]
    assert (item.state, item.detail) == ("failed", ledger.GENERATION_MISMATCH)


def test_rebind_keeps_generation(tmp_path: Path) -> None:
    first = ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    again = ledger.bind_session(
        QUEUE, "claude", "s1", enrolled=True, state_dir=tmp_path
    )
    assert again == first
    assert ledger.enrolled(QUEUE, tmp_path)


def test_enrollment_off_by_default(tmp_path: Path) -> None:
    ledger.bind_session(QUEUE, "claude", "s1", state_dir=tmp_path)
    assert not ledger.enrolled(QUEUE, tmp_path)


@pytest.mark.parametrize("body", ['{"schema_version": 2}', "[]", "not json", "{}"])
def test_unknown_schema_refuses_write(tmp_path: Path, body: str) -> None:
    path = ledger.ledger_file(QUEUE, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(body)
    with pytest.raises(SchemaError):
        _queue(tmp_path, "h-1")
    assert path.read_text() == body


def test_malformed_record_refuses_write(tmp_path: Path) -> None:
    path = ledger.ledger_file(QUEUE, tmp_path)
    path.parent.mkdir(parents=True)
    body = json.dumps({"schema_version": 1, "messages": {"h-1": {"state": "lost"}}})
    path.write_text(body)
    with pytest.raises(SchemaError):
        ledger.expire(QUEUE, now=NOW, state_dir=tmp_path)
    assert path.read_text() == body


FORBIDDEN = ("message_pointer", "message_composer", "message_shell", "herdr")


@pytest.mark.parametrize("name", ["inbox_delivery.py", "inbox_delivery_records.py"])
def test_no_pointer_composer_or_herdr_imports(name: str) -> None:
    source = Path(ledger.__file__).with_name(name).read_text()
    imported: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
            imported += [alias.name for alias in node.names]
    hits = [m for m in imported if any(word in m for word in FORBIDDEN)]
    assert hits == []
