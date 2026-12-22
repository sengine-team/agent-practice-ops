"""Tell the owner a run paused, is wrapping up or ended: run its ``notify`` command, then log it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal, NamedTuple

from agent_ops import paths
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.declare import Run

type Runner = Callable[[list[str]], None]
type Kind = Literal["pause", "wrap-up", "end"]

_PHRASES: Final[Mapping[Kind, str]] = {
    "pause": "paused:",
    "wrap-up": "is wrapping up:",
    "end": "ended:",
}


class Notice(NamedTuple):
    """What changed for a run: the kind of change, why, and who ended it."""

    kind: Kind
    reason: str
    by: str | None = None


NOTIFY_TIMEOUT_SECONDS = 2.0
DEFAULT_NOTIFY = ("notify-send", "agent-ops")


def undeclared_report(session_id: str) -> str:
    """Where a paused undeclared session writes its report."""
    return str(paths.state_dir() / "reports" / f"{session_id}.md")


def _run_command(command: list[str]) -> None:
    import subprocess

    _ = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=NOTIFY_TIMEOUT_SECONDS,
        check=False,
    )


def send_line(line: str, runner: Runner | None = None) -> bool:
    """Show one owner notice with the default command. False when the notice could not be sent."""
    import subprocess

    try:
        (runner or _run_command)([*DEFAULT_NOTIFY, line])
    except (OSError, subprocess.SubprocessError) as exc:
        log_event("notify-error", error=f"{type(exc).__name__}: {exc}")
        return False
    return True


def notify(
    run: Run | None,
    notice: Notice,
    *,
    session_id: str = "",
    runner: Runner | None = None,
) -> None:
    """Tell the owner about a pause, wrap-up or end, then log it. Never raises.

    Runs the run's ``notify`` command with one line: run id, reason, report.
    ``notice.by``, when given, is logged with the event.
    """
    ident = run.id if run is not None else session_id
    report = run.report if run is not None else undeclared_report(session_id)
    command = list(run.notify) if run is not None else list(DEFAULT_NOTIFY)
    line = f"Run {ident} {_PHRASES[notice.kind]} {notice.reason} Report: {report}"
    if command:
        try:
            (runner or _run_command)([*command, line])
        except Exception as exc:
            # A failed notification must not stop the hook; the event still logs.
            log_event("notify-error", run=ident, error=f"{type(exc).__name__}: {exc}")
    fields = {} if notice.by is None else {"by": notice.by}
    log_event(
        notice.kind,
        run=run.id if run is not None else None,
        session=session_id,
        reason=notice.reason,
        report=report,
        **fields,
    )
