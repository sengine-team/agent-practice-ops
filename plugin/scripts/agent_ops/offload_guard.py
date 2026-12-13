"""Keep main-only dispatches on this machine and check this machine's master to a host."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops import paths, projects_root
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from agent_ops.commands import Runner

PEER_SSH = "peer-ssh"
"""Rides this machine's existing SSH master to a peer; it never logs in."""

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


def master_error(name: str, ssh_host: str, ssh: Runner | None = None) -> str:
    """Refuse an offload host this machine holds no live SSH master to.

    ``peer-ssh HOST true`` only rides an existing master: with none it exits 255
    at once and never asks for a security-key touch. The brief relay and the
    branch fetch use the same master from this machine, so remote workers never
    need SSH back here.
    """
    run = make_runner(PEER_SSH, seconds=15.0) if ssh is None else ssh
    done = run((ssh_host, "true"))
    if done.returncode == 0:
        return ""
    lines = done.stderr.strip().splitlines()
    detail = lines[0] if lines else f"exit {done.returncode}"
    return (
        f"no live SSH master from this machine to offload host {name!r} ({detail}). "
        "Ask the owner to run `herdr-ssh-keeper once`, or dispatch with --machine local"
    )


def state_roots() -> tuple[str, ...]:
    """Return this machine's projects root and Agent Ops state root as text."""
    return (str(projects_root.projects_root()), str(paths.state_dir()))
