"""Shared Herdr agent startup and verified folder-trust approval."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops import herdr_panes as _panes
from agent_ops import herdr_startup as _startup
from agent_ops import herdr_trust as _trust
from agent_ops import host_perms as _perms
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner

close_superseded_panes = _panes.close_superseded_panes
label_pane = _panes.label_pane
prune_stale_oversee_panes = _panes.prune_stale_oversee_panes
AGY_CONSENT_BLOCKER = _trust.AGY_CONSENT_BLOCKER
AGY_CONSENT_ERROR = _trust.AGY_CONSENT_ERROR
is_agy_consent_prompt = _trust.is_agy_consent_prompt
is_folder_trust_prompt = _trust.is_folder_trust_prompt
is_hook_review_prompt = _trust.is_hook_review_prompt
repo_trust_dialog = _trust.repo_trust_dialog
is_trust_dialog = _trust.is_trust_dialog
REPO_TRUST_ERROR = _trust.REPO_TRUST_ERROR
DEFAULT_PERMISSIONS = _perms.DEFAULT_PERMISSIONS
PERMISSION_LEVELS = _perms.PERMISSION_LEVELS
PermSpec = _perms.PermSpec
as_perm_spec = _perms.as_perm_spec
workspace_tab_label = divisions.workspace_tab_label

AGENT_NOT_READY = "agent_not_ready"
AGENT_WAIT_TIMEOUT = "agent_wait_timeout"


def worker_workspaces_for_repo(repo: Path) -> tuple[str, ...]:
    """Resolve ``repo`` to its preferred and pre-rename worker workspace labels."""
    div = divisions_match.resolve_division(repo, divisions.load_divisions())
    return divisions.worker_workspace_labels(div)


def leader_for_repo(repo: Path) -> tuple[str, str | None]:
    """Resolve ``repo`` to ``(agent_name, division_name)``, defaulting to ``oversee``."""
    loaded = divisions.load_divisions()
    if not loaded:
        return "oversee", None
    div = divisions_match.resolve_division(repo, loaded)
    if div.standalone:
        return "oversee", None
    return divisions.agent_name(div), div.name


@dataclass(frozen=True)
class LaunchOptions:
    """Parameters for starting an interactive agent inside an existing Herdr pane."""

    name: str
    kind: str
    pane: str
    extra_args: tuple[str, ...] = ()
    approve_trust: bool = True
    use_default_agy_model: bool = False
    permissions: str | PermSpec = DEFAULT_PERMISSIONS
    allow_host_fallback: bool = field(default=True, kw_only=True)
    quota_hints: tuple[str, str] = field(default=("", ""), kw_only=True)


@dataclass(frozen=True)
class LaunchResult:
    """Outcome of starting an agent and handling any startup folder-trust prompt."""

    ready: bool
    waiting_on_prompt: bool = False
    trust_approved: bool = False
    error: str = ""
    name: str = ""
    error_code: str = field(default="", kw_only=True)


def error_code(done: CommandResult) -> str:
    """Extract ``error.code`` from a failed Herdr JSON reply, or empty."""
    for text in (done.stdout, done.stderr):
        raw = loads_object(text)
        error = raw.get("error") if raw is not None else None
        if isinstance(error, JsonObject):
            code = error.get("code")
            if isinstance(code, str) and code:
                return code
    return ""


def host_args(
    kind: str,
    extra_args: Sequence[str] = (),
    *,
    use_default_agy_model: bool = False,
    permissions: str | PermSpec = DEFAULT_PERMISSIONS,
) -> list[str]:
    """Build native CLI flags forwarded after ``--`` for ``kind``."""
    prefix: list[str] = []
    if kind == "codex" and "--no-daemon" not in extra_args:
        prefix.append("--no-daemon")
    elif kind == "agy" and use_default_agy_model and "--model" not in extra_args:
        prefix.extend(["--model", "gemini-4-neon-low"])
    prefix.extend(_perms.operator_args(kind, permissions, extra_args))
    prefix.extend(_perms.permission_args(kind, permissions, extra_args))
    return [*prefix, *extra_args]


def approve_trust_screen(
    herdr: Runner, name: str, output: str, renamed: str = ""
) -> LaunchResult:
    """Answer a verified trust dialog and wait for idle.

    Folder trust is approved. Repository trust only ever takes the default No.
    """
    if repo_trust_dialog(output):
        return _approve_folder_trust(herdr, name, "claude", renamed)
    ok, approved = _startup.send_trust_and_wait(herdr, name, output)
    return LaunchResult(ok, not ok, trust_approved=approved, name=renamed)


def _approve_folder_trust(
    herdr: Runner, name: str, kind: str, renamed: str = ""
) -> LaunchResult:
    outcome, ready, approved = _startup.settle_startup_screen(
        herdr, name, kind, lambda: _panes.agent_is_idle_ready(herdr, name)
    )
    if blocker := _trust.STARTUP_BLOCKERS.get(outcome):
        error, code = blocker
        return LaunchResult(False, error=error, name=renamed, error_code=code)
    return LaunchResult(ready, not ready, approved, name=renamed)


def start_agent(herdr: Runner, opts: LaunchOptions) -> LaunchResult:
    """Start ``opts.name`` in ``opts.pane`` and handle folder-trust prompts."""
    actual = opts.name
    cmd = ["agent", "start", actual, "--kind", opts.kind, "--pane", opts.pane]
    forwarded = host_args(
        opts.kind,
        opts.extra_args,
        use_default_agy_model=opts.use_default_agy_model,
        permissions=opts.permissions,
    )
    if forwarded:
        cmd.extend(["--", *forwarded])
    started = herdr(cmd)
    if started.returncode != 0 and error_code(started) == "agent_name_taken":
        actual = f"{opts.name[:27]}-{int(time.time()) % 10000:04d}"
        cmd[2] = actual
        started = herdr(cmd)
    renamed = actual if actual != opts.name else ""
    if started.returncode == 0:
        return LaunchResult(ready=True, name=renamed)
    if (code := error_code(started)) not in (AGENT_NOT_READY, AGENT_WAIT_TIMEOUT):
        detail = (started.stderr or started.stdout).strip()
        detail = detail or f"exit {started.returncode}"
        error = f"herdr agent start failed ({started.returncode}): {detail}"
        return LaunchResult(False, error=error, name=renamed, error_code=code)
    if not opts.approve_trust or opts.kind == "grok":
        return LaunchResult(ready=False, waiting_on_prompt=True, name=renamed)
    return _approve_folder_trust(herdr, actual, opts.kind, renamed)


def list_oversee_panes(herdr: Runner, ws_id: str) -> list[str]:
    """Return non-interactive pane IDs currently belonging to ``ws_id``."""
    panes = [
        r
        for r in _panes.herdr_rows(herdr, ["pane", "list"], "panes")
        if r.get("workspace_id") == ws_id
    ]
    tab_labels = _panes.tab_label_map(herdr, ws_id) if panes else {}
    return [
        str(pid)
        for row in panes
        if (pid := row.get("pane_id")) and not _panes.is_int_pane(row, tab_labels)
    ]


# Herdr's ``validate_agent_prompt`` returns these before it touches the pane.
_REFUSED_BEFORE_TYPING = frozenset(
    {
        "empty_agent_prompt",
        "agent_blocked",
        "agent_not_ready",
        "agent_not_found",
        "agent_target_ambiguous",
    }
)


def prompt_refused(error: str) -> bool:
    """Whether a ``prompt_agent`` error proves that nothing was typed."""
    if error.startswith("herdr agent prompt failed (127)"):
        return True
    reply = loads_object(error.partition("): ")[2])
    body = None if reply is None else reply.get("error")
    return isinstance(body, JsonObject) and body.get("code") in _REFUSED_BEFORE_TYPING


def prompt_agent(herdr: Runner, name: str, text: str) -> str:
    """Send ``text`` to ``name`` via ``herdr agent prompt``; empty on success."""
    sent = herdr(["agent", "prompt", name, text])
    if sent.returncode == 0:
        return ""
    detail = (sent.stderr or sent.stdout).strip()
    return f"herdr agent prompt failed ({sent.returncode}): {detail}"


def agy_startup_blocker(
    runner: Runner, pane: str, screen: str, kind: str
) -> tuple[str, str] | None:
    """Report the error code and message for an Antigravity startup blocker."""
    if kind != "agy":
        return None
    if _trust.agy_quota_modal(runner, pane):
        return "agy_quota_exhausted", _trust.AGY_QUOTA_BLOCKER
    if is_agy_consent_prompt(screen, kind):
        return AGY_CONSENT_ERROR, AGY_CONSENT_BLOCKER
    return None
