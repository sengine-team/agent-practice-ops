"""Deliver and verify the initial dispatch prompt in a Grok pane."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from agent_ops import grok_screen

if TYPE_CHECKING:
    from agent_ops.commands import Runner


def _receipt(screen: str, expected: str) -> str:
    found = grok_screen.composer(screen)
    if found is None:
        return "unknown"
    if found.text == expected:
        return "pending"
    if not found.text and (
        expected in "".join(found.history.split())
        or re.search(r"(?m)^\s*[\u2801-\u28ff].*\[stop\]\s*$", found.history)
    ):
        return "submitted"
    return "unknown"


def _observe(herdr: Runner, name: str, expected: str, before: str) -> str:
    unchanged = True
    for _ in range(5):
        time.sleep(0.5)
        screen = grok_screen.read_visible_pane(herdr, name)
        unchanged = unchanged and screen == before
        state = _receipt(screen, expected)
        if state != "unknown":
            return state
    return "unchanged" if unchanged else "unknown"


def send(herdr: Runner, name: str, text: str, *, recover: bool = False) -> str:
    """Send into an empty composer and retry once if the screen confirms a miss."""
    before = (
        grok_screen.read_visible_pane(herdr, name)
        if recover
        else grok_screen.ready_screen(herdr, name)
    )
    box = grok_screen.composer(before)
    if box is None or not box.ready:
        return f"Grok agent {name}'s composer is not ready."
    expected = "".join(text.split())
    if recover and _receipt(before, expected) == "submitted":
        return ""
    prompt = ["agent", "prompt", name, text]
    sent = herdr(prompt)
    if sent.returncode:
        detail = (sent.stderr or sent.stdout).strip()
        return f"herdr agent prompt failed ({sent.returncode}): {detail}"
    state = _observe(herdr, name, expected, before)
    if state in {"pending", "unchanged"}:
        retry = ["agent", "send-keys", name, "enter"] if state == "pending" else prompt
        if herdr(retry).returncode == 0:
            state = _observe(herdr, name, expected, before)
    return (
        ""
        if state == "submitted"
        else f"Could not verify dispatch prompt submission in Grok agent {name}."
    )
