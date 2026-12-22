"""Verification merge checks."""

from __future__ import annotations

import json
import shutil
import socket
import time
import tomllib
from typing import TYPE_CHECKING

from agent_ops.jsontypes import loads_object
from agent_ops.verification_batch import MAX_MERGES, POLICY_FILE, PROFILE, FullResult
from agent_ops.verification_scratch import command, scratch_checkout

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.verification_batch import Batch


_CHECK_SECONDS = 3600


def merge_limit(batch: Batch) -> int:
    pending = batch.pending()
    base = pending[0].previous if pending else batch.tip()
    code, raw = batch.run("show", f"{base}:{POLICY_FILE}")
    if code:
        raise ValueError("cannot read pinned batch policy")
    profile: object = tomllib.loads(raw).get("batch", {})
    settings = loads_object(json.dumps(profile))
    if settings is None:
        raise ValueError("invalid batch policy table")
    if settings.get("full_profile", PROFILE) != PROFILE:
        raise ValueError("unsupported batch full profile")
    cap = settings.get("max_merges", MAX_MERGES)
    if type(cap) is not int or not 1 <= cap <= MAX_MERGES:
        raise ValueError(f"batch max_merges must be an integer from 1 to {MAX_MERGES}")
    return cap


def verify(batch: Batch, commit: str, *, fresh: bool = False) -> FullResult:
    """Run the configured initial full profile at exactly this commit."""
    existing = None if fresh else batch.result(commit)
    if existing is not None:
        return existing
    log = batch.folder / f"{commit}-{PROFILE}-{time.time_ns()}.log"
    host = socket.gethostname()
    batch.record(
        "full-started", commit=commit, profile=PROFILE, host=host, log=str(log)
    )
    members = batch.pending()
    with batch.checking(), scratch_checkout(batch.repo, commit) as scratch:
        if wait := shutil.which("wait-for-cpu"):
            code, output, _ = command([wait], scratch, _CHECK_SECONDS)
            if code != 0:
                _ = log.write_text(output, encoding="utf-8")
                raise ValueError(f"CPU wait failed. See {log}")
        code, output, _ = command(["just", "ci"], scratch, _CHECK_SECONDS)
        if code == 0 and not _checked_tree(batch, scratch.checkout, commit):
            code = 1
            output += (
                "\nFull verification changed the checked commit or tracked tree.\n"
            )
    _ = log.write_text(output, encoding="utf-8")
    if code is None:
        raise ValueError(f"Full verification could not finish. See {log}")
    if batch.pending() != members or socket.gethostname() != host:
        raise ValueError(f"Batch changed during full verification. See {log}")
    passed = code == 0
    batch.record(
        "full-result",
        commit=commit,
        profile=PROFILE,
        host=host,
        passed=passed,
        log=str(log),
        exit_code=code,
    )
    return FullResult(passed, log)


def _checked_tree(batch: Batch, checkout: Path, commit: str) -> bool:
    prefix = ["-C", str(checkout)]
    head = batch.git([*prefix, "rev-parse", "HEAD"])
    status = batch.git([*prefix, "status", "--porcelain", "--untracked-files=no"])
    return (
        head.returncode,
        head.stdout.strip(),
        status.returncode,
        status.stdout.strip(),
    ) == (
        0,
        commit,
        0,
        "",
    )
