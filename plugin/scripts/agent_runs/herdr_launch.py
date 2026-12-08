"""Shared Herdr agent startup and verified folder-trust approval."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_runs.host_perms import (
    DEFAULT_PERMISSIONS as DEFAULT_PERMISSIONS,
)
from agent_runs.host_perms import (
    PERMISSION_LEVELS as PERMISSION_LEVELS,
)
from agent_runs.host_perms import (
    PermSpec as PermSpec,
)
from agent_runs.host_perms import (
    as_perm_spec as as_perm_spec,
)
from agent_runs.host_perms import (
    permission_args as permission_args,
)
from agent_runs.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_runs.commands import CommandResult, Runner

AGENT_NOT_READY = "agent_not_ready"
DEFAULT_AGY_MODEL = "gemini-4-neon-high"
TRUST_WAIT_TIMEOUT_MS = "30000"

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


@dataclass(frozen=True)
class LaunchResult:
    """Outcome of starting an agent and handling any startup folder-trust prompt."""

    ready: bool
    waiting_on_prompt: bool = False
    trust_approved: bool = False
    error: str = ""
    name: str = ""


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


def _matches_trust(text: str, kind: str) -> bool:
    if kind == "agy":
        return (
            "do you trust the contents of this project?" in text
            and "yes, i trust this folder" in text
        )
    if kind == "claude":
        return (
            "do you trust the files in this folder?" in text
            or "quick safety check" in text
        ) and ("yes, i trust this folder" in text or "yes, proceed" in text)
    if kind == "codex":
        return "do you trust the contents of this directory?" in text and (
            "yes, continue" in text or "yes, i trust" in text
        )
    return kind == "grok" and (
        "trust this folder" in text or "trust this directory" in text
    )


def is_folder_trust_prompt(output: str, kind: str) -> bool:
    """True only when ``output`` shows a known folder-trust dialog for ``kind``."""
    text = " ".join(output.lower().split())
    return (
        bool(text)
        and not any(m in text for m in _UNSAFE_MARKERS)
        and _matches_trust(text, kind)
    )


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


def _approve_folder_trust(
    herdr: Runner, name: str, kind: str, renamed: str = ""
) -> LaunchResult:
    read = herdr(
        ["agent", "read", name, "--source", "recent-unwrapped", "--lines", "40"]
    )
    if read.returncode != 0 or not is_folder_trust_prompt(read.stdout, kind):
        return LaunchResult(ready=False, waiting_on_prompt=True, name=renamed)
    if herdr(["agent", "send-keys", name, "enter"]).returncode != 0:
        return LaunchResult(ready=False, waiting_on_prompt=True, name=renamed)
    waited = herdr(
        ["agent", "wait", name, "--until", "idle", "--timeout", TRUST_WAIT_TIMEOUT_MS]
    )
    ok = waited.returncode == 0
    return LaunchResult(
        ready=ok, waiting_on_prompt=not ok, trust_approved=True, name=renamed
    )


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
    if error_code(started) != AGENT_NOT_READY:
        detail = (
            started.stderr or started.stdout
        ).strip() or f"exit {started.returncode}"
        return LaunchResult(
            False,
            error=f"herdr agent start failed ({started.returncode}): {detail}",
            name=renamed,
        )
    if not opts.approve_trust:
        return LaunchResult(ready=False, waiting_on_prompt=True, name=renamed)
    return _approve_folder_trust(herdr, actual, opts.kind, renamed)


def prompt_agent(herdr: Runner, name: str, text: str) -> str:
    """Send ``text`` to ``name`` via ``herdr agent prompt``; empty on success."""
    sent = herdr(["agent", "prompt", name, text])
    if sent.returncode == 0:
        return ""
    detail = (sent.stderr or sent.stdout).strip()
    return f"herdr agent prompt failed ({sent.returncode}): {detail}"
