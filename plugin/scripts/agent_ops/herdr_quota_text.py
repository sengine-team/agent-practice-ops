"""Recognize Antigravity's active quota menu in visible pane text."""

from __future__ import annotations

import re

_DIVIDER = re.compile(r"(?m)^\s*─{3,}[^\n]*$")
_TITLE = "antigravity cli quota limit reached"


def shows_agy_quota_modal(screen: str) -> bool:
    """True when the quota menu and its key help sit below the last composer divider."""
    footer = _DIVIDER.split(screen)[-1]
    lines = [" ".join(line.casefold().split()) for line in footer.splitlines()]
    return _TITLE in lines and any(
        line.startswith("keyboard:") and "enter select" in line and "esc close" in line
        for line in lines
    )
