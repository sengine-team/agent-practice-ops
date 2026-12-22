"""Keep main-only dispatches on this machine and check this machine's master to a host."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops import paths, projects_root
from agent_ops.commands import PEER_SSH, make_runner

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
_RUN_LEDGER = re.compile(
    r"\.git/agent-ops/[^\s/]+/ledger\.jsonl\b"
    r"|\b(?:read|inspect|check|open)\s+(?:the\s+)?[`'\"]?ledger\.jsonl\b"
    r"|\brecurring garden finding\b[^\n]*\bledger\s*\(",
    re.IGNORECASE,
)
_HANDOFF_READ = re.compile(
    r"\b(?:(?:read|pick\s+up|inspect|load|show|fetch|ack(?:nowledge)?|deliver|mark)"
    r"\s+(?:(?:the|local|open)\s+)*(?:handoff(?::\s*|\s+))?"
    r"|(?:check|close|update|cancel|resume)\s+(?:(?:the|local|open)\s+)*handoff(?::\s*|\s+)"
    r"|handoff\s+(?:done|ack|deliver|show)\s+"
    r'(?:-[\w-]+(?:[=\s]+(?:"[^"]*"|\'[^\']*\'|[^\s-]\S*))?\s+)*'
    r"|handoffs/[\w./-]*?)"
    r"[`'\"]?(h-\d{8}-\d{4}-[0-9a-f]{4})\b",
    re.IGNORECASE,
)
_DISPATCH = re.compile(r"(?<![\w-])(?:dispatch[/-])?d-\d{8}-\d{4}-[0-9a-f]{4}\b")
_WORKTREES = re.compile(r"(?<![\w.])\.worktrees(?![\w-])")
_REF_TOKEN = re.compile(r"(?<![\w./-])[\w][\w./-]*[\w]")
_LOCAL_BRANCH = re.compile(
    r"(?<![\w./-])(?:dispatch|run)[/-](?:[dr]-[\d*]|\*)[\w./*-]*"
)
_HOST_PATH = re.compile(
    r"(?<![\w.~/:-])(?:~|\$HOME|/home|/mnt|/media|/run/media|/run/user|/tmp|/var/tmp"
    r"|/srv)(?:/[\w.-]*[\w-])+"
)
_LIVE = re.compile(
    r"\b(?:gui-sandbox|hyprctl|journalctl|notify-send|screenshots?"
    r"|herdr\s+(?:pane|tab|workspace|agent)s?"
    r"|live\s+(?:panes?|sessions?|runtime|services?|gui|desktop|checks?)"
    r"|running\s+(?:panes?|sessions?|services?|workers?))\b",
    re.IGNORECASE,
)
_INSTALL = re.compile(
    r"(?<![\w-])install\.sh\b|\bjust\s+(?:re)?install\b|\buv\s+tool\s+install\b"
    r"|\b(?:cargo|pipx)\s+install\b|\bnpm\s+(?:i|install)\s+(?:-g|--global)\b"
    r"|\b(?:pacman|yay|paru|makepkg)\b|\breinstall\w*|\blive\s+(?:re)?install\w*"
    r"|\binstall(?:s|ed|ing)?\s+(?:it\s+)?live\b",
    re.IGNORECASE,
)
type Job = tuple[str, str, Path | None]
"""A dispatch's ``(task, mode, repo)``, as placement weighs it."""
_MAIN_STATE = ("~/.local/state/agent-ops", "$HOME/.local/state/agent-ops")
_MAIN_CHECKS = (
    (_PUSH, "pushes, which only this machine may do"),
    (_ROOT_TOOLS, "needs {} on this machine"),
    (_HOST_CONFIG, "touches host config ({})"),
    (_RUN_LEDGER, "needs the run ledger on this machine"),
    (_HANDOFF_READ, "reads handoff {}, kept on this machine"),
)
_HOST_CHECKS = (
    (_DISPATCH, "names {}, a dispatch whose branch and worktree live only here"),
    (_WORKTREES, "names a {} checkout, which exists only here"),
    (_LOCAL_BRANCH, "names {}, a local branch or worktree that lives only here"),
    (_HOST_PATH, "names host-local path {}"),
    (_LIVE, "needs a live check ({}) on this machine"),
    (_INSTALL, "installs on this machine ({})"),
)
GARDEN_REASON = "garden mode cleans local checkouts"


def main_only_reason(
    task: str,
    mode: str,
    roots: tuple[str, ...] | None = None,
) -> str:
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
        *_MAIN_CHECKS,
        *(
            (
                re.compile(re.escape(r) + r"(?![\w-])"),
                f"names {r}, which exists only here",
            )
            for r in named
        ),
        *_HOST_CHECKS,
    )
    hit = next(((m, why) for rx, why in checks if (m := rx.search(text))), None)
    if hit is None:
        return ""
    match, why = hit
    picked: object = match.group(match.lastindex) if match.lastindex else None
    token = picked if isinstance(picked, str) else match.group(0)
    return f"the task {why.format(token)}"


def local_branch_reason(task: str, repo: Path, git: Runner | None = None) -> str:
    """Name a branch in ``task`` that no remote of ``repo`` carries, so no offload clone has."""
    run = make_runner("git", seconds=10.0) if git is None else git
    each = ("-C", str(repo), "for-each-ref")
    done = run([*each, "--format=%(refname:lstrip=2)", "refs/heads"])
    seen = run([*each, "--format=%(refname:lstrip=3)", "refs/remotes"])
    ok = done.returncode == seen.returncode == 0
    alone = set(done.stdout.split()) - set(seen.stdout.split()) if ok else set[str]()
    hit = next((t for t in _REF_TOKEN.findall(task) if t in alone), "")
    return f"the task names branch {hit}, which no remote carries" if hit else ""


def local_reason(machine: str, job: Job) -> str:
    """Name why ``job`` must stay here instead of ``machine``."""
    task, mode, repo = job
    if machine == "local":
        return ""
    if mode == "garden":
        return GARDEN_REASON
    if why := main_only_reason(task, mode):
        return why
    return local_branch_reason(task, repo) if repo else ""


def keep_local(machine: str, task: str, mode: str, repo: Path | None = None) -> str:
    """Place a main-only task on ``local``, whatever host the owner named."""
    return "local" if local_reason(machine, (task, mode, repo)) else machine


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
    return no_master_error(name, done.stderr, done.returncode)


def no_master_error(name: str, stderr: str, returncode: int) -> str:
    """Format the established no-master refusal from a failed peer command."""
    lines = stderr.strip().splitlines()
    detail = lines[0] if lines else f"exit {returncode}"
    return (
        f"no live SSH master from this machine to offload host {name!r} ({detail}). "
        "Ask the owner to run `herdr-ssh-keeper once`, or dispatch with --machine local"
    )


def state_roots() -> tuple[str, ...]:
    """Return this machine's projects and Agent Ops state roots, as named and resolved."""
    named = (projects_root.projects_root(), paths.state_dir())
    found = (*named, *(p.resolve() for p in named))
    return tuple(dict.fromkeys(str(p) for p in found))
