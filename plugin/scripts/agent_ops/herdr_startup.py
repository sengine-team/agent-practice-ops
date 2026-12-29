"""Startup-screen settling and trust confirmation I/O for Herdr panes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.herdr_trust import (
    is_agy_consent_prompt,
    is_agy_ready_or_banner,
    is_folder_trust_prompt,
    read_startup_pane,
    repo_trust_dialog,
    trust_keys,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner

TRUST_WAIT_TIMEOUT_MS = "30000"
_WAIT_READY = ("--until", "idle", "--until", "done", "--timeout", TRUST_WAIT_TIMEOUT_MS)


def send_trust_and_wait(herdr: Runner, name: str, output: str) -> tuple[bool, bool]:
    """Send trust keys and wait for idle; return ``(ready, trust_approved)``."""
    keys = trust_keys(output)
    if not keys or herdr(["agent", "send-keys", name, *keys]).returncode != 0:
        return False, False
    return herdr(["agent", "wait", name, *_WAIT_READY]).returncode == 0, True


def decline_repo_trust(herdr: Runner, name: str, output: str) -> bool:
    """Take the default No on the repository trust dialog and see it go away."""
    if repo_trust_dialog(output) != "no":
        return False
    if herdr(["agent", "send-keys", name, "enter"]).returncode != 0:
        return False
    if herdr(["agent", "wait", name, *_WAIT_READY]).returncode != 0:
        return False
    again = read_startup_pane(herdr, name)
    return again.returncode == 0 and not repo_trust_dialog(again.stdout)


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
    if kind == "claude" and repo_trust_dialog(read.stdout):
        ok = decline_repo_trust(herdr, name, read.stdout)
        return "wait" if ok else "repo-trust", ok, False
    if is_folder_trust_prompt(read.stdout, kind):
        ok, approved = send_trust_and_wait(herdr, name, read.stdout)
        return "wait", ok, approved
    if is_agy_ready_or_banner(read.stdout, kind):
        return _settle_banner(herdr, name, kind, idle_ready)
    return "wait", False, False
