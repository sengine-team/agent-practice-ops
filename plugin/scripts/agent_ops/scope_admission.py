"""Scope admission."""

from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    claims,
    decision_records,
    divisions,
    divisions_match,
    handoff_identity,
    runs,
    units,
)
from agent_ops.jsontypes import JsonObject
from agent_ops.unit_scope import (
    ADMISSION,
    REQUIRED,
    digest,
    encode,
    record,
    require,
    safe_bytes,
)

if TYPE_CHECKING:
    import argparse


OPS = "agent-practice"


def save(path: Path, data: bytes) -> None:
    _ = safe_bytes(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        os.fchmod(stream.fileno(), runs.FILE_MODE)
        _ = stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        _ = temp.replace(path)
        fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


def _verify(role: str, actor: str, revision: str, key: str) -> JsonObject:
    exact = f"unit-scope {role} {revision}"
    if role == "ops":
        found = [
            r
            for r in decision_records.list_decisions()
            if r.get("id") == key and r.get("division") == actor and r.get("cleared")
        ]
        stamp = found[0].get("approval") if len(found) == 1 else None
        require(
            isinstance(stamp, JsonObject)
            and stamp.get("class") == "dependency-or-check-change"
            and stamp.get("tier") == "lead"
            and stamp.get("by") == actor
            and stamp.get("evidence") == exact
            and stamp.get("evidence_source") == "internal",
            "missing Ops approval",
        )
    else:
        brief = briefs.find_info_brief(key, actor)
        require(
            brief and brief.summary == exact and not brief.merged_into,
            "review does not name the exact revision",
        )
    return JsonObject(actor=actor, revision=revision, evidence=key)


def _actors(repo: Path, stage: str) -> dict[str, str]:
    owner = divisions_match.resolve_division(repo, divisions.load_divisions())
    actors = {"ops": OPS, "staff": divisions.OVERSEE_DIVISION, "owner": owner.name}
    require(
        not owner.standalone
        and len(set(actors.values())) == 3
        and divisions.require_orchestrator(os.environ) is None
        and handoff_identity.is_live_leader(actors.get(stage, OPS)),
        "managed leader required",
    )
    return actors


def _check_replacement(
    prior: JsonObject | None,
    marker: JsonObject | None,
    wanted: JsonObject,
    payload: JsonObject,
    current: str,
) -> None:
    reason = "existing admission requires explicit replacement"
    require(marker in (None, wanted), reason)
    if prior is None:
        require(payload["replaces"] is None, reason)
        return
    require(marker == wanted and prior.get("state") == "ready", reason)
    require(
        prior.get("observed") == current
        and payload["replaces"]
        and payload["replaces"] == prior.get("transaction"),
        reason,
    )


def _matching_reviews(
    admission: JsonObject, payload: JsonObject, revision: str, expected: bytes
) -> JsonObject:
    if (
        admission.get("review") != payload
        or admission.get("revision") != revision
        or admission.get("expected") != digest(expected)
        or not isinstance(reviews := admission.get("reviews"), JsonObject)
    ):
        raise claims.FileScopeError("missing or stale admission")
    return reviews


def _verify_reviews(actors: dict[str, str], reviews: JsonObject, revision: str) -> None:
    for role, actor in actors.items():
        proof = reviews.get(role)
        require(
            isinstance(proof, JsonObject)
            and proof == _verify(role, actor, revision, str(proof.get("evidence"))),
            "stale review",
        )


def transition(
    root: Path,
    payload: JsonObject,
    approval: units.Approval,
    args: argparse.Namespace,
    repo: Path,
) -> JsonObject:
    revision = digest(encode(payload))
    stage = str(args.stage)
    run = str(args.run)
    if stage == "preview":
        return JsonObject(review=payload, revision=revision)
    require(args.expected == revision, "review changed")
    actors = _actors(repo, stage)
    target = root / claims.UNIT_FILE_SCOPE
    data = safe_bytes(target)
    current = digest(data) if data is not None else "absent"
    path = root / ADMISSION
    admission = record(path)
    marker = record(root / REQUIRED)
    wanted = JsonObject(run=run)
    binding = payload["binding"]
    if not isinstance(binding, JsonObject):
        raise claims.FileScopeError("invalid binding")
    expected = encode(binding)
    if stage == "ops":
        proof = _verify(stage, OPS, revision, str(args.evidence))
        _check_replacement(admission, marker, wanted, payload, current)
        admission = JsonObject(
            review=payload,
            revision=revision,
            state="reviewing",
            prior=current,
            expected=digest(expected),
            reviews={"ops": proof},
        )
        save(root / REQUIRED, encode(wanted))
        save(path, encode(admission))
        return admission
    if not admission or marker != wanted:
        raise claims.FileScopeError("missing or stale admission")
    reviews = _matching_reviews(admission, payload, revision, expected)
    if stage != "publish":
        require(
            admission.get("state") == "reviewing" and current == admission.get("prior"),
            "review closed or binding changed",
        )
        reviews[stage] = _verify(stage, actors[stage], revision, str(args.evidence))
        save(path, encode(admission))
        return admission
    _verify_reviews(actors, reviews, revision)
    if admission.get("state") == "ready":
        _ = claims.file_scopes(repo, run, approval)
        return admission
    if admission.get("state") == "reviewing":
        require(current == admission.get("prior"), "prior binding changed")
        admission.update(state="pending", transaction=secrets.token_hex(16), caller=OPS)
        save(path, encode(admission))
    require(
        admission.get("state") == "pending"
        and admission.get("transaction")
        and current in (admission.get("prior"), digest(expected)),
        "unexpected pending binding",
    )
    if data != expected:
        save(target, expected)
    observed = record(target)
    require(
        observed == binding and safe_bytes(target) == expected,
        "binding read-back failed",
    )
    _ = claims.decode_scope(repo, run, approval, binding)
    admission.update(state="ready", observed=digest(expected))
    save(path, encode(admission))
    _ = claims.file_scopes(repo, run, approval)
    return admission
