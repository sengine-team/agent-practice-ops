"""Queue a division leader handoff rotation without waiting in its Stop hook."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import Runner

_SESSION_ENV = frozenset(
    {"CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_RUNS_UNIT"}
)


def leader_handoff(environ: Mapping[str, str]) -> Path:
    """Return the calling leader's or chat session's designated handoff file."""
    from agent_ops import prompts

    root = prompts.state_root(environ=environ).resolve()
    if divisions.is_chat_session(environ):
        slug = environ["AGENT_OPS_CHAT_SUBJECT"].strip().strip("-_")
        return prompts.handoff_path(f"chat-{slug}", state_dir=root)
    name = environ.get("AGENT_OPS_DIVISION") or environ.get("AGENT_RUNS_DIVISION", "")
    div = divisions.find_division(name, divisions.load_divisions()) if name else None
    agent = divisions.agent_name(div or name or None)
    return prompts.handoff_path(agent, state_dir=root)


def wake_stop_brief(division: str, brief_id: str, reason: str) -> None:
    """Queue a pointer-marked inbox wake for a Stop-hook notice outside the CLI."""
    found = divisions.find_desk(division, divisions.load_divisions())
    if found is None:
        return
    body = f"Brief {reason.removeprefix('brief ')}"
    from agent_ops import wake as _wake

    opts = _wake.WakeOptions(key=f"brief:{brief_id}", pointer=True)
    _ = _wake.wake_agent(
        divisions.agent_name(found), body, division=found.name, opts=opts
    )


def queue(environ: Mapping[str, str]) -> None:
    """Spawn a detached rotation only for the division's recorded leader pane."""
    name, pane = environ.get("AGENT_OPS_DIVISION", ""), environ.get("HERDR_PANE_ID", "")
    if not name or not pane or environ.get("AGENT_RUNS_MODE") != "route":
        return
    if environ.get("AGENT_RUNS_NO_TICK") or environ.get("AGENT_OPS_DISPATCH_ID"):
        return
    div = divisions.find_division(name, divisions.load_divisions())
    from agent_ops import leader_load, oversee_sessions, prompts

    if div is None or leader_load.division_paused(div.name):
        return
    label, agent = divisions.workspace_label(div.tag), divisions.agent_name(div)
    if oversee_sessions.rotation_requested(
        label, pane
    ) and prompts.current_handoff_ready(agent, label, pane_id=pane):
        launch_detached(["oversee", div.tag, "--rotate", "--handoff-pane", pane])


def leader_lock_path(agent: str) -> Path:
    return divisions.state_path() / "locks" / f"oversee-{agent}"


def _save_request(
    agent: str, label: str, pane: str, kind: str, model: str = ""
) -> None:
    from agent_ops import oversee_sessions, prompts
    from agent_ops.oversee_target import OverseeError

    with divisions.file_lock(leader_lock_path(agent)):
        started = oversee_sessions.session_started_at(label, pane_id=pane)
        if started is None:
            return
        deferred = not prompts.handoff_ready(agent, started)
        oversee_sessions.record_rotation_request(
            label, pane, kind, deferred=deferred, model=model
        )
        if deferred:
            target = " ".join(filter(None, (kind, model)))
            msg = f"deferred {label} -> {target} ({pane}): waiting for checkpoint"
            raise OverseeError(msg)


def wait_for_handoff(
    runner: Runner,
    div: divisions.Division | None,
    pane_id: str,
    kind: str,
    model: str = "",
) -> bool:
    agent = divisions.agent_name(div)
    label = divisions.workspace_label(div.tag if div is not None else None)
    clean_model = model.strip()
    if kind or clean_model:
        _save_request(agent, label, pane_id, kind, clean_model)
    until = (a for s in ("idle", "done", "blocked") for a in ("--until", s))
    wait = ["agent", "wait", pane_id, *until, "--timeout", "30000"]
    from agent_ops import herdr_launch, prompts

    while prompts.current_handoff_ready(agent, label, pane_id=pane_id):
        settled = runner(wait)
        if herdr_launch.error_code(settled) != "timeout":
            return settled.returncode == 0
    return False


def _installed_cli() -> Path | None:
    bin_dir = Path(os.environ.get("AGENT_RUNS_BIN_DIR") or Path.home() / ".local/bin")
    cmd = (bin_dir / "agent-ops").resolve()
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    providers = (data / "agent-practices/host-providers/agent-practice-ops").resolve()
    if not cmd.is_relative_to(providers):
        return None
    parts = cmd.relative_to(providers).parts
    if (
        len(parts) == 4
        and parts[1:] == ("plugin", "scripts", "agent-ops")
        and re.fullmatch(r"[a-f0-9]{40}", parts[0])
    ):
        return cmd
    return None


def launch_detached(args: Sequence[str]) -> None:
    """Start an agent-ops command without the originating session or its streams."""
    import shutil
    import subprocess

    bundled = Path(__file__).resolve().parent.parent / "agent-ops"
    if os.environ.get("AGENT_RUNS_HOOK_HOST") == "codex" and not bundled.is_file():
        cmd = _installed_cli()
    else:
        installed = shutil.which("agent-ops")
        cmd = Path(installed) if installed is not None else bundled
    if cmd is None or not cmd.is_file():
        return
    _ = subprocess.Popen(
        [str(cmd), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env={key: val for key, val in os.environ.items() if key not in _SESSION_ENV},
    )
