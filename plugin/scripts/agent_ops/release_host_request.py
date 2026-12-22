"""Release host request."""

from __future__ import annotations

import os
import pwd
import re
import socket
import subprocess
from pathlib import Path

from agent_ops import release_bundle as bundle
from agent_ops import release_receipts as receipts
from agent_ops.jsontypes import JsonObject, is_list, loads_object

SITE = Path("/usr/local/libexec/agent-ops-release-site")

ID = {"host", "attempt", "action", "commit", "digest", "transport"}

RELEASE = {"commit", "digest", "operation", "targets", "delivers", "transport"}

PROOF = {"contract", "installer", "candidate_receipt"}

SCOPE = RELEASE | PROOF | {"inventory", "recovery", "rehearsals"}


def field(data: JsonObject, key: str, pattern: str = r"[^\x00-\x1f]+") -> str:
    value = data.get(key)
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"invalid {key}")
    return value


def operator_name(phase: str, data: JsonObject, artifact: Path) -> JsonObject:
    if (
        SITE.resolve(strict=True) != SITE
        or not SITE.is_file()
        or any(
            p.stat().st_uid or p.stat().st_mode & 0o022 for p in (SITE, *SITE.parents)
        )
    ):
        raise ValueError("untrusted site operator")
    packet = bundle.encode(
        JsonObject(phase=phase, request=data, artifact=str(artifact))
    )
    done = subprocess.run(
        [str(SITE)],
        input=packet,
        stdout=subprocess.PIPE,
        check=True,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": pwd.getpwuid(os.getuid()).pw_dir,
        },
        timeout=300,
    )
    reply = loads_object(done.stdout.decode())
    if (
        not reply
        or reply.get("request_digest") != bundle.digest(packet)
        or reply.get("result") != "pass"
    ):
        raise ValueError(f"missing site proof for {phase}")
    return reply


def require(reply: JsonObject, *checks: str) -> None:
    if not all(reply.get(name) is True for name in checks):
        raise ValueError("incomplete site checks")


def _valid_scope(operation: str, targets: list[object], plans: object) -> bool:
    if not is_list(plans) or not plans:
        return False
    listed = all(isinstance(plan, str) and plan.strip() for plan in plans)
    no_mixed_none = "none" not in plans or len(plans) == 1
    target_order = operation != "install" or targets == list(receipts.profiles())
    rollback_target = operation != "rollback" or (
        len(targets) == 1 and targets[0] in tuple(receipts.profiles())
    )
    return bool(listed and no_mixed_none and target_order and rollback_target)


def _validate_action(
    data: JsonObject, host: str, operation: str, targets: list[object]
) -> set[str]:
    action = field(data, "action")
    if action == "rehearse":
        return (
            ID
            | RELEASE
            | {"manifest", "archive"}
            | (PROOF if data.keys() >= PROOF else set())
        )
    if host not in targets or action not in ("authorize", operation):
        raise ValueError("action outside scope")
    if field(data, "approval", r"[a-zA-Z0-9._-]{1,100}") in (
        ".",
        "..",
        "fixture-only",
    ):
        raise ValueError("invalid approval")
    expected = ID | SCOPE | {"approval"}
    if action != "authorize":
        expected.add("sequence")
        sequence = data.get("sequence")
        if type(sequence) is not int or sequence < 1:
            raise ValueError("invalid sequence")
    return expected


def validate_request(data: JsonObject) -> str:
    host = field(data, "host")
    if (
        host != socket.gethostname()
        or host not in receipts.profiles()
        or data.get("transport") != "live"
    ):
        raise ValueError("unexpected release host")
    _ = bundle.sha(field(data, "commit"))
    _ = field(data, "digest", r"[0-9a-f]{64}")
    _ = field(data, "attempt", r"[0-9a-f]{32}")
    operation = field(data, "operation", "install|rollback")
    targets = data.get("targets")
    plans = data.get("delivers")
    if not is_list(targets) or not _valid_scope(operation, targets, plans):
        raise ValueError("invalid release scope")
    expected = _validate_action(data, host, operation, targets)
    if data.keys() != expected:
        raise ValueError("unexpected request fields")
    return host
