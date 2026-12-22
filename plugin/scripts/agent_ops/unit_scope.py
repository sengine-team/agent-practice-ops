"""Validate the protected scope receipt before issuing a unit capability."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from agent_ops import paths, units
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.units import Approval

from agent_ops.unit_scope_files import ADMISSION as ADMISSION
from agent_ops.unit_scope_files import FileScopeError as FileScopeError
from agent_ops.unit_scope_files import check_content as check_content
from agent_ops.unit_scope_files import read_file_scope as _read_file_scope
from agent_ops.unit_scope_files import record as record
from agent_ops.unit_scope_files import require as require
from agent_ops.unit_scope_files import safe_bytes as safe_bytes
from agent_ops.unit_scope_files import scope_object as scope_object
from agent_ops.unit_scope_files import unit_files as _unit_files

REQUIRED = "scope-required.json"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(obj: object) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode()


def receipt(run_id: str, approval: Approval, binding: JsonObject | None) -> None:
    root = paths.run_dir(run_id)
    required = record(root / REQUIRED)
    admission = record(root / ADMISSION)
    if required is None and admission is None:
        return
    if not required or not admission or not binding:
        raise FileScopeError("required scope missing")
    payload = admission.get("review")
    if not isinstance(payload, JsonObject):
        raise FileScopeError("scope review missing")
    revision = digest(encode(payload))
    encoded = encode(binding)
    status = (admission.get("state"), admission.get("revision"))
    plan = (payload.get("units_sha"), payload.get("approval_time"), payload.get("plan"))
    require(
        required == {"run": run_id}
        and admission.get("transaction")
        and status == ("ready", revision)
        and payload.get("binding") == binding
        and plan == (approval.units_sha, approval.time, approval.units.plan),
        "scope pending or changed",
    )
    require(
        admission.get("observed") == admission.get("expected") == digest(encoded)
        and safe_bytes(root / UNIT_FILE_SCOPE) == encoded,
        "scope pending or changed",
    )
    _check_reviews(admission, revision)


def _check_reviews(admission: JsonObject, revision: str) -> None:
    reviews = admission.get("reviews")
    require(
        isinstance(reviews, JsonObject)
        and reviews.keys() == {"ops", "staff", "owner"}
        and all(
            isinstance(v, JsonObject)
            and v.get("revision") == revision
            and v.get("evidence")
            for v in reviews.values()
        ),
        "missing exact scope approvals",
    )


def ready(repo: Path, run_id: str) -> bool:
    root = paths.run_dir(run_id)
    try:
        if not any(
            (root / name).exists(follow_symlinks=False)
            for name in (REQUIRED, ADMISSION, UNIT_FILE_SCOPE)
        ):
            return True
        state = units.plan_state(repo, run_id)
        if state.held or not state.approval:
            return False
        return file_scopes(repo, run_id, state.approval) is not None
    except (ValueError, OSError):
        return False


UNIT_FILE_SCOPE = "unit-file-scope.json"


def file_scopes(
    repo: Path, run_id: str, approval: Approval
) -> dict[str, frozenset[str]] | None:
    """Load a reviewed binding from the protected run state.

    The JSON object contains ``repo`` (resolved checkout), ``run``, ``plan_sha``
    (original approval SHA), and ``units`` (each approved unit ID to exact paths).
    A run with no binding uses its approved module scope.
    """
    data = _read_file_scope(paths.run_dir(run_id) / UNIT_FILE_SCOPE)
    receipt(run_id, approval, data)
    return None if data is None else decode_scope(repo, run_id, approval, data)


def decode_scope(
    repo: Path, run_id: str, approval: Approval, data: JsonObject
) -> dict[str, frozenset[str]]:
    if data.keys() != {"repo", "run", "plan_sha", "units"}:
        raise FileScopeError("binding requires exactly repo, run, plan_sha and units")
    identity = (data.get("repo"), data.get("run"), data.get("plan_sha"))
    if identity != (str(repo.resolve()), run_id, approval.plan_sha):
        raise FileScopeError(
            "binding does not match the approved repo, run and plan SHA"
        )
    rows = data.get("units")
    if not isinstance(rows, JsonObject) or rows.keys() != {
        unit.id for unit in approval.units.units
    }:
        raise FileScopeError("binding must name every approved unit exactly once")
    return {ident: _unit_files(ident, raw) for ident, raw in rows.items()}
