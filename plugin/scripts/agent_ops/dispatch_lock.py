"""Serialize updates to a run's dispatcher queue."""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import reconcile, units
from agent_ops.integrate import IntegrateError, integration_lock
from agent_ops.landing_evidence import Landing
from agent_ops.runs import FILE_MODE

if TYPE_CHECKING:
    from collections.abc import Generator

    from agent_ops.declare import Run
    from agent_ops.landing_evidence import Receipt

TICK_LOCK = "tick.lock"


@contextmanager
def tick_lock(folder: Path) -> Generator[bool]:
    """Acquire a non-blocking exclusive lock on ``tick.lock``."""
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / TICK_LOCK, os.O_RDWR | os.O_CREAT, FILE_MODE)
    locked = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            locked = False
        yield locked
    finally:
        if locked:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def reconcile_landing(
    run: Run, unit_commit: tuple[str, str], receipt: Receipt, *, now: float
) -> str:
    """Record a landing while excluding ticks and regular integration."""
    if (
        run.units_repo is None
        or run.status != "running"
        or run.draining_since is not None
    ):
        raise IntegrateError(f"Run {run.id} must be running with approved units.")
    repo = Path(run.units_repo)
    folder = units.units_dir(repo, run.id)
    if folder is None or not folder.is_dir():
        raise IntegrateError(f"Run {run.id} has no unit ledger.")
    with tick_lock(folder) as locked:
        if not locked:
            raise IntegrateError(
                f"A tick is running for {run.id}. Try again after it finishes."
            )
        with integration_lock(folder, run.id):
            return reconcile.record_landing(
                repo, folder, run, Landing(*unit_commit, receipt), now
            )
