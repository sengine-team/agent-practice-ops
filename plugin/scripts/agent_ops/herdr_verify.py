"""Verify startup screens and handle Codex hook-trust fallbacks."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import codex_fallback, codex_hook_gate, grok_startup
from agent_ops import herdr_launch as _hl
from agent_ops.herdr_prompt import prompt_dispatch as prompt_dispatch
from agent_ops.herdr_trust import is_folder_trust_prompt, read_startup_pane
from agent_ops.worker_models import cli_model

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.codex_hook_gate import HookCheck
    from agent_ops.commands import Runner
    from agent_ops.herdr_launch import LaunchOptions

    Reopen = Callable[[str], tuple[str, str, object]]


@dataclass(frozen=True)
class VerifiedLaunch(_hl.LaunchResult):
    """Launch result with chosen host kind, fallback note, and replacement pane."""

    kind: str = ""
    fallback: str = ""
    workspace: str = ""
    pane: str = ""
    model: str | None = None


def _verified(
    launched: _hl.LaunchResult, opts: LaunchOptions, fallback: str = ""
) -> VerifiedLaunch:
    return VerifiedLaunch(
        launched.ready,
        launched.waiting_on_prompt,
        launched.trust_approved,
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
    """True when a started agent's visible screen is a hook-review, trust, or consent dialog."""
    text = _screen(herdr, name)
    return (
        _hook_dialog(text)
        or is_folder_trust_prompt(text, kind)
        or _hl.is_agy_consent_prompt(text, kind)
    )


def _verify_screen(
    runner: Runner, opts: LaunchOptions, launched: _hl.LaunchResult
) -> tuple[_hl.LaunchResult, str]:
    who = launched.name or opts.name
    text = _screen(runner, who)
    if (
        launched.ready
        and opts.approve_trust
        and is_folder_trust_prompt(text, opts.kind)
    ):
        launched = _hl.approve_trust_screen(runner, who, text, launched.name)
        text = _screen(runner, who)
    if _hl.is_agy_consent_prompt(text, opts.kind):
        return (
            _hl.LaunchResult(
                False,
                error=_hl.AGY_CONSENT_BLOCKER,
                name=launched.name,
                error_code=_hl.AGY_CONSENT_ERROR,
            ),
            text,
        )
    if launched.ready and (
        _hook_dialog(text) or is_folder_trust_prompt(text, opts.kind)
    ):
        return replace(launched, ready=False, waiting_on_prompt=True), text
    return launched, text


def _start(runner: Runner, opts: LaunchOptions) -> tuple[_hl.LaunchResult, str]:
    """Start the agent; return the result and its startup screen when it was read."""
    # Herdr can return the new pane while its shell startup hooks are still running.
    deadline = time.monotonic() + _BUSY_RETRY_SECONDS
    launched = _hl.start_agent(runner, opts)
    while launched.error_code == "agent_pane_busy":
        if time.monotonic() + _BUSY_RETRY_INTERVAL >= deadline:
            break
        time.sleep(_BUSY_RETRY_INTERVAL)
        if time.monotonic() >= deadline:
            break
        launched = _hl.start_agent(runner, opts)
    if launched.error:
        return launched, ""
    if opts.kind == "grok":
        return grok_startup.verify_startup(runner, opts, launched)
    if not launched.ready and opts.kind not in ("codex", "agy"):
        return launched, ""
    return _verify_screen(runner, opts, launched)


def _replace_stuck_codex(
    runner: Runner,
    opts: LaunchOptions,
    launched: _hl.LaunchResult,
    reopen: Reopen,
    task: tuple[str, str],
) -> VerifiedLaunch:
    if codex_fallback.pane_cwd(runner, opts.pane) is None:
        return _verified(launched, opts)
    check, cwd = codex_fallback.check_pane(runner, opts.pane)
    workspace, pane, _ = reopen(str(cwd))
    if not pane:
        return _verified(launched, opts)
    _hl.close_superseded_panes(runner, [opts.pane], pane)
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
    job: tuple[str, str, bool] = ("build", "", True),
) -> VerifiedLaunch:
    """Start ``opts.name``, retrying a busy pane, and report a stuck startup as waiting.

    A pinned Codex launch returns hook and quota blockers in ``error``. With fallback
    allowed, untrusted hooks select the highest-ranked other host for ``task``.
    ``reopen`` lets a late hook dialog use that fallback in a new pane.
    ``job`` is ``(task, role, check_hooks)``. ``check_hooks`` is false for a remote
    launch, whose folder is not on this machine.
    """
    task, role, check_hooks = job
    if opts.kind == "codex" and check_hooks:
        check, cwd = codex_fallback.check_pane(runner, opts.pane)
        if not check.ok:
            if not opts.allow_host_fallback:
                msg = (
                    check.error
                    or f"Codex hooks need review: {', '.join(check.untrusted)}"
                )
                return VerifiedLaunch(
                    False, error=msg, kind=opts.kind, error_code=CODEX_STARTUP_BLOCKED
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
        launched = _hl.LaunchResult(
            False,
            error=f"Codex startup blocked: {screen}",
            name=launched.name,
            error_code=CODEX_STARTUP_BLOCKED,
        )
    if (
        not check_hooks
        or not opts.allow_host_fallback
        or opts.kind != "codex"
        or reopen is None
        or not _hook_dialog(screen)
    ):
        return _verified(launched, opts)
    return _replace_stuck_codex(runner, opts, launched, reopen, (task, role))


def codex_ready(kind: str, cwd: str) -> bool:
    """False only for Codex when its hooks for ``cwd`` would stop it at review."""
    return kind != "codex" or codex_hook_gate.check_launch_hooks(Path(cwd)).ok


def start_leader(
    runner: Runner, opts: LaunchOptions, reopen: Reopen | None, role: str = "route"
) -> VerifiedLaunch:
    """Start a leader with quota selection for the oversee task and the given role."""
    return start_agent_verified(runner, opts, reopen, ("oversee", role, True))
