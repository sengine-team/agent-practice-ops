"""Summarize agent approval prompts read from a blocked Herdr pane."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

_APPROVAL_MARKERS = (
    "Would you like to run the following command?",
    "Do you want to proceed?",
    "Do you want to make this edit",
    "Do you want to create",
    "Allow command?",
)
_PROMPT_CHROME = re.compile(
    r"^(?:[\u2500-\u257f\s]+|[\u203a\u276f>]?\s*\d+\.\s.*|Esc to .*)$"
)


def _prompt_content(lines: Iterable[str]) -> str:
    return next((ln for ln in lines if not _PROMPT_CHROME.match(ln)), "")


def _approval_command(lines: Sequence[str], idx: int) -> str:
    head = lines[:idx]
    if "Bash command" in head and (pos := head.index("Bash command") + 1) < idx:
        return head[pos]
    after = (ln.removeprefix("$ ") for ln in lines[idx + 1 :])
    return _prompt_content(after) or _prompt_content(reversed(head))


def approval_prompt_detail(
    pane_lines: Sequence[str], redact: Callable[[str], str]
) -> str:
    """Summarize a Codex or Claude Code approval prompt, else the last pane line."""
    lines = [s for ln in pane_lines if (s := ln.strip("\u2502 "))]
    marks = [i for i, ln in enumerate(lines) if ln.startswith(_APPROVAL_MARKERS)]
    if not marks:
        tail = _prompt_content(reversed(lines))
        return f"last line: {redact(tail)[:120]}" if tail else ""
    cmd = _approval_command(lines, marks[-1])
    return f"approval prompt: {redact(cmd)[:120]}" if cmd else "approval prompt"
