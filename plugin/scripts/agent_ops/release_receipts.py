"""Durable per-target event outbox and replay-safe fleet observations."""

from __future__ import annotations

from agent_ops.jsontypes import JsonObject
from agent_ops.release_bundle import encode
from agent_ops.release_receipt_store import Receipt as Receipt
from agent_ops.release_receipt_store import hosts as hosts
from agent_ops.release_receipt_store import profiles as profiles
from agent_ops.release_receipt_store import read as read
from agent_ops.release_receipt_store import record as record
from agent_ops.release_receipt_store import snapshot as snapshot


def _ordered(host: str, events: list[JsonObject]) -> dict[int, JsonObject] | str:
    known: dict[str, bytes] = {}
    ordered: dict[int, JsonObject] = {}
    for event in events:
        if event["host"] != host:
            continue
        key = str(event["event"])
        data = encode(event)
        if key in known:
            if known[key] != data:
                return "conflicting-event"
            continue
        seq = int(str(event["seq"]))
        if seq in ordered:
            return "conflicting-sequence"
        known[key] = data
        ordered[seq] = event
    return ordered


def _terminal(
    ordered: dict[int, JsonObject], row: JsonObject
) -> tuple[JsonObject | None, JsonObject | None] | str:
    pending: JsonObject | None = None
    terminal: JsonObject | None = None
    for seq in range(1, len(ordered) + 1):
        item = ordered.get(seq)
        if item is None:
            return "sequence-gap"
        row.update(
            last_receipt=item["event"], last_result=item["result"], step=item["step"]
        )
        if item["step"] not in ("install", "rollback") or item["result"] == "refused":
            continue
        if item["result"] == "pending" and pending is None:
            pending = item
        elif _matches_pending(pending, item):
            terminal = item
            pending = None
        else:
            return "invalid-transition"
    return pending, terminal


def _matches_pending(pending: JsonObject | None, item: JsonObject) -> bool:
    return (
        pending is not None
        and item["result"]
        in (
            "verified",
            "rolled-back",
            "broken",
        )
        and all(
            pending.get(key) == item.get(key)
            for key in ("attempt", "commit", "digest", "step", "approval", "recovery")
        )
    )


def _probe_verdict(
    row: JsonObject,
    terminal: JsonObject | None,
    expected: str,
    probe: JsonObject | None,
    now: float,
) -> None:
    if probe is None:
        row["verdict"] = "unreachable"
    elif probe.get("absent") is True:
        row["verdict"] = "missing"
    elif terminal and terminal["result"] == "verified" and expected:
        _set_live_verdict(row, terminal, expected, probe, now)


# A probe is stamped by the host's clock, which may run a little ahead.
_CLOCK_SKEW = 30


def _set_live_verdict(
    row: JsonObject,
    terminal: JsonObject,
    expected: str,
    probe: JsonObject,
    now: float,
) -> None:
    age = now - float(str(probe["timestamp"]))
    row.update(live_commit=probe.get("commit"), live_digest=probe.get("digest"))
    if not (
        -_CLOCK_SKEW <= age <= 900
        and terminal["seq"] == probe.get("sequence")
        and terminal["attempt"] == probe.get("marker")
    ):
        return
    matched = terminal["commit"] == expected and all(
        terminal.get(key) and terminal[key] == probe.get(key)
        for key in (
            "commit",
            "digest",
            "activation",
            "resolution",
            "contract",
            "live_receipt",
            "candidate_receipt",
        )
    )
    row.update(verdict="current" if matched else "drifted", eligible=bool(matched))


def reconcile(
    host: str,
    events: list[JsonObject],
    expected: str,
    probe: JsonObject | None,
    now: float,
) -> JsonObject:
    row = JsonObject(
        host=host,
        profile=profiles()[host],
        expected=expected,
        verdict="unknown",
        eligible=False,
    )
    ordered = _ordered(host, events)
    if isinstance(ordered, str):
        row["reason"] = ordered
        return row
    outcome = _terminal(ordered, row)
    if isinstance(outcome, str):
        row["reason"] = outcome
        return row
    pending, terminal = outcome
    if pending:
        row["verdict"] = "pending"
    elif terminal and terminal["result"] == "broken":
        row["verdict"] = "broken"
    else:
        _probe_verdict(row, terminal, expected, probe, now)
    return row
