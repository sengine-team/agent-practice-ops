"""Hold live deployment until trusted host operations and evidence are supplied."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject
from agent_ops.release_bundle import digest, encode
from agent_ops.release_receipts import Receipt, profiles, record

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from pathlib import Path


def consent_key(scope: JsonObject) -> str:
    for key in (
        "commit",
        "digest",
        "delivers",
        "contract",
        "candidate_receipt",
        "rehearsals",
        "recovery",
        "inventory",
        "installer",
    ):
        if not scope.get(key):
            raise ValueError(f"missing approval evidence {key}")
    return digest(encode([tuple(profiles()), scope]))


def require_authority(scope: JsonObject, decision: JsonObject, now: float) -> None:
    if (
        decision.get("approved") != consent_key(scope)
        or decision.get("holds_cleared") is not True
        or not decision.get("owner_record")
    ):
        raise ValueError("owner authorization or hold clearance missing")
    rehearsals = scope["rehearsals"]
    inventory = scope["inventory"]
    if not isinstance(rehearsals, JsonObject) or not isinstance(inventory, JsonObject):
        raise ValueError("incomplete inventory")
    for host, profile in profiles().items():
        r = rehearsals.get(host)
        if not isinstance(r, JsonObject) or not _passed(r, now, host, profile):
            raise ValueError(f"invalid rehearsal for {host}")
        if (
            not inventory.get(host)
            or r.get("before") != inventory[host]
            or any(
                r.get(k) != scope[k]
                for k in (
                    "commit",
                    "digest",
                    "contract",
                    "installer",
                    "candidate_receipt",
                )
            )
        ):
            raise ValueError(f"invalid rehearsal for {host}")


@dataclass(frozen=True)
class Operations:
    lock: AbstractContextManager[object]
    authority: Callable[[], JsonObject]
    snapshot: Callable[[], str]
    activate: Callable[[], None]
    verify: Callable[[], JsonObject]
    restore: Callable[[], None]


def transaction(
    state: Path,
    host: str,
    step: str,
    scope: JsonObject,
    ops: Operations,
) -> str:
    """The target lock encloses consent, pending receipt, mutation and recovery."""
    if step not in ("install", "rollback") or host not in profiles():
        raise ValueError("invalid deployment")
    with ops.lock:
        decision = ops.authority()
        require_authority(scope, decision, time.time())
        inventory = scope["inventory"]
        before = ops.snapshot()
        if not isinstance(inventory, JsonObject) or inventory[host] != before:
            raise ValueError("changed pre-state")
        attempt = uuid.uuid4().hex
        details = JsonObject(scope)
        details.update(before=before, approval=decision["owner_record"])
        _ = record(state, Receipt(host, step, "pending", attempt), details)
        try:
            ops.activate()
            result = ops.verify()
            if any(
                result.get(k) != scope[k]
                for k in ("commit", "digest", "contract", "candidate_receipt")
            ) or not all(
                result.get(k) for k in ("activation", "resolution", "live_receipt")
            ):
                raise ValueError("live contract mismatch")
            details.update(
                activation=result["activation"],
                resolution=result["resolution"],
                live_receipt=result["live_receipt"],
            )
            outcome = "verified"
        except Exception as exc:
            import logging

            diagnostic = RuntimeError(type(exc).__name__).with_traceback(
                exc.__traceback__
            )
            logging.getLogger(__name__).debug(
                "Deployment interrupted", exc_info=diagnostic
            )
            details["failure"] = str(exc)
            outcome = "broken"
            try:
                ops.restore()
                if ops.snapshot() == before:
                    outcome = "rolled-back"
            except Exception as recovery:
                import logging

                diagnostic = RuntimeError(type(recovery).__name__).with_traceback(
                    recovery.__traceback__
                )
                logging.getLogger(__name__).debug(
                    "Recovery interrupted", exc_info=diagnostic
                )
                details["recovery_failure"] = str(recovery)
        _ = record(state, Receipt(host, step, outcome, attempt), details)
        return outcome


def _passed(row: JsonObject, now: float, host: str, profile: str) -> bool:
    return (
        0 <= now - float(str(row["timestamp"])) < 86400
        and bool(row.get("event"))
        and (row.get("profile"), row.get("host"), row.get("result"))
        == (profile, host, "pass")
    )
