"""Shared Herdr agent startup and verified folder-trust approval."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_runs.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_runs.commands import CommandResult, Runner

AGENT_NOT_READY = "agent_not_ready"
DEFAULT_AGY_MODEL = "gemini-4-neon-high"
TRUST_WAIT_TIMEOUT_MS = "30000"
PERMISSION_LEVELS: tuple[str, ...] = ("prompt", "accept-edits", "auto", "bypass")
DEFAULT_PERMISSIONS = "bypass"

_EXPLICIT_PERM_FLAGS = frozenset(
    {
        "--dangerously-skip-permissions",
        "--permission-mode",
        "--mode",
        "--yolo",
        "--dangerously-bypass-approvals-and-sandbox",
        "--ask-for-approval",
        "-a",
        "--always-approve",
    }
)
_EXPLICIT_PERM_PREFIXES = ("--permission-mode=", "--mode=", "--ask-for-approval=")
_PERM_FLAGS: dict[tuple[str, str], tuple[str, ...]] = {
    ("agy", "accept-edits"): ("--mode", "accept-edits"),
    ("agy", "auto"): ("--mode", "auto"),
    ("agy", "bypass"): ("--dangerously-skip-permissions",),
    ("claude", "accept-edits"): ("--permission-mode", "acceptEdits"),
    ("claude", "auto"): ("--permission-mode", "auto"),
    ("claude", "bypass"): ("--dangerously-skip-permissions",),
    ("codex", "accept-edits"): (
        "--ask-for-approval",
        "on-request",
        "--sandbox",
        "workspace-write",
    ),
    ("codex", "auto"): ("--ask-for-approval", "never", "--sandbox", "workspace-write"),
    ("codex", "bypass"): ("--yolo",),
    ("grok", "accept-edits"): ("--permission-mode", "acceptEdits"),
    ("grok", "auto"): ("--permission-mode", "auto"),
    ("grok", "bypass"): ("--always-approve",),
}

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
    permissions: str = DEFAULT_PERMISSIONS


@dataclass(frozen=True)
class LaunchResult:
    """Outcome of starting an agent and handling any startup folder-trust prompt."""

    ready: bool
    waiting_on_prompt: bool = False
    trust_approved: bool = False
    error: str = ""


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
        asks = (
            "do you trust the files in this folder?" in text
            or "quick safety check" in text
        )
        return asks and ("yes, i trust this folder" in text or "yes, proceed" in text)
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
    if not text or any(marker in text for marker in _UNSAFE_MARKERS):
        return False
    return _matches_trust(text, kind)


def _has_explicit_perm(args: Sequence[str]) -> bool:
    return any(
        arg in _EXPLICIT_PERM_FLAGS or arg.startswith(_EXPLICIT_PERM_PREFIXES)
        for arg in args
    )


def permission_args(
    kind: str, permissions: str, extra_args: Sequence[str] = ()
) -> list[str]:
    """Native host CLI flags for ``permissions``, unless ``extra_args`` sets one."""
    if permissions == "prompt" or _has_explicit_perm(extra_args):
        return []
    return list(_PERM_FLAGS.get((kind, permissions), ()))


def host_args(
    kind: str,
    extra_args: Sequence[str] = (),
    *,
    use_default_agy_model: bool = False,
    permissions: str = DEFAULT_PERMISSIONS,
) -> list[str]:
    """Build native CLI flags forwarded after ``--`` for ``kind``."""
    prefix: list[str] = []
    if kind == "codex" and "--no-daemon" not in extra_args:
        prefix.append("--no-daemon")
    elif kind == "agy" and use_default_agy_model and "--model" not in extra_args:
        prefix.extend(["--model", DEFAULT_AGY_MODEL])
    prefix.extend(permission_args(kind, permissions, extra_args))
    return [*prefix, *extra_args]


def _approve_folder_trust(herdr: Runner, name: str, kind: str) -> LaunchResult:
    read = herdr(
        ["agent", "read", name, "--source", "recent-unwrapped", "--lines", "40"]
    )
    if read.returncode != 0 or not is_folder_trust_prompt(read.stdout, kind):
        return LaunchResult(ready=False, waiting_on_prompt=True)
    sent = herdr(["agent", "send-keys", name, "enter"])
    if sent.returncode != 0:
        return LaunchResult(ready=False, waiting_on_prompt=True)
    waited = herdr(
        ["agent", "wait", name, "--until", "idle", "--timeout", TRUST_WAIT_TIMEOUT_MS]
    )
    if waited.returncode == 0:
        return LaunchResult(ready=True, waiting_on_prompt=False, trust_approved=True)
    return LaunchResult(ready=False, waiting_on_prompt=True, trust_approved=True)


def start_agent(herdr: Runner, opts: LaunchOptions) -> LaunchResult:
    """Start ``opts.name`` in ``opts.pane`` and handle folder-trust prompts."""
    cmd = ["agent", "start", opts.name, "--kind", opts.kind, "--pane", opts.pane]
    forwarded = host_args(
        opts.kind,
        opts.extra_args,
        use_default_agy_model=opts.use_default_agy_model,
        permissions=opts.permissions,
    )
    if forwarded:
        cmd.extend(["--", *forwarded])
    started = herdr(cmd)
    if started.returncode == 0:
        return LaunchResult(ready=True)
    if error_code(started) != AGENT_NOT_READY:
        detail = (
            started.stderr or started.stdout
        ).strip() or f"exit {started.returncode}"
        return LaunchResult(
            ready=False,
            error=f"herdr agent start failed ({started.returncode}): {detail}",
        )
    if not opts.approve_trust:
        return LaunchResult(ready=False, waiting_on_prompt=True)
    return _approve_folder_trust(herdr, opts.name, opts.kind)


def prompt_agent(herdr: Runner, name: str, text: str) -> str:
    """Send ``text`` to ``name`` via ``herdr agent prompt``; empty on success."""
    sent = herdr(["agent", "prompt", name, text])
    if sent.returncode == 0:
        return ""
    detail = (sent.stderr or sent.stdout).strip()
    return f"herdr agent prompt failed ({sent.returncode}): {detail}"
