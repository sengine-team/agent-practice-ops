"""Startup-prompt classification and folder-trust confirmation for Herdr panes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import herdr_quota_text
from agent_ops.startup_prompts import has_unsafe_marker as has_unsafe_marker
from agent_ops.startup_prompts import is_agy_consent_prompt as is_agy_consent_prompt
from agent_ops.startup_prompts import is_agy_ready_or_banner as is_agy_ready_or_banner
from agent_ops.startup_prompts import is_folder_trust_prompt as is_folder_trust_prompt
from agent_ops.startup_prompts import is_hook_review_prompt as is_hook_review_prompt
from agent_ops.startup_prompts import trust_keys as trust_keys

if TYPE_CHECKING:
    from agent_ops.commands import CommandResult, Runner

AGY_CONSENT_ERROR = "agy_consent_required"
AGY_CONSENT_BLOCKER = (
    "Antigravity CLI (agy) is blocked on its first-run Google data-sharing / "
    "Terms of Service consent screen; owner choice is required (never auto-accepted)."
)
AGY_QUOTA_BLOCKER = "Antigravity quota limit reached"


def read_startup_pane(herdr: Runner, name: str) -> CommandResult:
    """Read visible pane text (avoids alternate-screen ``agent_not_idle`` failures)."""
    read = herdr(["agent", "read", name, "--source", "visible"])
    if read.returncode == 0:
        return read
    return herdr(
        ["agent", "read", name, "--source", "recent-unwrapped", "--lines", "40"]
    )


def agy_quota_modal(herdr: Runner, pane: str) -> bool:
    """Check for the quota menu under Antigravity's current composer."""
    read = herdr(["agent", "read", pane, "--source", "visible"])
    return read.returncode == 0 and herdr_quota_text.shows_agy_quota_modal(read.stdout)
