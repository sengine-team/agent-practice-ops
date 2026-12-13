"""Shared Herdr agent startup and verified folder-trust approval."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops.herdr_panes import (
    agent_is_idle_ready,
    herdr_rows,
    is_int_pane,
    tab_label_map,
)
from agent_ops.herdr_panes import close_superseded_panes as close_superseded_panes
from agent_ops.herdr_panes import label_pane as label_pane
from agent_ops.herdr_panes import prune_stale_oversee_panes as prune_stale_oversee_panes
from agent_ops.herdr_trust import TRUST_WAIT_TIMEOUT_MS as TRUST_WAIT_TIMEOUT_MS
from agent_ops.herdr_trust import is_agy_ready_or_banner, read_startup_pane, trust_keys
from agent_ops.herdr_trust import is_folder_trust_prompt as is_folder_trust_prompt
from agent_ops.herdr_trust import is_hook_review_prompt as is_hook_review_prompt
from agent_ops.host_perms import DEFAULT_PERMISSIONS as DEFAULT_PERMISSIONS
from agent_ops.host_perms import PERMISSION_LEVELS as PERMISSION_LEVELS
from agent_ops.host_perms import PermSpec as PermSpec
from agent_ops.host_perms import as_perm_spec as as_perm_spec
from agent_ops.host_perms import permission_args as permission_args
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult, Runner

from agent_ops import divisions, divisions_match

AGENT_NOT_READY = "agent_not_ready"
AGENT_WAIT_TIMEOUT = "agent_wait_timeout"
DEFAULT_AGY_MODEL = "gemini-4-neon-high"


def worker_workspaces_for_repo(repo: Path) -> tuple[str, ...]:
    """Resolve ``repo`` to its preferred and pre-rename worker workspace labels."""
    div = divisions_match.resolve_division(repo, divisions.load_divisions())
    return divisions.worker_workspace_labels(div)


def workspace_tab_label(ws_label: str, suffix: str = "") -> str:
    """Return ``<ws_label>`` alone or ``<ws_label>-<suffix>`` when disambiguating."""
    return divisions.workspace_tab_label(ws_label, suffix)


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
        prefix.extend(["--model", DEFAULT_AGY_MODEL])
    prefix.extend(permission_args(kind, permissions, extra_args))
    return [*prefix, *extra_args]


_WAIT_READY = ("--until", "idle", "--until", "done", "--timeout", TRUST_WAIT_TIMEOUT_MS)


def _send_trust_and_wait(
    herdr: Runner, name: str, output: str, renamed: str
) -> LaunchResult:
    keys = trust_keys(output)
    if herdr(["agent", "send-keys", name, *keys]).returncode != 0:
        return LaunchResult(ready=False, waiting_on_prompt=True, name=renamed)
    waited = herdr(["agent", "wait", name, *_WAIT_READY])
    ok = waited.returncode == 0
    return LaunchResult(
        ready=ok, waiting_on_prompt=not ok, trust_approved=True, name=renamed
    )


def _settle_agy_banner(
    herdr: Runner, name: str, kind: str, renamed: str
) -> LaunchResult:
    if agent_is_idle_ready(herdr, name):
        return LaunchResult(ready=True, waiting_on_prompt=False, name=renamed)
    waited = herdr(["agent", "wait", name, *_WAIT_READY])
    if waited.returncode == 0:
        return LaunchResult(ready=True, waiting_on_prompt=False, name=renamed)
    recheck = read_startup_pane(herdr, name)
    if recheck.returncode == 0 and is_folder_trust_prompt(recheck.stdout, kind):
        return _send_trust_and_wait(herdr, name, recheck.stdout, renamed)
    return LaunchResult(ready=False, waiting_on_prompt=True, name=renamed)


def _approve_folder_trust(
    herdr: Runner, name: str, kind: str, renamed: str = ""
) -> LaunchResult:
    read = read_startup_pane(herdr, name)
    if read.returncode != 0:
        ready = kind == "agy" and agent_is_idle_ready(herdr, name)
        return LaunchResult(ready=ready, waiting_on_prompt=not ready, name=renamed)
    if is_folder_trust_prompt(read.stdout, kind):
        return _send_trust_and_wait(herdr, name, read.stdout, renamed)
    if is_agy_ready_or_banner(read.stdout, kind):
        return _settle_agy_banner(herdr, name, kind, renamed)
    return LaunchResult(ready=False, waiting_on_prompt=True, name=renamed)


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
        for r in herdr_rows(herdr, ["pane", "list"], "panes")
        if r.get("workspace_id") == ws_id
    ]
    tab_labels = tab_label_map(herdr, ws_id) if panes else {}
    return [
        str(pid)
        for row in panes
        if (pid := row.get("pane_id")) and not is_int_pane(row, tab_labels)
    ]


def prompt_agent(herdr: Runner, name: str, text: str) -> str:
    """Send ``text`` to ``name`` via ``herdr agent prompt``; empty on success."""
    sent = herdr(["agent", "prompt", name, text])
    if sent.returncode == 0:
        return ""
    detail = (sent.stderr or sent.stdout).strip()
    return f"herdr agent prompt failed ({sent.returncode}): {detail}"
