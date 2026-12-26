"""Settle Grok's visible startup screen before its first dispatch prompt."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import grok_screen
from agent_ops.herdr_trust import is_folder_trust_prompt, trust_keys

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.herdr_launch import LaunchOptions, LaunchResult


def await_composer(
    herdr: Runner, name: str, *, approve_trust: bool
) -> tuple[str, bool]:
    """Wait for an empty visible composer and approve one verified trust prompt."""
    approved = False
    for screen in grok_screen.visible_screens(herdr, name):
        box = grok_screen.composer(screen)
        if box is not None:
            if box.ready:
                return screen, approved
            continue
        viewport, sidebar_focused = grok_screen.right_viewport(screen)
        if grok_screen.has_unsafe_screen_marker(viewport):
            break
        if sidebar_focused or approved or not is_folder_trust_prompt(viewport, "grok"):
            continue
        if not approve_trust:
            break
        sent = herdr(["agent", "send-keys", name, *trust_keys(viewport)])
        if sent.returncode:
            break
        approved = True
    return "", approved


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
