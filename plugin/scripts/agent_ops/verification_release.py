"""Require a completed full batch result for a release in an opted-in repository."""

from __future__ import annotations

import socket
import tomllib
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.verification_batch import POLICY_FILE, PROFILE, tracked_batch
from agent_ops.verification_tier_policy import dict_val, str_list

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.verification_batch import Batch


def _required_hosts(batch: Batch, ref: str, commit: str) -> list[str] | None:
    code, raw = batch.run("show", f"{ref}:{POLICY_FILE}")
    if code:
        if batch.run("rev-parse", "--verify", ref)[0] == 0:
            rc, listing = batch.run("ls-tree", ref, "--", POLICY_FILE)
            if rc or listing:
                raise ValueError("Cannot read verification policy")
        elif ref == commit:
            raise ValueError("Cannot resolve release commit")
        return None
    policy = tomllib.loads(raw)
    if policy.get("enabled") is False:
        return None
    if policy.get("enabled") is not True or policy.get("version") != 1:
        raise ValueError("Invalid release verification policy")
    settings = dict_val(policy.get("batch", {}))
    if settings.get("full_profile", PROFILE) != PROFILE:
        raise ValueError("Unsupported full gate profile")
    hosts = settings.get("required_hosts", [])
    if hosts != str_list(hosts) or not all(str_list(hosts)):
        raise ValueError("Invalid required_hosts")
    return str_list(hosts)


def _check_results(batch: Batch, commit: str, required: set[str]) -> None:
    for event in reversed(batch.entries()):
        fields = event.fields
        if (
            event.kind not in {"full-result", "full-started"}
            or fields.get("commit") != commit
        ):
            continue
        host = fields.get("host")
        if (
            not isinstance(host, str)
            or host not in required
            or fields.get("profile") != PROFILE
        ):
            continue
        if (
            event.kind != "full-result"
            or fields.get("passed") is not True
            or fields.get("exit_code") != 0
        ):
            raise ValueError(
                f"Full verification failed or incomplete for {commit} on {host}"
            )
        required.remove(host)
    if required:
        raise ValueError(
            f"Missing full {PROFILE} verification for {commit} on {', '.join(sorted(required))}"
        )


def require_full(repo: Path, commit: str, git: Runner | None = None) -> bool:
    """Check both the integration policy and the requested commit before publishing."""
    batch = tracked_batch(repo, "master", git or make_runner("git"))
    if batch is None:
        raise ValueError("Cannot identify the release repository")
    required = {socket.gethostname()}
    active = False
    for ref in (batch.ref, commit):
        hosts = _required_hosts(batch, ref, commit)
        if hosts is not None:
            active = True
            required.update(hosts)
    if not active:
        return False
    if any(m.merge == commit or m.candidate == commit for m in batch.pending()):
        raise ValueError("Release commit is in an unpublished verification batch")
    _check_results(batch, commit, required)
    return True
