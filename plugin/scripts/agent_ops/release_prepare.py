"""Release prepare."""

from __future__ import annotations

import base64
import socket
import subprocess
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import release_bundle as bundle
from agent_ops import release_receipts as receipts
from agent_ops.commands import PEER_SSH
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


_DRIVER = "/usr/local/libexec/agent-ops-release-host"

_REQUIRED = ("isolated", "worker_smoke", "recovery_checked", "unchanged_live_state")


@dataclass
class PendingActivation:
    """One remote success waiting for the controller's live-state check."""

    state: Path
    host: str
    scope: JsonObject
    step: str
    attempt: str
    details: JsonObject

    def finish(self, verify: Callable[[str, str], bool]) -> None:
        outcome = "verified"
        try:
            if not verify(self.host, str(self.scope["commit"])):
                raise ValueError("post-install drift")
        except (OSError, ValueError) as exc:
            self.details["failure"] = str(exc)
            outcome = "broken"
        _ = receipts.record(
            self.state,
            receipts.Receipt(self.host, self.step, outcome, self.attempt),
            self.details,
        )
        if outcome != "verified":
            raise ValueError(f"{self.host} deployment {outcome}")


def request(host: str, payload: JsonObject) -> JsonObject:
    """Send data only. An independently installed receiver owns host policy."""
    if host not in receipts.profiles():
        raise ValueError("unknown release target")
    argv = [_DRIVER]
    if host != socket.gethostname():
        argv = [
            PEER_SSH,
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            host,
            _DRIVER,
        ]
    result = subprocess.run(
        argv,
        input=bundle.encode(payload),
        stdout=subprocess.PIPE,
        check=True,
        timeout=3600,
    )
    reply = loads_object(result.stdout.decode())
    if not reply or any(
        reply.get(key) != payload[key]
        for key in ("host", "commit", "digest", "attempt", "action", "transport")
    ):
        raise ValueError("host response does not match the pending request")
    return reply


def prepare(
    state: Path, artifact: Path, plans: list[str], action: str, names: tuple[str, ...]
) -> JsonObject:
    manifest = bundle.read_manifest(artifact)
    blob = artifact.read_bytes()
    if bundle.digest(blob) != manifest["digest"]:
        raise ValueError("artifact digest mismatch")
    identity = JsonObject(
        commit=manifest["commit"],
        digest=manifest["digest"],
        transport="live",
        delivers=plans,
        operation=action,
        targets=list(names),
    )
    packet = JsonObject(
        identity, manifest=manifest, archive=base64.b64encode(blob).decode("ascii")
    )
    del blob
    inventory, rehearsals, recovery = JsonObject(), JsonObject(), JsonObject()
    for host, profile in receipts.profiles().items():
        attempt = uuid.uuid4().hex
        data = JsonObject(packet, host=host, action="rehearse", attempt=attempt)
        reply = request(host, data)
        if (
            reply.get("profile") != profile
            or reply.get("result") != "pass"
            or not all(reply.get(key) is True for key in _REQUIRED)
            or not reply.get("before")
            or not reply.get("recovery")
        ):
            raise ValueError(f"host rehearsal failed for {host}")
        for key in ("contract", "installer", "candidate_receipt"):
            value = reply.get(key)
            if (
                not isinstance(value, str)
                or not value
                or identity.setdefault(key, value) != value
            ):
                raise ValueError(f"inconsistent {key} for {host}")
        inventory[host] = reply["before"]
        recovery[host] = reply["recovery"]
        rehearsals[host] = receipts.record(
            state,
            receipts.Receipt(host, "rehearse", "pass", attempt),
            JsonObject(
                identity,
                before=reply["before"],
                recovery=reply["recovery"],
                isolated_host=True,
            ),
        )
    return JsonObject(
        identity, rehearsals=rehearsals, inventory=inventory, recovery=recovery
    )
