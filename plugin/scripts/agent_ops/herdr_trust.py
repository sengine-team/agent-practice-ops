"""Startup-prompt classification and folder-trust confirmation for Herdr panes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import CommandResult, Runner

TRUST_WAIT_TIMEOUT_MS = "30000"

_UNSAFE_MARKERS = (
    "hooks",
    "hook ",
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


def has_unsafe_marker(text: str) -> bool:
    """True when normalized pane text shows a non-trust prompt requiring the owner."""
    return any(m in text for m in _UNSAFE_MARKERS)


def _matches_agy_trust(text: str) -> bool:
    has_q = (
        "do you trust the contents of this project?" in text
        or "trust this folder?" in text
        or "do you trust this folder?" in text
        or "do you trust the files in this folder?" in text
    )
    has_yes = (
        "yes, i trust this folder" in text
        or "yes, trust" in text
        or "enter confirm" in text
        or any(m in text for m in _YN_MARKERS)
    )
    return has_q and has_yes


def _matches_trust(text: str, kind: str) -> bool:
    if kind == "agy":
        return _matches_agy_trust(text)
    if kind == "claude":
        has_q = (
            "do you trust the files in this folder?" in text
            or "quick safety check" in text
        )
        has_yes = (
            "yes, i trust this folder" in text
            or "yes, proceed" in text
            or "[y/n]" in text
            or "(y/n)" in text
        )
        return has_q and has_yes
    if kind == "codex":
        return "do you trust the contents of this directory?" in text and (
            "yes, continue" in text
            or "yes, i trust" in text
            or "[y/n]" in text
            or "(y/n)" in text
        )
    return kind == "grok" and (
        "trust this folder" in text or "trust this directory" in text
    )


def is_folder_trust_prompt(output: str, kind: str) -> bool:
    """True only when ``output`` shows a known folder-trust dialog for ``kind``."""
    text = " ".join(output.lower().split())
    return bool(text) and not has_unsafe_marker(text) and _matches_trust(text, kind)


def is_agy_ready_or_banner(output: str, kind: str) -> bool:
    """True when an ``agy`` pane displays its startup banner or interactive prompt."""
    if kind != "agy":
        return False
    text = " ".join(output.lower().split())
    return (
        bool(text)
        and not has_unsafe_marker(text)
        and any(m in text for m in _AGY_BANNER_MARKERS)
    )


def trust_keys(output: str) -> tuple[str, ...]:
    """Return the key sequence confirming a verified folder-trust prompt."""
    text = " ".join(output.lower().split())
    if any(m in text for m in _YN_MARKERS) and "> 1." not in text:
        return ("y", "enter")
    return ("enter",)


def read_startup_pane(herdr: Runner, name: str) -> CommandResult:
    """Read visible pane text (avoids alternate-screen ``agent_not_idle`` failures)."""
    read = herdr(["agent", "read", name, "--source", "visible"])
    if read.returncode == 0:
        return read
    return herdr(
        ["agent", "read", name, "--source", "recent-unwrapped", "--lines", "40"]
    )


def agent_is_idle_ready(herdr: Runner, name: str) -> bool:
    """True when ``herdr agent get`` reports an interactive-ready idle/done agent."""
    got = herdr(["agent", "get", name])
    if got.returncode != 0:
        return False
    parsed = loads_object(got.stdout)
    result = parsed.get("result") if parsed is not None else None
    agent = result.get("agent") if isinstance(result, JsonObject) else None
    if not isinstance(agent, JsonObject):
        return False
    return (
        agent.get("agent_status") in ("idle", "done")
        and agent.get("interactive_ready") is True
    )
