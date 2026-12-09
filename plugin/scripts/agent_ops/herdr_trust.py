"""Startup-prompt classification and folder-trust confirmation for Herdr panes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult, Runner

TRUST_WAIT_TIMEOUT_MS = "30000"
_STALE_STATUSES = frozenset({"", "unknown", "exited", "stopped"})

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


def has_unsafe_marker(text: str) -> bool:
    """True when normalized pane text shows a non-trust prompt requiring the owner."""
    return _has_any(text, _UNSAFE_MARKERS)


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
_GROK_Q = ("trust this folder", "trust this directory")


_TRUST_PAIRS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "agy": (_AGY_Q, _AGY_YES),
    "claude": (_CLAUDE_Q, _CLAUDE_YES),
    "codex": (_CODEX_Q, _CODEX_YES),
    "grok": (_GROK_Q, ("",)),
}


def _has_any(text: str, phrases: tuple[str, ...]) -> bool:
    return any(p in text for p in phrases)


def _matches_trust(text: str, kind: str) -> bool:
    pair = _TRUST_PAIRS.get(kind)
    return pair is not None and _has_any(text, pair[0]) and _has_any(text, pair[1])


def is_folder_trust_prompt(output: str, kind: str) -> bool:
    """True only when ``output`` shows a known folder-trust dialog for ``kind``."""
    text = " ".join(output.lower().split())
    return _matches_trust(text, kind) and not has_unsafe_marker(text)


def is_agy_ready_or_banner(output: str, kind: str) -> bool:
    """True when an ``agy`` pane displays its startup banner or interactive prompt."""
    if kind != "agy":
        return False
    text = " ".join(output.lower().split())
    return _has_any(text, _AGY_BANNER_MARKERS) and not has_unsafe_marker(text)


_NO_EXIT_CURSORS = (
    "\u276f no, exit",
    "\u276f 1. no, exit",
    "> no, exit",
    "> 1. no, exit",
    "\u203a no, exit",
    "\u203a 1. no, exit",
)


def trust_keys(output: str) -> tuple[str, ...]:
    """Return the key sequence confirming a verified folder-trust prompt."""
    text = " ".join(output.lower().split())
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


def _herdr_result(herdr: Runner, args: Sequence[str]) -> JsonObject:
    res = herdr(args)
    raw = loads_object(res.stdout) if res.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    return result if isinstance(result, JsonObject) else JsonObject()


def agent_is_idle_ready(herdr: Runner, name: str) -> bool:
    """True when ``herdr agent get`` reports an interactive-ready idle/done agent."""
    agent = _herdr_result(herdr, ["agent", "get", name]).get("agent")
    return (
        isinstance(agent, JsonObject)
        and agent.get("agent_status") in ("idle", "done")
        and agent.get("interactive_ready") is True
    )


def herdr_rows(herdr: Runner, args: Sequence[str], key: str) -> list[JsonObject]:
    rows = _herdr_result(herdr, args).get(key)
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def tab_label_map(herdr: Runner, ws_id: str) -> dict[str, str]:
    tabs = herdr_rows(herdr, ["tab", "list", "--workspace", ws_id], "tabs")
    return {str(tid): str(r.get("label", "")) for r in tabs if (tid := r.get("tab_id"))}


def close_superseded_panes(
    herdr: Runner, pane_ids: Sequence[str], keep_pane: str = ""
) -> None:
    """Close each pane in ``pane_ids`` except ``keep_pane``."""
    for pane_id in pane_ids:
        if pane_id != keep_pane:
            _ = herdr(["pane", "close", pane_id])


def is_int_pane(row: JsonObject, tab_labels: dict[str, str]) -> bool:
    vals = (
        tab_labels.get(str(row.get("tab_id", "")), ""),
        str(row.get("tab_label", "")),
        str(row.get("label", "")),
    )
    return any(v.startswith("int:") for v in vals)


def prune_stale_oversee_panes(herdr: Runner, ws_id: str, keep_pane: str | None) -> None:
    """Close unfocused agent-less stale/bare-shell tabs in ``ws_id`` besides ``keep_pane``."""
    if not keep_pane:
        return
    others = [
        r
        for r in herdr_rows(herdr, ["pane", "list"], "panes")
        if r.get("workspace_id") == ws_id and r.get("pane_id") != keep_pane
    ]
    if not others:
        return
    tab_labels = tab_label_map(herdr, ws_id)
    skip: set[object] = {keep_pane, None, ""} | {
        a.get("pane_id") for a in herdr_rows(herdr, ["agent", "list"], "agents")
    }
    stale = [
        str(r["pane_id"])
        for r in others
        if r.get("pane_id") not in skip
        and r.get("focused") is not True
        and not is_int_pane(r, tab_labels)
        and str(r.get("agent_status", "")).lower() in _STALE_STATUSES
    ]
    close_superseded_panes(herdr, stale, keep_pane)
