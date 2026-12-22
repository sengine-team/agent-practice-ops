"""Release site decision."""

from __future__ import annotations

import re
import time
from pathlib import Path

from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.release_lifecycle import require_authority

POLICY = Path("/etc/agent-ops-release")


def trusted(path: Path) -> JsonObject:
    if (
        path.resolve(strict=True) != path
        or not path.is_file()
        or any(
            p.stat().st_uid != 0 or p.stat().st_mode & 0o022
            for p in (path, *path.parents)
        )
    ):
        raise ValueError("untrusted release policy")
    policy = loads_object(path.read_text())
    if not policy:
        raise ValueError("missing release policy")
    return policy


def policy_decision(data: JsonObject, restore: bool) -> JsonObject:
    approval = str(data["approval"])
    if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,99}", approval):
        raise ValueError("invalid approval reference")
    decision = trusted(POLICY / "approvals" / f"{approval}.json")
    metadata = {"action", "attempt", "host", "sequence", "approval"}
    scope = JsonObject({k: v for k, v in data.items() if k not in metadata})
    now = time.time()
    require_authority(scope, decision, now)
    if (
        decision["owner_record"] != approval
        or not now < float(str(decision["expires"]))
        or (restore and decision.get("allow_restore") is not True)
    ):
        raise ValueError("expired or incomplete release approval")
    return decision
