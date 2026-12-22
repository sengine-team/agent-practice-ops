"""Release site verify."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import release_bundle as bundle
from agent_ops import release_reuse
from agent_ops import release_site_files as files
from agent_ops import release_site_rehearsal as rehearsal
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.release_receipts import snapshot
from agent_ops.verification_live import verify_live
from agent_ops.verification_receipt import rows_of
from agent_ops.verification_verify import VerifyRequest, verify_sha

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class Context:
    home: Path
    host: str
    policy: JsonObject
    root: Path
    manifest: JsonObject
    identity: JsonObject


def check_origin(repo: Path, origin: str, artifact: Path, manifest: JsonObject) -> None:
    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), *args], timeout=90
        )

    commit = bundle.sha(str(manifest["commit"]))
    if not origin or git("remote", "get-url", "origin").decode().strip() != origin:
        raise ValueError("release origin changed")
    remote = "refs/remotes/origin/master"
    _ = git("fetch", "--quiet", "--no-tags", "origin", f"refs/heads/master:{remote}")
    _ = git("merge-base", "--is-ancestor", commit, remote)
    source = git(
        "archive", "--format=tar", commit, ".claude-plugin", ".agents/plugins", "plugin"
    )
    release_reuse.verify(artifact, source, manifest)


def _requested_contracts(policy: JsonObject, data: JsonObject) -> JsonObject:
    contracts, plans = policy["contracts"], data["delivers"]
    if not isinstance(contracts, JsonObject) or not is_list(plans) or not plans:
        raise ValueError("incomplete contract inventory")
    requested = plans == ["none"] or all(str(plan) in contracts for plan in plans)
    if not contracts or not requested:
        raise ValueError("incomplete contract inventory")
    return contracts


def _shipped(receipt: Mapping[str, object], commit: object, pin: object) -> bool:
    return (
        receipt["commit"] == commit
        and receipt["contract_sha256"] == pin
        and receipt["on_origin"] is True
        and bool(rows := rows_of(receipt["units"]))
        and all(row.get("verdict") == "shipped" for row in rows)
    )


def verify_plans(policy: JsonObject, data: JsonObject, live: Path | None) -> JsonObject:
    repo, contracts = Path(str(policy["repo"])), _requested_contracts(policy, data)
    results = JsonObject()
    for plan, pin in contracts.items():
        request = VerifyRequest(repo, repo / plan, str(data["commit"]))
        receipt = (
            verify_live(request, live_binary=live) if live else verify_sha(request)
        )
        if not _shipped(receipt, data["commit"], pin):
            raise ValueError(f"release verification failed for {plan}")
        results[plan] = receipt
    return results


def capture_result(
    context: Context, data: JsonObject, artifact: Path, inventory: JsonObject
) -> JsonObject:
    policy = context.policy
    repo, origin = Path(str(policy["repo"])), str(policy["origin"])
    check_origin(repo, origin, artifact, context.manifest)
    checks = verify_plans(policy, data, None)
    candidate = artifact.parent / "candidate.json"
    bundle.persist(candidate, bundle.encode(checks))
    before = files.fingerprint(files.capture(context.home, artifact))
    if before != inventory[context.host]:
        raise ValueError("stale release baseline")
    return JsonObject(
        before=before,
        recovery=before,
        recovery_checked=True,
        candidate_verified=True,
        origin_verified=True,
        baseline_verified=True,
    )


def pending_release(
    context: Context, data: JsonObject, artifact: Path, inventory: JsonObject
) -> JsonObject:
    journal = snapshot(context.root / "journal")
    if (
        not journal
        or journal[-1].get("result") != "pending"
        or data["action"] != data["operation"]
        or any(journal[-1].get(key) != value for key, value in data.items())
        or (artifact.parent / "consumed").read_bytes() != bundle.encode(data["attempt"])
    ):
        raise ValueError("no matching pending release")
    prior = loads_object((artifact.parent / "prior.json").read_text())
    if (
        not prior
        or files.fingerprint(prior) != inventory[context.host]
        or loads_object((artifact.parent / "candidate.json").read_text()) is None
    ):
        raise ValueError("invalid release capture")
    return prior


def _verify(
    context: Context, data: JsonObject, artifact: Path, prior: JsonObject
) -> JsonObject:
    current = files.inventory(context.home)
    if any(
        current[key] != prior[key] for key in ("units", "legacy", "settings")
    ) or current.get("services") != prior.get("services"):
        raise ValueError("changed host configuration or service state")
    launcher = files.verify(context.home, artifact)
    smoke = rehearsal.smoke(launcher, context.manifest)
    live = verify_plans(context.policy, data, launcher)
    _ = files.verify(context.home, artifact)
    evidence = bundle.encode(JsonObject(smoke=smoke, checks=live))
    bundle.persist(artifact.parent / "verified.json", evidence)
    return JsonObject(
        context.identity,
        live_verified=True,
        worker_smoke=True,
        tree_verified=True,
        resolution=str(launcher.relative_to(context.home)),
        activation=data["attempt"],
        live_receipt=bundle.digest(evidence),
    )


def operate_pending(
    phase: str, context: Context, data: JsonObject, artifact: Path, prior: JsonObject
) -> JsonObject:
    if phase == "activate":
        _ = files.switch(context.home, artifact, prior)
        return JsonObject(activated=True)
    if phase == "restore":
        files.restore(context.home, artifact, prior)
        return JsonObject(
            restored=True, observed=files.fingerprint(files.inventory(context.home))
        )
    if phase != "verify":
        raise ValueError("unknown release phase")
    return _verify(context, data, artifact, prior)
