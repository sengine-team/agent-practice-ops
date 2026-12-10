"""Verify Claude dispatch prompt submission through Herdr's visible pane."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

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
    for attempt in range(2):
        # Herdr queues its own Enter 300 ms after the paste.
        time.sleep(0.6)
        screen = herdr(["agent", "read", name, "--source", "visible"])
        if screen.returncode != 0:
            return f"Could not verify prompt submission in Claude agent {name}."
        if not _claude_prompt_pending(screen.stdout, text):
            return ""
        if attempt or herdr(["agent", "send-keys", name, "enter"]).returncode:
            break
    return f"The dispatch prompt is still in Claude agent {name}'s input box."


def prompt_dispatch(herdr: Runner, name: str, text: str, kind: str) -> str:
    """Deliver a dispatch prompt and recover a Claude composer left unsubmitted."""
    error = prompt_agent(herdr, name, text)
    return (
        _verify_claude_prompt(herdr, name, text)
        if not error and kind == "claude"
        else error
    )
