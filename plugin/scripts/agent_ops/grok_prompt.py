"""Recognize the Grok composer and confirm submission through the visible pane."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_ops.commands import Runner


_GROK_BOX = re.compile(
    r"(?m)^[ \t]*╭─[^\n]*╮[ \t]*\n"
    r"(?P<body>(?:[ \t]*│[^\n]*│[ \t]*\n)+)"
    r"[ \t]*╰─[^\n]*╯"
)


def _grok_composer(screen: str) -> tuple[str, str] | None:
    boxes = list(_GROK_BOX.finditer(screen))
    if not boxes:
        return None
    box = boxes[-1]
    rows = [line.strip()[1:-1].strip() for line in box["body"].splitlines()]
    if not rows[0].startswith("\u276f"):
        return None
    value = "".join("".join(rows).split()).removeprefix("\u276f")
    return value, screen[: box.start()]


def ready_screen(herdr: Runner, name: str) -> str:
    """Wait for the visible Grok input box after Herdr reports startup success."""
    for attempt in range(31):
        if attempt:
            time.sleep(0.5)
        read = herdr(["agent", "read", name, "--source", "visible"])
        screen = read.stdout if read.returncode == 0 else ""
        footer = screen.rstrip().split("\n")[-1].lower()
        composer = _grok_composer(screen)
        if composer is not None and not composer[0] and ":cancel" not in footer:
            return screen
    return ""


def _receipt(screen: str, expected: str) -> str:
    composer = _grok_composer(screen)
    if composer is None:
        return "unknown"
    value, history = composer
    if value == expected:
        return "pending"
    if expected in "".join(history.split()) or re.search(
        r"(?m)^\s*[\u2801-\u28ff].*\[stop\]\s*$", history
    ):
        return "submitted"
    return "unknown"


def _observe(herdr: Runner, name: str, expected: str, before: str) -> str:
    unchanged = True
    for _ in range(5):
        time.sleep(0.5)
        read = herdr(["agent", "read", name, "--source", "visible"])
        screen = read.stdout if read.returncode == 0 else ""
        unchanged = unchanged and screen == before
        state = _receipt(screen, expected)
        if state != "unknown":
            return state
    return "unchanged" if unchanged else "unknown"


def send(herdr: Runner, name: str, text: str) -> str:
    """Send into an empty composer and retry once if the screen confirms a miss."""
    before = ready_screen(herdr, name)
    if not before:
        return f"Grok agent {name}'s composer is not ready."
    prompt = ["agent", "prompt", name, text]
    sent = herdr(prompt)
    if sent.returncode:
        return f"herdr agent prompt failed ({sent.returncode}): {(sent.stderr or sent.stdout).strip()}"
    expected = "".join(text.split())
    state = _observe(herdr, name, expected, before)
    if state in {"pending", "unchanged"}:
        retry = ["agent", "send-keys", name, "enter"] if state == "pending" else prompt
        if herdr(retry).returncode == 0:
            state = _observe(herdr, name, expected, before)
    if state == "submitted":
        return ""
    return f"Could not verify dispatch prompt submission in Grok agent {name}."
