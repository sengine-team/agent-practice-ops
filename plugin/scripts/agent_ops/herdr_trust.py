"""Startup-prompt classification and folder-trust confirmation for Herdr panes."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import CommandResult, Runner

TRUST_WAIT_TIMEOUT_MS = "30000"
AGY_CONSENT_ERROR = "agy_consent_required"
AGY_CONSENT_BLOCKER = (
    "Antigravity CLI (agy) is blocked on its first-run Google data-sharing / "
    "Terms of Service consent screen; owner choice is required (never auto-accepted)."
)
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


# Our own echoed launch line carries tool rules such as ``Bash(git tag --delete *)``.
_TOOL_RULE = re.compile(r"\b(?:bash|read|edit|write|webfetch)\([^)]*\)", re.IGNORECASE)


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


def is_folder_trust_prompt(output: str, kind: str) -> bool:
    """True only when ``output`` shows a known folder-trust dialog for ``kind``."""
    text = " ".join(output.lower().split())
    if has_unsafe_marker(text):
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


def trust_keys(output: str) -> tuple[str, ...]:
    """Return the key sequence confirming a verified folder-trust prompt."""
    text = " ".join(output.lower().split())
    if _grok_yes_shortcut(output):
        return ("y", "enter")
    if _has_any(text, _YN_MARKERS) and "> 1." not in text:
        return ("y", "enter")
    no_pos = text.find("no, exit")
    yes_pos = max(text.find("yes, i trust this folder"), text.find("yes, proceed"))
    if _has_any(text, _NO_EXIT_CURSORS) or (0 <= no_pos < yes_pos):
        return ("down", "enter")
    return ("enter",)


def read_startup_pane(herdr: Runner, name: str) -> CommandResult:
    """Read visible pane text (avoids alternate-screen ``agent_not_idle`` failures)."""
    read = herdr(["agent", "read", name, "--source", "visible"])
    if read.returncode == 0:
        return read
    return herdr(
        ["agent", "read", name, "--source", "recent-unwrapped", "--lines", "40"]
    )


_WAIT_READY = ("--until", "idle", "--until", "done", "--timeout", TRUST_WAIT_TIMEOUT_MS)


def send_trust_and_wait(herdr: Runner, name: str, output: str) -> tuple[bool, bool]:
    """Send trust keys and wait for idle; return ``(ready, trust_approved)``."""
    if herdr(["agent", "send-keys", name, *trust_keys(output)]).returncode != 0:
        return False, False
    return herdr(["agent", "wait", name, *_WAIT_READY]).returncode == 0, True


def _settle_banner(
    herdr: Runner, name: str, kind: str, idle_ready: Callable[[], bool]
) -> tuple[str, bool, bool]:
    if idle_ready() or herdr(["agent", "wait", name, *_WAIT_READY]).returncode == 0:
        return "wait", True, False
    again = read_startup_pane(herdr, name)
    if again.returncode != 0:
        return "wait", False, False
    if is_agy_consent_prompt(again.stdout, kind):
        return "consent", False, False
    if is_folder_trust_prompt(again.stdout, kind):
        ok, approved = send_trust_and_wait(herdr, name, again.stdout)
        return "wait", ok, approved
    return "wait", False, False


def settle_startup_screen(
    herdr: Runner, name: str, kind: str, idle_ready: Callable[[], bool]
) -> tuple[str, bool, bool]:
    """Inspect and settle a startup screen: ``(outcome, ready, trust_approved)``."""
    read = read_startup_pane(herdr, name)
    if read.returncode != 0:
        return "wait", kind == "agy" and idle_ready(), False
    if is_agy_consent_prompt(read.stdout, kind):
        return "consent", False, False
    if is_folder_trust_prompt(read.stdout, kind):
        ok, approved = send_trust_and_wait(herdr, name, read.stdout)
        return "wait", ok, approved
    if is_agy_ready_or_banner(read.stdout, kind):
        return _settle_banner(herdr, name, kind, idle_ready)
    return "wait", False, False
