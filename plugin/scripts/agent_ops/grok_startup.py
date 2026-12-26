"""Settle Grok's visible startup screen before its first dispatch prompt."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import grok_screen
from agent_ops.herdr_trust import is_folder_trust_prompt, trust_keys

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.herdr_launch import LaunchOptions, LaunchResult


_SIDEBAR_FOCUS_KEYS = ("esc", "tab")


@dataclass
class _StartupState:
    approve_trust: bool
    approved: bool = False
    focus_attempts: int = 0


def _try_unfocus_sidebar(herdr: Runner, name: str, state: _StartupState) -> bool:
    """Send the next sidebar-unfocus key if attempts remain; return whether to keep waiting."""
    if state.focus_attempts >= len(_SIDEBAR_FOCUS_KEYS):
        return True
    sent = herdr(
        ["agent", "send-keys", name, _SIDEBAR_FOCUS_KEYS[state.focus_attempts]]
    )
    if sent.returncode:
        return False
    state.focus_attempts += 1
    return True


def _handle_startup_screen(
    herdr: Runner, name: str, screen: str, state: _StartupState
) -> bool:
    """Handle a non-composer startup screen; return whether to keep waiting."""
    viewport, sidebar_focused = grok_screen.right_viewport(screen)
    if grok_screen.has_unsafe_screen_marker(viewport):
        return False
    if sidebar_focused:
        return _try_unfocus_sidebar(herdr, name, state)
    if state.approved or not is_folder_trust_prompt(viewport, "grok"):
        return True
    if not state.approve_trust:
        return False
    sent = herdr(["agent", "send-keys", name, *trust_keys(viewport)])
    if sent.returncode:
        return False
    state.approved = True
    return True


def await_composer(
    herdr: Runner, name: str, *, approve_trust: bool
) -> tuple[str, bool]:
    """Wait for an empty visible composer and approve one verified trust prompt."""
    state = _StartupState(approve_trust=approve_trust)
    for screen in grok_screen.visible_screens(herdr, name):
        box = grok_screen.composer(screen)
        if box is not None:
            if box.ready:
                return screen, state.approved
            continue
        if not _handle_startup_screen(herdr, name, screen, state):
            break
    return "", state.approved


def verify_startup(
    herdr: Runner, opts: LaunchOptions, launched: LaunchResult
) -> tuple[LaunchResult, str]:
    """Report Grok ready only after its composer appears in the launched pane."""
    screen, approved = await_composer(
        herdr, launched.name or opts.name, approve_trust=opts.approve_trust
    )
    return replace(
        launched,
        ready=bool(screen),
        waiting_on_prompt=not screen,
        trust_approved=approved,
    ), screen
