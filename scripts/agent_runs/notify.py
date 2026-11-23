"""Tell the owner a run paused: run its ``notify`` command, then log the pause."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from agent_runs import paths
from agent_runs.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_runs.declare import Run

type Runner = Callable[[list[str]], None]

NOTIFY_TIMEOUT_SECONDS = 2.0
DEFAULT_NOTIFY = ("notify-send", "agent-runs")


def undeclared_report(session_id: str) -> str:
    """Where a paused undeclared session writes its report."""
    return str(paths.state_dir() / "reports" / f"{session_id}.md")


def _run_command(command: list[str]) -> None:
    _ = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=NOTIFY_TIMEOUT_SECONDS,
        check=False,
    )


def notify(
    run: Run | None,
    reason: str,
    *,
    session_id: str = "",
    runner: Runner | None = None,
) -> None:
    """Tell the owner about a pause, then log it. Never raises.

    Runs the run's ``notify`` command with one line: run id, reason, report.
    """
    ident = run.id if run is not None else session_id
    report = run.report if run is not None else undeclared_report(session_id)
    command = list(run.notify) if run is not None else list(DEFAULT_NOTIFY)
    line = f"Run {ident} paused: {reason} Report: {report}"
    if command:
        try:
            (runner or _run_command)([*command, line])
        except Exception as exc:
            # A failed notification must not stop the hook; the pause still logs.
            log_event("notify-error", run=ident, error=f"{type(exc).__name__}: {exc}")
    log_event(
        "pause",
        run=run.id if run is not None else None,
        session=session_id,
        reason=reason,
        report=report,
    )
