"""Host release operator. Read local policy afresh before each protected action.

A root-owned /etc/agent-ops-release/site.json pins host, uid, image, repo,
origin, candidate_receipt, baseline (inventory hash), contracts (plan to
contract hash), and the local hold state. approvals/<id>.json names the exact
approved consent key, owner_record, expires, holds_cleared and allow_restore.
Neither document is accepted from the sender.
"""

from __future__ import annotations

import os
import pwd
import re
import socket
import sys
from pathlib import Path

from agent_ops import release_bundle as bundle
from agent_ops import release_site_decision, release_site_inventory, release_site_verify
from agent_ops import release_site_files as files
from agent_ops import release_site_rehearsal as rehearsal
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.release_receipts import profiles
from agent_ops.release_site_decision import POLICY as _POLICY
from agent_ops.release_site_decision import policy_decision as _decision
from agent_ops.release_site_decision import trusted as _trusted
from agent_ops.release_site_verify import Context as Context
from agent_ops.release_site_verify import capture_result as _capture
from agent_ops.release_site_verify import operate_pending as _operate_pending
from agent_ops.release_site_verify import pending_release as _pending


def _context(data: JsonObject, artifact: Path) -> Context:
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    host = socket.gethostname()
    policy = _trusted(_POLICY / "site.json")
    if (
        host not in profiles()
        or host != data["host"]
        or host != policy["host"]
        or policy["uid"] != os.getuid()
        or policy.get("holds_cleared") is not True
    ):
        raise ValueError("release held or wrong host")
    root = home / ".local/state/agent-ops/releases/receiver"
    if (
        artifact.resolve(strict=True) != artifact
        or artifact.parent.parent != root
        or not re.fullmatch("[0-9a-f]{32}", artifact.parent.name)
    ):
        raise ValueError("unknown release staging directory")
    manifest = bundle.read_manifest(artifact)
    if (
        manifest["commit"] != data["commit"]
        or manifest["digest"] != data["digest"]
        or bundle.digest(artifact.read_bytes()) != data["digest"]
        or policy["candidate_receipt"] != files.fingerprint(manifest)
    ):
        raise ValueError("unpinned site candidate")
    sources = (
        __file__,
        bundle.__file__,
        files.__file__,
        rehearsal.__file__,
        release_site_decision.__file__,
        release_site_inventory.__file__,
        release_site_verify.__file__,
    )
    hashes = [bundle.digest(Path(path).read_bytes()) for path in sources]
    identity = JsonObject(
        commit=data["commit"],
        digest=data["digest"],
        candidate_receipt=policy["candidate_receipt"],
        installer=files.fingerprint(hashes),
        contract=files.fingerprint(policy["contracts"]),
    )
    return Context(home, host, policy, root, manifest, identity)


def _rehearse(context: Context, artifact: Path) -> JsonObject:
    initial = files.inventory(context.home)
    before = files.fingerprint(initial)
    if context.policy["baseline"] != before:
        raise ValueError("site baseline differs")
    result = rehearsal.rehearse(context.host, artifact, str(context.policy["image"]))
    if files.inventory(context.home) != initial:
        raise ValueError("host changed during rehearsal")
    bundle.persist(artifact.parent / "isolation.json", bundle.encode(result))
    return JsonObject(
        context.identity,
        before=before,
        recovery=before,
        profile=profiles()[context.host],
        isolated=True,
        worker_smoke=True,
        tree_verified=True,
        recovery_checked=True,
        unchanged_live_state=True,
    )


def _release_scope(context: Context, data: JsonObject, artifact: Path) -> JsonObject:
    if any(data[k] != v for k, v in context.identity.items()):
        raise ValueError("site release identity changed")
    host, targets, proofs = context.host, data["targets"], data["rehearsals"]
    if (
        not is_list(targets)
        or host not in targets
        or not isinstance(proofs, JsonObject)
    ):
        raise ValueError("host outside release scope")
    receipt, attempt = proofs[host], artifact.parent.name
    if not isinstance(receipt, JsonObject) or receipt.get("attempt") != attempt:
        raise ValueError("mismatched release attempt")
    inventory, baseline = data["inventory"], context.policy["baseline"]
    if not isinstance(inventory, JsonObject) or inventory[host] != baseline:
        raise ValueError("unapproved site baseline")
    return inventory


def operate(phase: str, data: JsonObject, artifact: Path) -> JsonObject:
    context = _context(data, artifact)
    if phase == "rehearse":
        return _rehearse(context, artifact)
    inventory = _release_scope(context, data, artifact)
    decision = _decision(data, phase in ("authorize-restore", "restore"))
    if phase in ("authorize", "authorize-restore"):
        return decision
    if phase == "capture":
        return _capture(context, data, artifact, inventory)
    prior = _pending(context, data, artifact, inventory)
    return _operate_pending(phase, context, data, artifact, prior)


def main() -> int:
    os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    raw = sys.stdin.buffer.read(8 * 1024 * 1024 + 1)
    packet = loads_object(raw.decode())
    if (
        len(raw) > 8 * 1024 * 1024
        or not packet
        or bundle.encode(packet) != raw
        or not isinstance(request := packet.get("request"), JsonObject)
    ):
        raise ValueError("invalid release site packet")
    result = operate(str(packet["phase"]), request, Path(str(packet["artifact"])))
    result.update(request_digest=bundle.digest(raw), result="pass")
    _ = sys.stdout.buffer.write(bundle.encode(result))
    return 0
