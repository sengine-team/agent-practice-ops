"""Verify dispatch prompt submission through Herdr's visible pane."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from agent_ops import grok_prompt
from agent_ops.herdr_launch import prompt_agent

if TYPE_CHECKING:
    from agent_ops.commands import Runner


def _claude_prompt_pending(screen: str, text: str) -> bool:
    # Claude also prefixes submitted messages with the prompt marker. Check only the composer.
    sections = re.split(r"(?m)^[ \t]*─{3,}.*$", screen)
    if len(sections) < 3:
        return False
    composer = "".join(sections[-2].split())
    return composer[:1] in ("\u276f", "❭") and composer[1:] == "".join(text.split())


def _verify_claude_prompt(herdr: Runner, name: str, text: str) -> str:
    time.sleep(0.6)
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0:
        return f"Could not verify prompt submission in Claude agent {name}."
    if not _claude_prompt_pending(screen.stdout, text):
        return ""
    return f"The dispatch prompt is still in Claude agent {name}'s input box."


def prompt_dispatch(herdr: Runner, name: str, text: str, kind: str) -> str:
    """Deliver a dispatch prompt and verify submission for hosts with visible composers."""
    if kind == "grok":
        return grok_prompt.send(herdr, name, text)
    error = prompt_agent(herdr, name, text)
    if not error and kind == "claude":
        return _verify_claude_prompt(herdr, name, text)
    return error
