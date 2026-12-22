"""Rehearse the fleet before changing a host. Stop at the first failed host."""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import release_bundle as bundle
from agent_ops import release_lifecycle as lifecycle
from agent_ops import release_receipts as receipts
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

from agent_ops.release_prepare import PendingActivation as _PendingActivation
from agent_ops.release_prepare import prepare as _prepare
from agent_ops.release_prepare import request as request


def _activate(
    state: Path,
    host: str,
    scope: JsonObject,
    approval: str,
) -> _PendingActivation:
    step = str(scope["operation"])
    attempt = uuid.uuid4().hex
    details = JsonObject(scope, approval=approval)
    pending = receipts.record(
        state, receipts.Receipt(host, step, "pending", attempt), details
    )
    reply = request(
        host,
        JsonObject(
            details,
            action=step,
            host=host,
            attempt=attempt,
            sequence=int(str(pending["seq"])) + 1,
        ),
    )
    outcome = reply.get("result")
    if outcome not in ("verified", "rolled-back", "broken"):
        raise ValueError("uncertain deployment, keep pending for investigation")
    if outcome == "verified":
        if (
            not all(
                reply.get(key) for key in ("activation", "resolution", "live_receipt")
            )
            or any(
                reply.get(key) != details[key]
                for key in ("candidate_receipt", "contract", "approval")
            )
            or reply.get("sequence") != int(str(pending["seq"])) + 1
        ):
            raise ValueError("incomplete verification, keep pending")
        for key in ("activation", "resolution", "live_receipt"):
            details[key] = reply[key]
    if outcome == "rolled-back" and reply.get("restored") is not True:
        outcome = "broken"
    if outcome != "verified":
        _ = receipts.record(
            state, receipts.Receipt(host, step, str(outcome), attempt), details
        )
        raise ValueError(f"{host} deployment {outcome}")
    return _PendingActivation(state, host, scope, step, attempt, details)


def _approval_is_valid(approval: str) -> bool:
    return bool(
        re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", approval)
        and approval not in (".", "..", "fixture-only")
    )


def _order_is_valid(step: str, names: tuple[str, ...]) -> bool:
    return (
        step in ("install", "rollback")
        and (step != "install" or names == tuple(receipts.profiles()))
        and (step != "rollback" or len(names) == 1)
    )


def _interrupted(state: Path) -> str | None:
    for host in receipts.profiles():
        row = receipts.reconcile(host, receipts.snapshot(state), "", None, time.time())
        if row.get("reason") or row.get("verdict") in ("pending", "broken"):
            return host
    return None


def _existing_scope(
    proposal: Path, artifact: Path, plans: list[str], step: str, names: tuple[str, ...]
) -> JsonObject | None:
    if not proposal.exists():
        return None
    saved, manifest = loads_object(proposal.read_text()), bundle.read_manifest(artifact)
    expected = JsonObject(
        commit=manifest["commit"],
        digest=bundle.digest(artifact.read_bytes()),
        candidate_receipt=bundle.digest(bundle.encode(manifest)),
        operation=step,
        targets=list(names),
        delivers=plans,
        transport="live",
    )
    if not saved or any(saved.get(key) != value for key, value in expected.items()):
        raise ValueError("release proposal changed, use a new approval reference")
    return saved


def _authorize_targets(
    names: tuple[str, ...], scope: JsonObject, approval: str
) -> None:
    for host in names:
        check = JsonObject(
            scope,
            action="authorize",
            host=host,
            attempt=uuid.uuid4().hex,
            approval=approval,
        )
        decision = request(host, check)
        lifecycle.require_authority(scope, decision, time.time())
        if decision.get("owner_record") != approval:
            raise ValueError("approval identity mismatch")


@dataclass(frozen=True)
class Request:
    artifact: Path
    plans: list[str]
    names: tuple[str, ...]
    step: str
    approval: str


def rollout(
    state: Path,
    request_data: Request,
    verify: Callable[[str, str], bool],
) -> None:
    """An approval reference is looked up by every target; it grants nothing by itself."""
    artifact, plans, names = (
        request_data.artifact,
        request_data.plans,
        request_data.names,
    )
    step, approval = request_data.step, request_data.approval
    if not _approval_is_valid(approval):
        raise ValueError("invalid release approval reference")
    if not _order_is_valid(step, names):
        raise ValueError("invalid release order")
    if host := _interrupted(state):
        raise ValueError(f"resolve interrupted release on {host} first")
    directory = state / "proposals"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    proposal = directory / f"{approval}.json"
    scope = _existing_scope(proposal, artifact, plans, step, names)
    if scope is None:
        scope = _prepare(state, artifact, plans, step, names)
        bundle.persist(proposal, bundle.encode(scope))
    _authorize_targets(names, scope, approval)
    for host in names:
        _activate(state, host, scope, approval).finish(verify)
