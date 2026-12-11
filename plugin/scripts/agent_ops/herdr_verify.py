"""Agent startup that is only reported ready once its screen is past every startup dialog.

For Codex it first checks hook trust and, when a hook is still untrusted, starts the host
quota selection ranks best among claude, grok and agy instead (Claude when selection has no
answer). A hook dialog that appears anyway closes the pane and falls back the same way, when
the caller can open a replacement pane.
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
from agent_ops.herdr_prompt import prompt_dispatch as prompt_dispatch
from agent_ops.herdr_trust import is_folder_trust_prompt, read_startup_pane
from agent_ops.worker_models import cli_model

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.codex_hook_gate import HookCheck
    from agent_ops.commands import Runner

    Reopen = Callable[[str], tuple[str, str, object]]
    """Open a new pane in the given folder; return ``(workspace, pane, ...)``, pane empty on failure."""


@dataclass(frozen=True)
class VerifiedLaunch(LaunchResult):
    """A launch result that also names the engine started and, after a fallback, why and where.

    When Codex could not start with trusted hooks, ``fallback`` says why ``kind`` started
    instead, and ``workspace`` and ``pane`` name the new pane if it moved.
    """

    kind: str = ""
    fallback: str = ""
    workspace: str = ""
    pane: str = ""
    model: str | None = None


def _verified(
    launched: LaunchResult, opts: LaunchOptions, fallback: str = ""
) -> VerifiedLaunch:
    base = (launched.ready, launched.waiting_on_prompt, launched.trust_approved)
    return VerifiedLaunch(
        *base,
        launched.error,
        launched.name,
        opts.kind,
        fallback,
        model=cli_model(opts.kind, opts.extra_args),
        error_code=launched.error_code,
    )


_HOOK_SCREEN_MARKERS = (
    "hooks need review",
    "hook is new or changed",
    "hooks are new or changed",
    "trust all and continue",
    "continue without trusting",
    "modified since last trusted",
    "review project hooks",
)
_BUSY_RETRY_SECONDS = 15.0
_BUSY_RETRY_INTERVAL = 0.5
CODEX_STARTUP_BLOCKED = "codex_startup_blocked"
_PINNED_BLOCKERS = (
    *_HOOK_SCREEN_MARKERS,
    "hit your usage limit",
    "usage limit reached",
    "quota exceeded",
)


def _screen(herdr: Runner, name: str) -> str:
    read = read_startup_pane(herdr, name)
    return " ".join(read.stdout.split()) if read.returncode == 0 else ""


def _hook_dialog(text: str, markers: tuple[str, ...] = _HOOK_SCREEN_MARKERS) -> bool:
    normalized = text.lower()
    return any(m in normalized for m in markers)


def startup_screen_blocked(herdr: Runner, name: str, kind: str) -> bool:
    """True when a started agent's visible screen is a hook-review or trust dialog.

    ``herdr agent start`` can report success while the host still waits on such a
    dialog, so a session that looks started has to be read before it is trusted.
    """
    text = _screen(herdr, name)
    return _hook_dialog(text) or is_folder_trust_prompt(text, kind)


def _start(runner: Runner, opts: LaunchOptions) -> tuple[LaunchResult, str]:
    """Start the agent; return the result and its startup screen when it was read."""
    # Herdr can return the new pane while its shell startup hooks are still running.
    deadline = time.monotonic() + _BUSY_RETRY_SECONDS
    launched = start_agent(runner, opts)
    while launched.error_code == "agent_pane_busy":
        if time.monotonic() + _BUSY_RETRY_INTERVAL >= deadline:
            break
        time.sleep(_BUSY_RETRY_INTERVAL)
        if time.monotonic() >= deadline:
            break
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
    runner: Runner,
    opts: LaunchOptions,
    launched: LaunchResult,
    reopen: Reopen,
    task: tuple[str, str],
) -> VerifiedLaunch:
    if codex_fallback.pane_cwd(runner, opts.pane) is None:
        return _verified(launched, opts)
    check, cwd = codex_fallback.check_pane(runner, opts.pane)
    workspace, pane, _ = reopen(str(cwd))
    if not pane:
        return _verified(launched, opts)
    close_superseded_panes(runner, [opts.pane], pane)
    if check.ok:
        check = replace(check, error="a hook dialog appeared after the check passed")
    moved = codex_fallback.as_fallback(opts, *task, pane=pane)
    found = _fall_back(runner, moved, check, cwd)
    return replace(found, workspace=workspace, pane=pane)


def _fall_back(
    runner: Runner, opts: LaunchOptions, check: HookCheck, cwd: Path
) -> VerifiedLaunch:
    other, _ = _start(runner, opts)
    note = codex_fallback.file_brief(
        check, cwd, kind=opts.kind, started=not other.error
    )
    return _verified(other, opts, note)


def where(launched: VerifiedLaunch, workspace: str, pane: str) -> tuple[str, str]:
    """The workspace and pane the agent ended up in, given the ones it was started in."""
    return launched.workspace or workspace, launched.pane or pane


def start_agent_verified(
    runner: Runner,
    opts: LaunchOptions,
    reopen: Reopen | None = None,
    *,
    task: str = "build",
    role: str = "",
) -> VerifiedLaunch:
    """Start ``opts.name``, retrying a busy pane, and report a stuck startup as waiting.

    A pinned Codex launch returns hook and quota blockers in ``error``. With fallback
    allowed, untrusted hooks select the highest-ranked other host for ``task``.
    ``reopen`` lets a late hook dialog use that fallback in a new pane.
    """
    if opts.kind == "codex":
        check, cwd = codex_fallback.check_pane(runner, opts.pane)
        if not check.ok:
            if not opts.allow_host_fallback:
                return VerifiedLaunch(
                    ready=False,
                    error=check.error
                    or f"Codex hooks need review: {', '.join(check.untrusted)}",
                    kind=opts.kind,
                    error_code=CODEX_STARTUP_BLOCKED,
                )
            return _fall_back(
                runner, codex_fallback.as_fallback(opts, task, role), check, cwd
            )
    launched, screen = _start(runner, opts)
    if (
        opts.kind == "codex"
        and not opts.allow_host_fallback
        and _hook_dialog(screen, _PINNED_BLOCKERS)
    ):
        launched = LaunchResult(
            False,
            error=f"Codex startup blocked: {screen}",
            name=launched.name,
            error_code=CODEX_STARTUP_BLOCKED,
        )
    if (
        not opts.allow_host_fallback
        or opts.kind != "codex"
        or reopen is None
        or not _hook_dialog(screen)
    ):
        return _verified(launched, opts)
    return _replace_stuck_codex(runner, opts, launched, reopen, (task, role))


def start_leader(
    runner: Runner, opts: LaunchOptions, reopen: Reopen | None, role: str = "route"
) -> VerifiedLaunch:
    """Start a leader with quota selection for the oversee task and the given role."""
    return start_agent_verified(runner, opts, reopen, task="oversee", role=role)
