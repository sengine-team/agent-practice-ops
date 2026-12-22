"""Store per-host rollout evidence with its handoff under the queue lock."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_ops.handoff_records import Handoff

from agent_ops.handoff_host_receipts import RolloutError as RolloutError
from agent_ops.handoff_host_receipts import hosts as hosts
from agent_ops.handoff_host_receipts import receipt_host as _receipt_host
from agent_ops.handoff_host_receipts import require as require
from agent_ops.handoff_host_receipts import verified_receipt as _verified

STAGES = ("merged", "installed", "verified")


def _valid_parts(parts: list[str], item: Handoff) -> bool:
    return (
        len(parts) == 4
        and parts[0] in item.live_hosts
        and parts[1] in STAGES
        and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", parts[2]) is not None
    )


def _can_advance(stage: str, step: str) -> bool:
    if step == "installed":
        return bool(stage)
    return step == "verified" and stage in ("installed", "verified")


def _advance(
    item: Handoff, parts: list[str], stage: str, revision: str
) -> tuple[str, str] | None:
    host, step, rev, evidence = parts
    if step == "verified" and not _verified(item, host, rev, evidence):
        return ("installed" if stage == "verified" else stage), revision
    if step == "merged" or (rev == revision and _can_advance(stage, step)):
        return step, rev
    return None


def progress(item: Handoff, host: str) -> tuple[str, str]:
    """Replay receipts in order. A new merge or install invalidates later proofs."""
    stage, revision = "", ""
    for receipt in item.rollout:
        parts = receipt.split(maxsplit=3)
        if not _valid_parts(parts, item):
            return "", ""
        if parts[0] != host:
            continue
        advanced = _advance(item, parts, stage, revision)
        if advanced is None:
            return "", ""
        stage, revision = advanced
    return stage, revision


def record(
    item: Handoff, host: str, step: str, revision: str, evidence: str
) -> Handoff:
    if item.damaged_rollout:
        raise RolloutError("Repair damaged rollout metadata before recording evidence.")
    if item.done is not None or item.inbox:
        raise RolloutError("Use an open work handoff for a rollout.")
    host = _receipt_host(item, host)
    if (
        not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision)
        or not evidence.strip()
    ):
        raise RolloutError("Supply a full commit ID and a receipt for this stage.")
    stage, current = progress(item, host)
    if step not in STAGES or (step != "merged" and current != revision):
        raise RolloutError("Record a matching merge receipt first.")
    if step == "verified" and stage not in ("installed", "verified"):
        raise RolloutError("Record installation on this host before verification.")
    if step == "verified" and not _verified(item, host, revision, evidence):
        raise RolloutError(
            "Verification requires matching host, revision and passing checks in JSON."
        )
    receipt = f"{host} {step} {revision} {evidence.strip()}"
    if item.rollout and item.rollout[-1] == receipt:
        return item
    return replace(
        item,
        live_hosts=hosts([*item.live_hosts, host]),
        rollout=(*item.rollout, receipt),
    )


def summary(item: Handoff) -> str:
    if item.damaged_rollout:
        return "damaged rollout metadata"
    return ", ".join(
        f"{host} {progress(item, host)[0] or 'pending'}" for host in item.live_hosts
    )


def complete(item: Handoff) -> bool:
    if item.damaged_rollout:
        return False
    if (item.live_checks or item.rollout) and not item.live_hosts:
        return False
    return all(progress(item, host)[0] == "verified" for host in item.live_hosts)
