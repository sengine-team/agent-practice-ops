"""Handoff host receipts."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.handoff_records import Handoff


class RolloutError(ValueError):
    """The requested transition lacks current rollout evidence."""


def hosts(names: list[str]) -> tuple[str, ...]:
    if any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name) for name in names):
        raise RolloutError("Specify each live host by name.")
    return tuple(dict.fromkeys(names))


def receipt_host(item: Handoff, host: str) -> str:
    """Validate one host before it becomes durable rollout evidence."""
    checked = hosts([host])
    if item.live_hosts and host not in item.live_hosts:
        raise RolloutError("Host is not required by this rollout.")
    return checked[0]


def require(item: Handoff, names: list[str], checks: list[str]) -> Handoff:
    """Add targets without removing existing requirements or rewriting history."""
    if item.damaged_rollout:
        raise RolloutError(
            "Repair damaged rollout metadata before adding requirements."
        )
    if item.done is not None or item.inbox or not names or not checks:
        raise RolloutError("Specify hosts and checks for an open work handoff.")
    return replace(
        item,
        live_hosts=hosts([*item.live_hosts, *names]),
        live_checks=hosts([*item.live_checks, *checks]),
    )


def verified_receipt(item: Handoff, host: str, revision: str, evidence: str) -> bool:
    proof = loads_object(evidence)
    if not proof or proof.get("host") != host or proof.get("revision") != revision:
        return False
    checks = proof.get("checks")
    return (
        isinstance(checks, JsonObject)
        and bool(checks)
        and all(checks)
        and all(value is True for value in checks.values())
        and all(name in checks for name in item.live_checks)
    )
