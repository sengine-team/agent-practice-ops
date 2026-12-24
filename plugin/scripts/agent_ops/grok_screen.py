"""Recognize the Grok composer and confirm submission through the visible pane."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.commands import COMMAND_TIMEOUT
from agent_ops.herdr_trust import has_unsafe_marker, is_folder_trust_prompt

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_ops.commands import Runner


_GROK_BOX = re.compile(
    r"(?m)^[ \t]*╭─[^\n]*╮[ \t]*\n"
    r"(?P<body>(?:[ \t]*│[^\n]*│[ \t]*\n)+)"
    r"[ \t]*╰─[^\n]*╯"
)
_HOOK_LOAD_BANNER = re.compile(
    r"^[^\S\r\n]*Hooks loaded with \d+ errors?\. See /hooks or grok inspect\.[^\S\r\n]*$",
    re.MULTILINE,
)
_SIDEBAR_NEW_AGENT = re.compile(r"^[ \t]*▏?[ \t]*\+ New Agent[ \t]*│", re.MULTILINE)
_SIDEBAR_PROJECTS = re.compile(r"Projects(?:[ \t]+\[\+\])?")
_VISIBLE_SCREEN_ATTEMPTS = 31
_VISIBLE_SCREEN_TIMEOUT_SECONDS = 15.0


def has_unsafe_screen_marker(screen: str) -> bool:
    """Check for blocking markers after removing Grok's hook-load status line."""
    return has_unsafe_marker(
        " ".join(_HOOK_LOAD_BANNER.sub("", screen).lower().split())
    )


@dataclass(frozen=True)
class Composer:
    text: str
    history: str
    footer: str

    @property
    def ready(self) -> bool:
        footer = " ".join(self.footer.lower().split())
        return not (
            self.text
            or ":cancel" in footer
            or has_unsafe_screen_marker(self.footer)
            or is_folder_trust_prompt(self.footer, "grok")
        )


def right_viewport(screen: str) -> tuple[str, bool]:
    """Return the composer viewport and whether the sidebar has keyboard focus."""
    new_agent = _SIDEBAR_NEW_AGENT.search(screen)
    if new_agent is None:
        return screen, False
    divider = len(new_agent[0]) - 1
    lines = screen.split("\n")
    if any(line.strip() and line[divider : divider + 1] != "│" for line in lines):
        return screen, False
    labels = [line[:divider].strip() for line in lines]
    projects = next(
        (
            index
            for index, label in enumerate(labels)
            if _SIDEBAR_PROJECTS.fullmatch(label)
        ),
        -1,
    )
    if projects < 0 or "Sessions" not in labels[projects + 1 :]:
        return screen, False
    rows = [line[divider + 1 :] for line in lines]
    header = next((row.lstrip() for row in rows if row.strip()), "")
    focused = header == "[Sidebar]" or header.startswith("[Sidebar] ")
    return "\n".join(rows), focused


def composer(screen: str) -> Composer | None:
    """Locate the last composer and separate its input, history, and footer."""
    screen, sidebar_focused = right_viewport(screen)
    if sidebar_focused:
        return None
    boxes = list(_GROK_BOX.finditer(screen))
    if not boxes:
        return None
    box = boxes[-1]
    rows = [line.strip()[1:-1].strip() for line in box["body"].splitlines()]
    if not rows[0].startswith("\u276f"):
        return None
    value = "".join("".join(rows).split()).removeprefix("\u276f")
    return Composer(value, screen[: box.start()], screen[box.end() :])


def read_visible_pane(herdr: Runner, name: str) -> str:
    """Read the current visible screen without accepting retained pane history."""
    read = herdr(["agent", "read", name, "--source", "visible"])
    return read.stdout if read.returncode == 0 else ""


def visible_screens(herdr: Runner, name: str) -> Iterator[str]:
    """Yield bounded successful reads of the current visible pane."""
    deadline = time.monotonic() + _VISIBLE_SCREEN_TIMEOUT_SECONDS
    for attempt in range(_VISIBLE_SCREEN_ATTEMPTS):
        if attempt:
            delay = deadline - time.monotonic()
            if delay <= 0:
                return
            time.sleep(min(0.5, delay))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        token = COMMAND_TIMEOUT.set(min(remaining, COMMAND_TIMEOUT.get()))
        try:
            screen = read_visible_pane(herdr, name)
        finally:
            COMMAND_TIMEOUT.reset(token)
        if screen and time.monotonic() < deadline:
            yield screen


def ready_screen(herdr: Runner, name: str) -> str:
    """Wait for an empty composer on the current visible screen."""
    for screen in visible_screens(herdr, name):
        box = composer(screen)
        if box is not None and box.ready:
            return screen
    return ""
