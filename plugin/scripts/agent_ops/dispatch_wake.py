"""Backlog fingerprinting and delivery-verified wakes for ``agent-ops tick``."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import herdr_launch, wake
from agent_ops.commands import make_runner
from agent_ops.jsontypes import loads_object
from agent_ops.runs import atomic_write, log_event
from agent_ops.titles import run_title

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.declare import Run
    from agent_ops.run_policy import RunPolicy

WAKE_FILE = "tick-wake.json"


def _backlog_lines(repo: Path, rels: Sequence[str]) -> list[str]:
    root = repo.resolve()
    items = [
        item
        for rel in rels
        if (target := (repo / rel).resolve()).exists() and target.is_relative_to(root)
        for item in (sorted(target.rglob("*")) if target.is_dir() else [target])
        if item.is_file()
    ]
    return [
        f"{p.relative_to(root).as_posix()}:{p.stat().st_size}:{p.stat().st_mtime_ns}\n"
        for p in items
    ]


def backlog_fingerprint(repo: Path, policy: RunPolicy | None) -> str:
    """Repo-agnostic fingerprint of configured ``backlog_paths`` or ``backlog_cmd``."""
    if policy is None:
        return ""
    lines = _backlog_lines(repo, policy.backlog_paths)
    if policy.backlog_cmd:
        try:
            done = subprocess.run(
                list(policy.backlog_cmd),
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            done = None
        if done is not None and done.returncode == 0 and done.stdout.strip():
            lines.append(done.stdout)
    if not lines:
        return ""
    return hashlib.sha256("".join(lines).encode()).hexdigest()[:16]


def _load_wake_fp(folder: Path) -> str:
    try:
        data = loads_object((folder / WAKE_FILE).read_text())
    except OSError:
        return ""
    val = data.get("fingerprint") if data else None
    return val if isinstance(val, str) else ""


def _deliver_wake(req: WakeRequest, message: str) -> bool:
    target, div = (
        herdr_launch.leader_for_repo(Path(req.run.units_repo))
        if req.run.units_repo
        else ("oversee", None)
    )
    res = wake.wake_agent(
        target,
        message,
        division=div,
        wake_if_sleeping=True,
        opts=wake.WakeOptions(herdr=req.herdr or req.collie, ops_runner=req.ops_runner),
    )
    if res.outcome in ("prompted", "started"):
        return True
    if res.outcome in ("deferred", "blocked"):
        return False
    if res.detail:
        log_event("tick-wake-failed", run=req.run.id, agent=target, error=res.detail)
    if req.notify is not None:
        return req.notify([message]).returncode == 0
    return (
        bool(req.run.notify)
        and make_runner(req.run.notify[0])([*req.run.notify[1:], message]).returncode
        == 0
    )


@dataclass(frozen=True)
class WakeRequest:
    """Inputs for liveness-idle detection and deduplicated wake delivery."""

    repo: Path
    run: Run
    folder: Path
    now: float
    active_writable: int
    spawned: Sequence[str]
    ready_count: int
    consult_needed: Sequence[str]
    policy: RunPolicy | None
    wake: bool
    dry_run: bool
    collie: Runner | None = None
    notify: Runner | None = None
    herdr: Runner | None = None
    ops_runner: Runner | None = None


def evaluate_wake(req: WakeRequest) -> tuple[bool, bool, str]:
    """Return ``(liveness_idle, wake_delivered, backlog_fp)`` for a tick pass."""
    bfp = backlog_fingerprint(req.repo, req.policy)
    idle = (
        req.active_writable == 0
        and not req.spawned
        and req.ready_count == 0
        and bool(req.consult_needed or bfp)
    )
    if not req.wake or req.dry_run or not (req.consult_needed or idle):
        return idle, False, bfp
    fp = hashlib.sha256(
        f"{','.join(req.consult_needed)}|{int(idle)}|{bfp}".encode()
    ).hexdigest()[:16]
    if fp == _load_wake_fp(req.folder):
        return idle, False, bfp
    if idle:
        log_event(
            "liveness-idle",
            run=req.run.id,
            consult=list(req.consult_needed),
            backlog_fp=bfp,
        )
    title = run_title(req.run)
    msg = (
        f'Run "{title}" ({req.run.id}): consult needed for {", ".join(req.consult_needed)}.'
        if req.consult_needed
        else f'Run "{title}" ({req.run.id}): liveness-idle with open backlog ({bfp}).'
    )
    if not _deliver_wake(req, msg):
        return idle, False, bfp
    atomic_write(
        req.folder / WAKE_FILE,
        json.dumps({"fingerprint": fp, "time": req.now}, indent=1),
    )
    return idle, True, bfp
