"""Keep main-only dispatches on this machine and check an offload host's way back."""

from __future__ import annotations

import re
import shlex
import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import paths, projects_root
from agent_ops.commands import make_runner
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner

_NEGATED_PUSH = re.compile(
    r"\b(?:do\s+not|don'?t|never|not|no|without)\b[^.;:!?\n]{0,40}?\bpush\w*",
    re.IGNORECASE,
)
_PUSH = re.compile(r"\bpush(?:es|ed|ing)?\b", re.IGNORECASE)
_ROOT_TOOLS = re.compile(r"\b(?:pkexec(?:-queued)?|sudo|polkit)\b", re.IGNORECASE)
_HOST_CONFIG = re.compile(
    r"host\.toml|~/\.config/|\$HOME/\.config/|(?<![\w.])/etc/|\bsystemctl\b",
    re.IGNORECASE,
)
_HANDOFF_ID = re.compile(r"\bh-\d{8}-\d{4}-[0-9a-f]{4}\b")
_MAIN_STATE = ("~/.local/state/agent-ops", "$HOME/.local/state/agent-ops")
_CHECKS = (
    (_PUSH, "pushes, which only this machine may do"),
    (_ROOT_TOOLS, "needs {} on this machine"),
    (_HOST_CONFIG, "touches host config ({})"),
    (_HANDOFF_ID, "reads handoff {}, kept on this machine"),
)


def main_only_reason(task: str, mode: str, roots: tuple[str, ...] | None = None) -> str:
    """Name why ``task`` must run on this machine, or return empty when it may leave.

    ``roots`` are this machine's checkout and state roots; omitted, they are the
    projects root and the Agent Ops state directory.
    """
    if mode == "release":
        return "release mode pushes from this machine"
    text = _NEGATED_PUSH.sub(" ", task)
    found_roots = state_roots() if roots is None else roots
    named = (r.rstrip("/") for r in (*_MAIN_STATE, *found_roots) if r.strip("/"))
    checks = (
        *_CHECKS,
        *(
            (
                re.compile(re.escape(r) + r"(?![\w-])"),
                f"names {r}, which exists only here",
            )
            for r in named
        ),
    )
    hit = next(((m, why) for rx, why in checks if (m := rx.search(text))), None)
    return "" if hit is None else f"the task {hit[1].format(hit[0].group(0))}"


def keep_local(machine: str, task: str, mode: str) -> str:
    """Place a main-only task on ``local``, whatever host was asked for."""
    if machine != "local" and main_only_reason(task, mode):
        return "local"
    return machine


def return_alias(name: str, path: Path) -> str:
    """Return ``return_ssh_host`` for the ``[[offload]]`` host ``name``, or empty."""
    try:
        raw: object = tomllib.loads(path.read_text(encoding="utf-8")).get("offload")
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return ""
    for row in (r for r in raw if _is_table(r)) if is_list(raw) else ():
        alias = row.get("return_ssh_host")
        if row.get("name") == name and isinstance(alias, str):
            return alias.strip()
    return ""


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def back_channel_error(
    name: str, ssh_host: str, alias: str, ssh: Runner | None = None
) -> str:
    """Refuse when the offload host holds no live SSH master back to ``alias``.

    ``ssh -O check`` only asks an existing master; it never authenticates, so it
    cannot trigger a security-key touch on the offload host.
    """
    if not alias:
        return ""
    run = make_runner("ssh", seconds=15.0) if ssh is None else ssh
    check = f"ssh -O check {shlex.quote(alias)}"
    done = run(("-o", "BatchMode=yes", "-o", "ConnectTimeout=5", ssh_host, check))
    if done.returncode == 0:
        return ""
    lines = done.stderr.strip().splitlines()
    detail = lines[-1] if lines else f"exit {done.returncode}"
    return (
        f"offload host {name!r} has no live SSH master back to {alias!r} ({detail}). "
        f"Start the keeper for {alias} on {name}, or dispatch with --machine local"
    )


def state_roots() -> tuple[str, ...]:
    """Return this machine's projects root and Agent Ops state root as text."""
    return (str(projects_root.projects_root()), str(paths.state_dir()))
