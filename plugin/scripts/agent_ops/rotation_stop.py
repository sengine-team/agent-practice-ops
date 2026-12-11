"""Queue a division leader handoff rotation without waiting in its Stop hook."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, prompts

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_SESSION_ENV = frozenset(
    {"CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_RUNS_UNIT"}
)


def leader_handoff(environ: Mapping[str, str]) -> Path:
    """Return the calling leader's designated handoff file."""
    name = environ.get("AGENT_OPS_DIVISION") or environ.get("AGENT_RUNS_DIVISION", "")
    division = (
        divisions.find_division(name, divisions.load_divisions()) if name else None
    )
    agent = divisions.agent_name(division or name or None)
    return prompts.handoff_path(
        agent, state_dir=prompts.state_root(environ=environ).resolve()
    )


def queue(environ: Mapping[str, str]) -> None:
    """Spawn a detached rotation only for the division's recorded leader pane."""
    name = environ.get("AGENT_OPS_DIVISION", "")
    pane = environ.get("HERDR_PANE_ID", "")
    if not name or not pane or environ.get("AGENT_RUNS_MODE") != "route":
        return
    if environ.get("AGENT_RUNS_NO_TICK") or environ.get("AGENT_OPS_DISPATCH_ID"):
        return
    div = divisions.find_division(name, divisions.load_divisions())
    if div is None or not prompts.current_handoff_ready(
        divisions.agent_name(div), divisions.workspace_label(div), pane_id=pane
    ):
        return
    launch_detached(["oversee", div.tag, "--rotate", "--handoff-pane", pane])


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
