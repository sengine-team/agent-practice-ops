"""Target-side release receiver for a separately installed, trusted site operator.

The operator reads one JSON packet on stdin. It must independently perform the
named phase, return the packet digest as request_digest and report result=pass
with the evidence required below. No caller-supplied program is executed here.
"""

from __future__ import annotations

import fcntl
import os
import pwd
import sys
import tempfile
import time
from pathlib import Path

from agent_ops import release_bundle as bundle
from agent_ops import release_lifecycle as lifecycle
from agent_ops import release_receipts as receipts
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.release_host_evidence import evidence_path as _evidence
from agent_ops.release_host_evidence import private as _private
from agent_ops.release_host_evidence import rehearse_install as _rehearse
from agent_ops.release_host_request import ID as _ID
from agent_ops.release_host_request import PROOF as _PROOF
from agent_ops.release_host_request import SCOPE as _SCOPE
from agent_ops.release_host_request import field as _field
from agent_ops.release_host_request import operator_name as _operator
from agent_ops.release_host_request import require as _require
from agent_ops.release_host_request import validate_request as _validate

_MAX_INPUT = 64 * 1024 * 1024


def _home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _authorize(
    data: JsonObject, scope: JsonObject, artifact: Path, phase: str
) -> JsonObject:
    decision = _operator(phase, data, artifact)
    lifecycle.require_authority(scope, decision, time.time())
    if decision["owner_record"] != data["approval"]:
        raise ValueError("wrong approval")
    return decision


def _fresh_attempt(state: Path, host: str, data: JsonObject) -> None:
    attempt = str(data["attempt"])
    earlier = receipts.snapshot(state)
    last = receipts.reconcile(host, earlier, "", None, time.time())
    replayed = any(
        row.get("attempt") == attempt
        or int(str(row["sequence"])) >= int(str(data["sequence"]))
        for row in earlier
    )
    if replayed:
        raise ValueError("replayed release attempt")
    if last.get("reason") or last["verdict"] in ("pending", "broken"):
        raise ValueError("unresolved host release")


def _verified_capture(
    data: JsonObject, scope: JsonObject, artifact: Path, host: str
) -> None:
    capture = _operator("capture", data, artifact)
    _require(
        capture,
        "recovery_checked",
        "candidate_verified",
        "origin_verified",
        "baseline_verified",
    )
    inventory, recovery = scope["inventory"], scope["recovery"]
    assert isinstance(inventory, JsonObject)
    assert isinstance(recovery, JsonObject)
    if (
        capture.get("before") != inventory[host]
        or capture.get("recovery") != recovery[host]
    ):
        raise ValueError("changed host state or recovery")


def _verified_reply(data: JsonObject, scope: JsonObject, artifact: Path) -> JsonObject:
    _require(_operator("activate", data, artifact), "activated")
    live = _operator("verify", data, artifact)
    _require(live, "live_verified", "worker_smoke", "tree_verified")
    if any(live.get(key) != scope[key] for key in _PROOF | {"commit", "digest"}):
        raise ValueError("live contract mismatch")
    reply = JsonObject(data)
    for key in ("resolution", "live_receipt", "activation"):
        reply[key] = _field(live, key)
    reply.update(result="verified", marker=str(data["attempt"]))
    return reply


def _persist_activation(root: Path, reply: JsonObject) -> None:
    with tempfile.NamedTemporaryFile(dir=root.parent, delete=False) as marker:
        path = Path(marker.name)
        try:
            _ = marker.write(bundle.encode(reply))
            marker.flush()
            os.fsync(marker.fileno())
            _ = path.replace(root.parent / "activation.json")
        finally:
            path.unlink(missing_ok=True)


def _activate(
    root: Path, data: JsonObject, host: str, scope: JsonObject, artifact: Path
) -> JsonObject:
    state = root / "journal"
    attempt, action = str(data["attempt"]), str(data["action"])
    _fresh_attempt(state, host, data)
    _verified_capture(data, scope, artifact, host)
    _ = _authorize(data, scope, artifact, "authorize")
    _ = _evidence(root, scope, host)
    bundle.persist(artifact.parent / "consumed", bundle.encode(attempt))
    _ = receipts.record(state, receipts.Receipt(host, action, "pending", attempt), data)
    reply = JsonObject(data)
    try:
        reply.update(_verified_reply(data, scope, artifact))
        _persist_activation(root, reply)
    except Exception as exc:
        import logging

        diagnostic = RuntimeError(type(exc).__name__).with_traceback(exc.__traceback__)
        logging.getLogger(__name__).debug("Activation interrupted", exc_info=diagnostic)
        reply.update(result="broken", failure=type(exc).__name__)
        inventory = scope["inventory"]
        assert isinstance(inventory, JsonObject)
        try:
            _ = _authorize(data, scope, artifact, "authorize-restore")
            restored = _operator("restore", data, artifact)
            if (
                restored.get("restored") is True
                and restored.get("observed") == inventory[host]
            ):
                reply.update(result="rolled-back", restored=True)
        except Exception as failure:
            import logging

            diagnostic = RuntimeError(type(failure).__name__).with_traceback(
                failure.__traceback__
            )
            logging.getLogger(__name__).debug(
                "Host recovery interrupted", exc_info=diagnostic
            )
            reply["recovery_failure"] = type(failure).__name__
    _ = receipts.record(
        state, receipts.Receipt(host, action, str(reply["result"]), attempt), reply
    )
    return reply


def receive(data: JsonObject) -> JsonObject:
    """Enforce local host identity, host evidence and serialized mutation."""
    host = _validate(data)
    home = _home()
    root = home / ".local/state/agent-ops/releases/receiver"
    _private(root)
    if data["action"] == "rehearse":
        return _rehearse(root, data, host)
    scope = JsonObject({key: data[key] for key in _SCOPE})
    if data["action"] == "authorize":
        decision = _authorize(data, scope, _evidence(root, scope, host), "authorize")
        return JsonObject(
            {key: data[key] for key in _ID},
            **{
                key: decision[key]
                for key in ("approved", "holds_cleared", "owner_record")
            },
        )
    lock = home / ".local/state/update-rollout/update.lock"
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if lock.resolve() != lock:
        raise ValueError("invalid upgrade lock path")
    fd = os.open(lock, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "ab") as stream:
        deadline = time.monotonic() + 1800
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("lock-busy") from None
                time.sleep(1)
        artifact = _evidence(root, scope, host)
        _ = _authorize(data, scope, artifact, "authorize")
        return _activate(root, data, host, scope, artifact)


def main() -> int:
    """Accept one canonical, bounded request on standard input."""
    raw = sys.stdin.buffer.read(_MAX_INPUT + 1)
    if len(raw) > _MAX_INPUT:
        raise ValueError("oversized release message")
    data = loads_object(raw.decode())
    if not data or bundle.encode(data) != raw:
        raise ValueError("invalid release message")
    _ = sys.stdout.buffer.write(bundle.encode(receive(data)))
    return 0
