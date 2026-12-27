"""Full checks and recovery for pending integration batches."""

from __future__ import annotations

import json
import time
import tomllib
from typing import TYPE_CHECKING

from agent_ops.commands import git_common_dir

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner

from agent_ops.verification_batch_store import PROFILE as PROFILE
from agent_ops.verification_batch_store import Batch as Batch
from agent_ops.verification_batch_store import FullResult as FullResult
from agent_ops.verification_batch_store import Member as Member

MAX_MERGES = 4
POLICY_FILE = "agent-ops-verification.toml"


def tracked_batch(repo: Path, target: str, git: Runner) -> Batch | None:
    if target != "master":
        return None
    common = git_common_dir(repo, git)
    return (
        None
        if common is None
        else Batch(
            repo, common / "agent-ops" / "verification-batch" / target, target, git
        )
    )


def enabled(batch: Batch) -> bool:
    code, raw = batch.run("show", f"{batch.ref}:{POLICY_FILE}")
    if code:
        return False
    policy = tomllib.loads(raw)
    return policy.get("version") == 1 and policy.get("enabled") is True


def archive_stale(
    batch: Batch, head: str, members: list[Member], now: float | None = None
) -> Path:
    """Archive active stale events and append a terminal stale-cleared marker."""
    moment = time.time() if now is None else now
    archive_dir = batch.folder / "archive"
    archive_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive_path = archive_dir / f"stale-{int(moment)}-{head[:12]}.jsonl"
    lines = [
        json.dumps(
            {"time": entry.time, "kind": entry.kind, **entry.fields},
            default=str,
        )
        for entry in batch.active_events()
    ]
    _ = archive_path.write_text("\n".join(lines) + ("\n" if lines else ""))
    archive_path.chmod(0o600)
    batch.record(
        "stale-cleared",
        head=head,
        commits=[m.merge or m.candidate for m in members],
        dispatches=[m.dispatch for m in members],
        archive=str(archive_path),
    )
    return archive_path
