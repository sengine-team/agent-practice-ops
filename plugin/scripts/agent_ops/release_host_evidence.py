"""Release host evidence."""

from __future__ import annotations

import base64
import os
import time
from typing import TYPE_CHECKING

from agent_ops import release_bundle as bundle
from agent_ops import release_receipts as receipts
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.release_host_request import ID as _ID
from agent_ops.release_host_request import PROOF as _PROOF
from agent_ops.release_host_request import RELEASE as _RELEASE
from agent_ops.release_host_request import field as _field
from agent_ops.release_host_request import operator_name as _operator
from agent_ops.release_host_request import require as _require

if TYPE_CHECKING:
    from pathlib import Path


def private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if path.resolve() != path or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe receiver storage")


def rehearse_install(root: Path, data: JsonObject, host: str) -> JsonObject:
    archive = base64.b64decode(_field(data, "archive"), validate=True)
    manifest = data["manifest"]
    if (
        not isinstance(manifest, JsonObject)
        or manifest.get("commit") != data["commit"]
        or manifest.get("digest") != data["digest"]
        or bundle.digest(archive) != data["digest"]
    ):
        raise ValueError("artifact mismatch")
    stage = root / str(data["attempt"])
    stage.mkdir(mode=0o700)
    artifact = stage / f"release-{data['commit']}.tar.zst"
    bundle.persist(artifact, archive)
    bundle.persist(stage / "manifest.json", bundle.encode(manifest))
    request = JsonObject(data)
    del request["archive"]
    site = _operator("rehearse", request, artifact)
    checks = (
        "isolated",
        "worker_smoke",
        "recovery_checked",
        "unchanged_live_state",
        "tree_verified",
    )
    _require(site, *checks)
    if site.get("profile") != receipts.profiles()[host]:
        raise ValueError("wrong host profile")
    reply = JsonObject({key: data[key] for key in _ID | _RELEASE})
    for key in _PROOF | {"before", "recovery"}:
        reply[key] = _field(site, key)
    reply.update({key: site[key] for key in checks})
    reply.update(
        profile=site["profile"],
        result="pass",
        timestamp=time.time(),
        manifest_digest=bundle.digest(bundle.encode(manifest)),
    )
    bundle.persist(stage / "rehearsal.json", bundle.encode(reply))
    return reply


def _fleet_evidence(scope: JsonObject) -> tuple[JsonObject, JsonObject, JsonObject]:
    proofs, inventory, recovery = (
        scope[key] for key in ("rehearsals", "inventory", "recovery")
    )
    if not all(
        isinstance(group, JsonObject) and group.keys() == receipts.profiles().keys()
        for group in (proofs, inventory, recovery)
    ):
        raise ValueError("missing fleet evidence")
    assert isinstance(proofs, JsonObject)
    assert isinstance(inventory, JsonObject)
    assert isinstance(recovery, JsonObject)
    return proofs, inventory, recovery


def _matches_rehearsal(
    proof: JsonObject, row: JsonObject, host: str, before: object, recovery: object
) -> bool:
    if proof["attempt"] != row["attempt"] or proof["result"] != "pass":
        return False
    if not 0 <= time.time() - float(str(proof["timestamp"])) < 86400:
        return False
    if proof["host"] != host or proof["before"] != before:
        return False
    if proof["recovery"] != recovery or row.get("recovery") != recovery:
        return False
    return row.get("step") == "rehearse" and row.get("isolated_host") is True


def evidence_path(root: Path, scope: JsonObject, host: str) -> Path:
    proofs, inventory, recovery = _fleet_evidence(scope)
    row = proofs[host]
    if not isinstance(row, JsonObject):
        raise ValueError("missing host rehearsal")
    stage = root / _field(row, "attempt", r"[0-9a-f]{32}")
    if not stage.is_dir() or (stage / "consumed").exists():
        raise ValueError("unknown or consumed release rehearsal")
    private(stage)
    artifact = stage / f"release-{scope['commit']}.tar.zst"
    if any(
        path.is_symlink() or not path.is_file()
        for path in (stage / "manifest.json", stage / "rehearsal.json", artifact)
    ):
        raise ValueError("invalid staged evidence")
    proof = loads_object((stage / "rehearsal.json").read_text())
    if not proof or not _matches_rehearsal(
        proof, row, host, inventory[host], recovery[host]
    ):
        raise ValueError("stale or mismatched rehearsal")
    if (
        any(proof[key] != scope[key] for key in _RELEASE | _PROOF)
        or bundle.digest(artifact.read_bytes()) != scope["digest"]
        or bundle.digest(bundle.encode(bundle.read_manifest(artifact)))
        != proof["manifest_digest"]
    ):
        raise ValueError("stale or mismatched rehearsal")
    return artifact
