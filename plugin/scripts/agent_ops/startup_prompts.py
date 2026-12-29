"""Recognize startup dialogs without reading panes or sending input."""

from __future__ import annotations

import re
from typing import Literal

_AGY_CONSENT_MARKERS = (
    "terms of service & data use",
    "security notice & data use",
    "terms of service:",
    "privacy notice",
    "data-sharing",
    "data sharing",
    "improve google products",
)
_HOOK_REVIEW_MARKERS = (
    "hooks",
    "hook ",
    "hook:",
    "hook?",
    "hook.",
    "new or changed",
    "review required",
    "trust all and continue",
    "continue without trusting",
    "modified since last trusted",
)
_UNSAFE_MARKERS = (
    *_HOOK_REVIEW_MARKERS,
    *_AGY_CONSENT_MARKERS,
    "api key",
    "login",
    "sign in",
    "oauth",
    "requesting permission for",
    "tab amend",
    "do you want to proceed?",
    "delete",
)
_AGY_BANNER_MARKERS = (
    "antigravity cli",
    "auto mode:",
    "? for shortcuts",
    "press up to edit",
    "auto · ",
    "gemini 4",
)
_YN_MARKERS = ("[y/n]", "(y/n)", "press y", "y to trust")


def is_hook_review_prompt(output: str) -> bool:
    """True when pane text shows a hook-review dialog requiring owner review."""
    return _has_any(" ".join(output.lower().split()), _HOOK_REVIEW_MARKERS)


# Our own echoed launch line carries tool rules such as ``Bash(git tag --delete *)``
# and ``command(git tag --delete)``.
_TOOL_RULE = re.compile(
    r"\b(?:bash|command|read|read_file|edit|write|webfetch)\([^)]*\)", re.IGNORECASE
)


def has_unsafe_marker(text: str) -> bool:
    """True when normalized pane text shows a non-trust prompt requiring the owner."""
    return _has_any(_TOOL_RULE.sub(" ", text), _UNSAFE_MARKERS)


_AGY_Q = (
    "do you trust the contents of this project?",
    "trust this folder?",
    "do you trust this folder?",
    "do you trust the files in this folder?",
)
_AGY_YES = ("yes, i trust this folder", "yes, trust", "enter confirm", *_YN_MARKERS)
_CLAUDE_Q = ("do you trust the files in this folder?", "quick safety check")
_CLAUDE_YES = ("yes, i trust this folder", "yes, proceed", "[y/n]", "(y/n)")
_CODEX_Q = ("do you trust the contents of this directory?", "trust this folder?")
_CODEX_YES = ("yes, continue", "yes, i trust", "trust and continue", "[y/n]", "(y/n)")
_TRUST_PAIRS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "agy": (_AGY_Q, _AGY_YES),
    "grok": ((), ()),  # Grok requires an anchored multiline dialog.
    "claude": (_CLAUDE_Q, _CLAUDE_YES),
    "codex": (_CODEX_Q, _CODEX_YES),
}


def _has_any(text: str, phrases: tuple[str, ...]) -> bool:
    return any(p in text for p in phrases)


def _matches_trust(text: str, kind: str) -> bool:
    pair = _TRUST_PAIRS.get(kind)
    return pair is not None and _has_any(text, pair[0]) and _has_any(text, pair[1])


_GROK_QUESTION = re.compile(
    r"(?im)^[ \t│>▶\u276f\u203a]*do you trust the contents of\s+this directory\?[ \t│]*$"
)
_GROK_YES = re.compile(
    r"(?im)^[ \t│>▶\u276f\u203a]*(?:yes,[ \t]*proceed[ \t]+y|y[ \t]+yes,[ \t]*proceed)[ \t│]*$"
)
_GROK_LEGACY = re.compile(
    r"(?im)^[ \t│>▶\u276f\u203a]*trust this (?:folder|directory)(?: to continue|\?)?"
    r"(?:\s*(?:\[y/n\]|\(y/n\)):?)?[ \t│]*$"
)


_DIALOG_END = re.compile(
    r"(?i)[\s│─╰╯]*(?:(?:n[ \t]+)?no,? (?:quit|exit|cancel|decline)(?:[ \t]+n)?[\s│─╰╯]*)?"
    r"(?:enter or y to trust\s*·\s*n or esc to quit[\s│─╰╯]*)?"
    r"(?:grok build\s+\d+(?:\.\d+)+(?:\s+\[[^\]]+\])?[\s│─╰╯]*)?\Z"
)


def _grok_yes_shortcut(screen: str) -> bool:
    """Match the Grok question and its active confirmation row."""
    question = _GROK_QUESTION.search(screen)
    answer = _GROK_YES.search(screen, question.end()) if question else None
    return answer is not None and bool(_DIALOG_END.fullmatch(screen[answer.end() :]))


def _matches_grok_dialog(screen: str) -> bool:
    """Recognize a current directory or legacy folder dialog."""
    legacy = _GROK_LEGACY.search(screen)
    return _grok_yes_shortcut(screen) or (
        legacy is not None and bool(_DIALOG_END.fullmatch(screen[legacy.end() :]))
    )


_REPO_TRUST_TITLE = "Trust this repository?"
_REPO_TRUST_END = (
    "\u276f No, continue without its permissions",
    "Yes, I trust this repository",
    "enter to confirm · esc to cancel",
)


def repo_trust_dialog(screen: str) -> Literal["", "no", "unsafe"]:
    """Classify Claude's repository trust dialog at the end of ``screen``.

    ``no`` means the whole dialog is recognized with the cursor on No, so Enter
    grants nothing. ``unsafe`` is the dialog in any other state. Never add this
    wording to the folder-trust markers: that path chooses Yes.
    """
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    if _REPO_TRUST_TITLE not in lines:
        return ""
    if not lines[-1].lower().startswith("enter to confirm"):
        return ""
    at = len(lines) - 1 - lines[::-1].index(_REPO_TRUST_TITLE)
    head = lines[at + 1 : at + 3]
    known = (
        tuple(lines[-3:]) == _REPO_TRUST_END
        and len(head) == 2
        and head[0].startswith("/")
        and head[1].startswith("Opened from /")
    )
    return "no" if known else "unsafe"


def is_folder_trust_prompt(output: str, kind: str) -> bool:
    """True only when ``output`` shows a known folder-trust dialog for ``kind``."""
    text = " ".join(output.lower().split())
    if kind not in _TRUST_PAIRS or has_unsafe_marker(text):
        return False
    if kind == "grok":
        return _matches_grok_dialog(output)
    return _matches_trust(text, kind)


def is_agy_consent_prompt(output: str, kind: str) -> bool:
    """True when ``output`` shows agy's first-run consent/Terms screen."""
    return kind == "agy" and _has_any(
        " ".join(output.lower().split()), _AGY_CONSENT_MARKERS
    )


def is_agy_ready_or_banner(output: str, kind: str) -> bool:
    """True when an ``agy`` pane displays its startup banner or interactive prompt."""
    if kind != "agy":
        return False
    text = " ".join(output.lower().split())
    return _has_any(text, _AGY_BANNER_MARKERS) and not has_unsafe_marker(text)


_NO_EXIT_CURSORS = tuple(
    f"{cur} {num}no, exit" for cur in ("\u276f", ">", "\u203a") for num in ("", "1. ")
)


def trust_keys(output: str, kind: str | None = None) -> tuple[str, ...]:
    """Return the key sequence confirming a verified folder-trust prompt."""
    text = " ".join(output.lower().split())
    kinds = (kind,) if kind is not None else tuple(_TRUST_PAIRS)
    if not any(is_folder_trust_prompt(output, cli) for cli in kinds):
        return ()
    if _grok_yes_shortcut(output):
        return ("y", "enter")
    if _has_any(text, _YN_MARKERS) and "> 1." not in text:
        return ("y", "enter")
    no_pos = text.find("no, exit")
    yes_pos = max(text.find("yes, i trust this folder"), text.find("yes, proceed"))
    if _has_any(text, _NO_EXIT_CURSORS) or (0 <= no_pos < yes_pos):
        return ("down", "enter")
    return ("enter",)


_HOOK_SCREEN_MARKERS = (
    "hooks need review",
    "hook is new or changed",
    "hooks are new or changed",
    "trust all and continue",
    "continue without trusting",
    "modified since last trusted",
    "review project hooks",
)
_PINNED_BLOCKERS = (
    *_HOOK_SCREEN_MARKERS,
    "hit your usage limit",
    "usage limit reached",
    "quota exceeded",
)


def hook_dialog(text: str, *, pinned: bool = False) -> bool:
    """Only the narrow hook and pinned limit markers trigger launch fallback."""
    return _has_any(
        " ".join(text.lower().split()),
        _PINNED_BLOCKERS if pinned else _HOOK_SCREEN_MARKERS,
    )
