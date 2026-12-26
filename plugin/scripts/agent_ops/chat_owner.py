"""The standing owner chat of each desk, opened as the desk's first tab."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import chat, divisions
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, PermFn


def owner_subject(division: str) -> str:
    """The standing owner chat subject for ``division`` (empty means oversee)."""
    return f"{division or 'oversee'}-owner-chat"


def default_subject(raw: str, brief_title: str, division: str) -> str:
    """Resolve subject from CLI arg, brief title, or ``division``'s owner chat."""
    return raw or brief_title or (owner_subject(division) if division else "")


def home_workspace(division: str, known: Mapping[str, divisions.Division]) -> str:
    """The desk workspace a chat bound to ``division`` opens in."""
    return divisions.workspace_label(known.get(division) if division else None)


def chat_workspace(explicit: str, division: str) -> str:
    """``explicit``, else the bound division's desk, else oversee."""
    return explicit or home_workspace(division, divisions.load_divisions())


def division_repos(
    division: str, known: Mapping[str, divisions.Division]
) -> tuple[Path, ...]:
    """Configured repos for ``division``, falling back to its ``cwd``."""
    entry = known.get(division)
    if entry is None:
        return ()
    return entry.repos or ((entry.cwd,) if entry.cwd else ())


def resolve_repos(
    repos: list[Path], division: str, known: Mapping[str, divisions.Division]
) -> list[Path]:
    """Return ``repos`` if non-empty, else the configured repos for ``division``."""
    if repos or not division:
        return repos
    return list(division_repos(division, known))


def ensure_owner_chat(
    division: str,
    workspace: str,
    opts: DispatchOptions,
    herdr: Runner,
    *,
    state_dir: Path | None = None,
) -> chat.Opened:
    """Adopt the division's live owner chat in ``workspace`` or open it there."""
    slug = owner_subject(division)
    old = next((s for s in chat.load_subjects(state_dir) if s.subject == slug), None)
    name = division or "oversee"
    base = old or chat.Subject(slug, f"{name} owner chat", created=time.time())
    repos = base.repos or tuple(
        str(p) for p in division_repos(division, divisions.load_divisions())
    )
    row = replace(base, division=name, repos=repos)
    return chat.open_chat(row, opts, herdr, state_dir=state_dir, workspace=workspace)


def owner_chat_hook(perm_fn: PermFn) -> Callable[[str], str]:
    """Open or adopt the owner chat of the oversee desk only."""

    def ensure(workspace: str) -> str:
        known = divisions.load_divisions()
        labels = {divisions.workspace_label(d): n for n, d in known.items()}
        division = labels.get(workspace, "")
        if division or workspace != divisions.workspace_label(None):
            return ""
        role = perm_fn("investigate", 1, None)
        opts = chat.DispatchOptions("", "", "investigate", permissions=role)
        got = ensure_owner_chat("", workspace, opts, make_runner("herdr"))
        return got.error

    return ensure
