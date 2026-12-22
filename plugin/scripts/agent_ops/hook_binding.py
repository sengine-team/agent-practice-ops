"""Session-to-run binding helpers for the hook entrypoint."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import scope_gate
from agent_ops.runs import load_run
from agent_ops.units import plan_state

if TYPE_CHECKING:
    from agent_ops.declare import Run
    from agent_ops.hosts import HookInput
    from agent_ops.runs import SessionState

HOURS_ENV = "AGENT_RUNS_HOURS"
START_SECONDS = 60.0  # a started run binds only this soon after it was created

_DESCRIBED = re.compile(
    r'Run (?:(r-\d{8}-\d{4}-[0-9a-f]{4})|"[^"\n]*" \((r-\d{8}-\d{4}-[0-9a-f]{4})\)):'
)
_EXIT_LINE = re.compile(r"exit: (\d+)")
_UNSAFE_COMMAND = re.compile(r"[;&|<>`#\n\r]|\$\(")


def described_id(line: str) -> str | None:
    match = _DESCRIBED.match(line)
    if match is None:
        return None
    return match.group(1) or match.group(2)


def _is_spawn_route(command: str) -> bool:
    try:
        return "--spawn-route" in shlex.split(command)
    except ValueError:
        return "--spawn-route" in command


def _first_output_line(output: str) -> str | None:
    lines = output.splitlines()
    if lines and (leading := _EXIT_LINE.fullmatch(lines[0])):
        if int(leading.group(1)) != 0:
            return None
        lines = lines[1:]
    return lines[0] if lines else None


def started_run(call: HookInput, now: float) -> str | None:
    """Ruling E: the run this session's own ``agent-ops start`` just made.

    The id comes only from the first output line, ``describe()``'s ``Run ...``
    header. ``--spawn-route`` starts a separate route session so it never binds
    the caller. Grok puts an ``exit: <code>`` line before the output; it is
    skipped when the code is 0 and refuses the bind otherwise. The run must be
    live, made in the last 60 s, with no session yet, so a command that merely
    mentions ``agent-ops start`` or prints another run's id binds nothing.
    """
    is_start = (
        call.name == "PostToolUse"
        and call.is_shell
        and scope_gate.is_agent_ops(call.command, "start")
        and not _is_spawn_route(call.command)
    )
    first = _first_output_line(call.output) if is_start else None
    run_id = described_id(first) if first is not None else None
    run = load_run(run_id) if run_id is not None else None
    if (
        run is None
        or run.status == "ended"
        or run.sessions
        or not 0.0 <= now - run.created <= START_SECONDS
    ):
        return None
    return run.id


def initialized_run(call: HookInput) -> str | None:
    """The run a successful direct ``units init`` call just initialized.

    Codex can give a command a one-call ``AGENT_RUNS_RUN_ID`` assignment.
    That reaches the CLI but not its next hook event. Accept only that
    unchained command form and its own ``Run <id>:`` output.
    """
    if call.name != "PostToolUse" or not call.is_shell or call.failed is True:
        return None
    if not _is_direct_units_init(call.command):
        return None
    run = _run_from_output(call.output)
    return run.id if run is not None and run.status != "ended" else None


def _is_direct_units_init(command: str) -> bool:
    """Whether ``command`` is one unchained units-init invocation."""
    if _UNSAFE_COMMAND.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    index = 1 if words and words[0].startswith("AGENT_RUNS_RUN_ID=") else 0
    return (
        len(words) >= index + 3
        and Path(words[index]).name == "agent-ops"
        and words[index + 1 : index + 3] == ["units", "init"]
    )


def _run_from_output(output: str) -> Run | None:
    """Return the live run named by a successful Agent Ops output line."""
    found = next(
        (rid for line in output.splitlines() if (rid := described_id(line))), None
    )
    return load_run(found) if found is not None else None


def remember_initialized_plan(session: SessionState, run: Run) -> None:
    """Keep the changed revision this session showed to the owner."""
    if run.units_repo is None:
        return
    state = plan_state(Path(run.units_repo), run.id)
    if state.units is None:
        return
    session.pending_plan_sha = state.units.plan_sha if state.confirmable else ""
