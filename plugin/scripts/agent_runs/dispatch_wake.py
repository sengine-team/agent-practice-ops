"""Backlog fingerprinting and delivery-verified wakes for ``agent-runs tick``."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_runs import fleet
from agent_runs.commands import make_runner
from agent_runs.jsontypes import loads_object
from agent_runs.runs import atomic_write, log_event
from agent_runs.titles import run_title

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_runs.commands import Runner
    from agent_runs.declare import Run
    from agent_runs.run_policy import RunPolicy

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


def _deliver_wake(
    run: Run,
    message: str,
    collie_runner: Runner | None,
    notify_runner: Runner | None,
) -> bool:
    collie = collie_runner or fleet.find_collie()
    address = fleet.wake_address(collie, run.units_repo) if collie else None
    if (
        collie
        and address
        and collie(
            ["walky", "send", address, "--wake", "--subject", "agent-runs", message]
        ).returncode
        == 0
    ):
        return True
    if notify_runner is not None:
        return notify_runner([message]).returncode == 0
    return (
        bool(run.notify)
        and make_runner(run.notify[0])([*run.notify[1:], message]).returncode == 0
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
    if not _deliver_wake(req.run, msg, req.collie, req.notify):
        return idle, False, bfp
    atomic_write(
        req.folder / WAKE_FILE,
        json.dumps({"fingerprint": fp, "time": req.now}, indent=1),
    )
    return idle, True, bfp
