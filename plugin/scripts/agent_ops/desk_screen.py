"""Read a desk's visible screen for questions, drafts and quota notices."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from agent_ops import decision_dialog, herdr_quota_text, message_pointer

if TYPE_CHECKING:
    from agent_ops.commands import Runner

type Quota = Literal["", "menu", "limit"]
type ScreenState = tuple[str, bool, Quota]

_NOTICE_LINES = 12
_COMPOSER = ("\u276f", "\u276d", "\u203a", ">")
_LIMIT_NOTICE = re.compile(
    r"(?:you(?:'|\u2019)ve |you have )?"
    r"(?:hit your usage limit|usage limit reached|quota limit reached"
    r"|reached your quota limit|quota exceeded|out of quota)[.!]?"
    r"(?: (?:try again|wait until|resets?|please wait)[^.!]*[.!]?)?"
)


def shows_limit_notice(screen: str) -> bool:
    """True only for a standalone usage-limit screen with optional reset text."""
    lines = [" ".join(line.casefold().split()) for line in screen.splitlines()]
    rows = [line for line in lines if line]
    if (
        not rows
        or len(rows) > _NOTICE_LINES
        or any(r.startswith(_COMPOSER) for r in rows)
    ):
        return False
    return _LIMIT_NOTICE.fullmatch(" ".join(rows)) is not None


def read_screen(runner: Runner, pane: str, kind: str) -> ScreenState:
    """Return ``(blocking dialog, unsent draft, quota)`` for one pane."""
    seen = runner(["agent", "read", pane, "--source", "visible"])
    if seen.returncode != 0:
        return "desk screen unreadable", True, ""
    screen = seen.stdout
    if kind == "agy" and herdr_quota_text.shows_agy_quota_modal(screen):
        return "", False, "menu"
    if decision_dialog.classify(screen, kind) == "question":
        return "question dialog open", False, ""
    if shows_limit_notice(screen):
        return "", False, "limit"
    return "", message_pointer.draft_in_composer(screen), ""
