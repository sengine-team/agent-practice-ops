"""Agent startup that is only reported ready once its screen is past every startup dialog."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.herdr_launch import LaunchOptions, LaunchResult, start_agent
from agent_ops.herdr_trust import is_folder_trust_prompt, read_startup_pane

if TYPE_CHECKING:
    from agent_ops.commands import Runner

_BLOCKING_SCREEN_MARKERS = (
    "hooks need review",
    "hook is new or changed",
    "hooks are new or changed",
    "trust all and continue",
    "continue without trusting",
    "modified since last trusted",
    "review project hooks",
)


def startup_screen_blocked(herdr: Runner, name: str, kind: str) -> bool:
    """True when a started agent's visible screen is a hook-review or trust dialog.

    ``herdr agent start`` can report success while the host still waits on such a
    dialog, so a session that looks started has to be read before it is trusted.
    """
    read = read_startup_pane(herdr, name)
    if read.returncode != 0:
        return False
    text = " ".join(read.stdout.lower().split())
    return any(m in text for m in _BLOCKING_SCREEN_MARKERS) or is_folder_trust_prompt(
        text, kind
    )


def start_agent_verified(runner: Runner, opts: LaunchOptions) -> LaunchResult:
    """Start ``opts.name``, retrying a busy pane, and report a stuck startup as waiting.

    A result with ``error`` set means Herdr could not start the agent at all.
    """
    launched = start_agent(runner, opts)
    for _ in range(3):
        if "agent_pane_busy" not in launched.error:
            break
        time.sleep(0.5)
        launched = start_agent(runner, opts)
    if launched.error:
        return launched
    who = launched.name or opts.name
    if launched.ready and startup_screen_blocked(runner, who, opts.kind):
        return replace(launched, ready=False, waiting_on_prompt=True)
    return launched
