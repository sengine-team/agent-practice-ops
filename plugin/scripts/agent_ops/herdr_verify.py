"""Agent startup that is only reported ready once its screen is past every startup dialog.

For Codex it first checks hook trust and starts Claude instead when a hook is still untrusted.
A hook dialog that appears anyway closes the pane and falls back the same way, when the caller
can open a replacement pane.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import codex_fallback
from agent_ops.herdr_launch import (
    LaunchOptions,
    LaunchResult,
    close_superseded_panes,
    start_agent,
)
from agent_ops.herdr_trust import is_folder_trust_prompt, read_startup_pane

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner

    Reopen = Callable[[str], tuple[str, str, object]]
    """Open a new pane in the given folder; return ``(workspace, pane, ...)``, pane empty on failure."""


@dataclass(frozen=True)
class VerifiedLaunch(LaunchResult):
    """A launch result that also names the engine started and, after a fallback, why and where.

    When Codex could not start with trusted hooks, ``fallback`` says why Claude started
    instead, and ``workspace`` and ``pane`` name the new pane if it moved.
    """

    kind: str = ""
    fallback: str = ""
    workspace: str = ""
    pane: str = ""


def _verified(launched: LaunchResult, kind: str, fallback: str = "") -> VerifiedLaunch:
    base = (launched.ready, launched.waiting_on_prompt, launched.trust_approved)
    return VerifiedLaunch(*base, launched.error, launched.name, kind, fallback)


_HOOK_SCREEN_MARKERS = (
    "hooks need review",
    "hook is new or changed",
    "hooks are new or changed",
    "trust all and continue",
    "continue without trusting",
    "modified since last trusted",
    "review project hooks",
)


def _screen(herdr: Runner, name: str) -> str:
    read = read_startup_pane(herdr, name)
    return " ".join(read.stdout.lower().split()) if read.returncode == 0 else ""


def _hook_dialog(text: str) -> bool:
    return any(m in text for m in _HOOK_SCREEN_MARKERS)


def startup_screen_blocked(herdr: Runner, name: str, kind: str) -> bool:
    """True when a started agent's visible screen is a hook-review or trust dialog.

    ``herdr agent start`` can report success while the host still waits on such a
    dialog, so a session that looks started has to be read before it is trusted.
    """
    text = _screen(herdr, name)
    return _hook_dialog(text) or is_folder_trust_prompt(text, kind)


def _start(runner: Runner, opts: LaunchOptions) -> tuple[LaunchResult, str]:
    """Start the agent; return the result and its startup screen when it was read."""
    launched = start_agent(runner, opts)
    for _ in range(3):
        if "agent_pane_busy" not in launched.error:
            break
        time.sleep(0.5)
        launched = start_agent(runner, opts)
    look = launched.ready or (launched.waiting_on_prompt and opts.kind == "codex")
    if launched.error or not look:
        return launched, ""
    text = _screen(runner, launched.name or opts.name)
    blocked = _hook_dialog(text) or is_folder_trust_prompt(text, opts.kind)
    if launched.ready and blocked:
        return replace(launched, ready=False, waiting_on_prompt=True), text
    return launched, text


def _replace_stuck_codex(
    runner: Runner, opts: LaunchOptions, launched: LaunchResult, reopen: Reopen
) -> VerifiedLaunch:
    if codex_fallback.pane_cwd(runner, opts.pane) is None:
        return _verified(launched, opts.kind)
    check, cwd = codex_fallback.check_pane(runner, opts.pane)
    workspace, pane, _ = reopen(str(cwd))
    if not pane:
        return _verified(launched, opts.kind)
    close_superseded_panes(runner, [opts.pane], pane)
    if check.ok:
        check = replace(check, error="a hook dialog appeared after the check passed")
    claude, _ = _start(runner, codex_fallback.as_fallback(opts, pane))
    note = codex_fallback.file_brief(check, cwd, started=not claude.error)
    found = _verified(claude, codex_fallback.FALLBACK_KIND, note)
    return replace(found, workspace=workspace, pane=pane)


def where(launched: VerifiedLaunch, workspace: str, pane: str) -> tuple[str, str]:
    """The workspace and pane the agent ended up in, given the ones it was started in."""
    return launched.workspace or workspace, launched.pane or pane


def start_agent_verified(
    runner: Runner, opts: LaunchOptions, reopen: Reopen | None = None
) -> VerifiedLaunch:
    """Start ``opts.name``, retrying a busy pane, and report a stuck startup as waiting.

    A result with ``error`` set means Herdr could not start the agent at all. ``kind`` is
    the engine started. A Codex launch whose hooks are not all trusted starts Claude
    instead and says so in ``fallback``; ``reopen`` lets a hook dialog that slips past the
    check do the same.
    """
    if opts.kind == "codex":
        check, cwd = codex_fallback.check_pane(runner, opts.pane)
        if not check.ok:
            claude, _ = _start(runner, codex_fallback.as_fallback(opts))
            note = codex_fallback.file_brief(check, cwd, started=not claude.error)
            return _verified(claude, codex_fallback.FALLBACK_KIND, note)
    launched, screen = _start(runner, opts)
    if opts.kind != "codex" or reopen is None or not _hook_dialog(screen):
        return _verified(launched, opts.kind)
    return _replace_stuck_codex(runner, opts, launched, reopen)
