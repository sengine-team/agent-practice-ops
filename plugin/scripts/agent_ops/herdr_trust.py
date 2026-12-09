"""Startup-prompt classification and folder-trust confirmation for Herdr panes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult, Runner

TRUST_WAIT_TIMEOUT_MS = "30000"
_STALE_STATUSES = frozenset({"", "unknown", "exited", "stopped"})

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
_CODEX_YES = ("yes, continue", "yes, i trust", "[y/n]", "(y/n)")
_GROK_Q = ("trust this folder", "trust this directory")


def _has_any(text: str, phrases: tuple[str, ...]) -> bool:
    return any(p in text for p in phrases)


def _matches_trust(text: str, kind: str) -> bool:
    pairs = {
        "agy": (_AGY_Q, _AGY_YES),
        "claude": (_CLAUDE_Q, _CLAUDE_YES),
        "codex": (("do you trust the contents of this directory?",), _CODEX_YES),
    }
    if kind in pairs:
        qs, ys = pairs[kind]
        return _has_any(text, qs) and _has_any(text, ys)
    return kind == "grok" and _has_any(text, _GROK_Q)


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
        and _has_any(text, _AGY_BANNER_MARKERS)
    )


def trust_keys(output: str) -> tuple[str, ...]:
    """Return the key sequence confirming a verified folder-trust prompt."""
    text = " ".join(output.lower().split())
    if _has_any(text, _YN_MARKERS) and "> 1." not in text:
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


def herdr_rows(herdr: Runner, args: Sequence[str], key: str) -> list[JsonObject]:
    res = herdr(args)
    raw = loads_object(res.stdout) if res.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    rows = result.get(key) if isinstance(result, JsonObject) else None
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


def prune_stale_oversee_panes(
    herdr: Runner, ws_id: str, keep_pane: str | None, labels: Sequence[str]
) -> None:
    """Close agent-less duplicate oversee tabs in ``ws_id`` besides ``keep_pane``."""
    if not keep_pane:
        return
    others = [
        r
        for r in herdr_rows(herdr, ["pane", "list"], "panes")
        if r.get("workspace_id") == ws_id and r.get("pane_id") != keep_pane
    ]
    if not others:
        return
    wanted, tab_labels = set(labels), tab_label_map(herdr, ws_id)
    live = {a.get("pane_id") for a in herdr_rows(herdr, ["agent", "list"], "agents")}
    stale = [
        str(pid)
        for r in others
        if (pid := r.get("pane_id"))
        and pid not in live
        and str(r.get("agent_status", "")).lower() in _STALE_STATUSES
        and tab_labels.get(str(r.get("tab_id", "")), "") in wanted
    ]
    close_superseded_panes(herdr, stale, keep_pane)
