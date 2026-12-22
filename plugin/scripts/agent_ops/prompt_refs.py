"""Extract dispatch task text and commit/brief references for overlap checks."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner

_REFERENCE = re.compile(
    r"(?<![\w-])(?:b-\d{8}-\d{4}-[0-9a-f]{4}|[0-9a-f]{4,64})(?![\w-])", re.IGNORECASE
)
_LEGACY_END = re.compile(
    r"\. (?=Work in isolated worktree |Before running heavy build, |Sidecar dir: |"
    r"Release worker: follow the release-and-deploy skill\.|When done or blocked, |"
    r"Whenever you need owner input, |Run checks in the foreground )"
)


def dispatch_task(ident: str, task: object) -> str | None:
    """Read the raw task, falling back to the task segment of a legacy dispatch prompt."""
    if isinstance(task, str):
        return task
    from agent_ops import prompts

    try:
        prompt = (prompts.prompts_dir() / f"dispatch-{ident}.md").read_text("utf-8")
    except (OSError, UnicodeError):
        return None
    header, sep, body = prompt.partition(". Task: ")
    ok = sep and header.startswith(("Dispatched `", "You are an interactive `"))
    return body[: end.start()] if ok and (end := _LEGACY_END.search(body)) else None


def task_references(task: str, repo: Path, git: Runner) -> set[str]:
    """Resolve object abbreviations in the repo while retaining explicit full IDs."""
    refs: set[str] = set()
    for token in set(_REFERENCE.findall(task.lower())):
        if token.startswith("b-"):
            refs.add(token)
            continue
        ref = f"{token}^{{commit}}"
        found = git(["-C", str(repo), "rev-parse", "--verify", "--quiet", ref])
        if found.returncode == 0 and found.stdout.startswith(token):
            refs.add(found.stdout.strip())
        elif len(token) in {40, 64}:
            refs.add(token)
    return refs
