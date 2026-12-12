"""Division definitions and Herdr workspace and agent names."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_AGENT_NAME_MAX = 32
TAB_LABEL_MAX = 10
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_TAB_SEP_RE = re.compile(r"[^a-z0-9]+")
_TAB_STRIP_RE = re.compile(
    r"^(?:agent-practice|agent-ops|fix|audit|update|add|check|"
    r"review|investigate|implement|refactor)-"
)


@dataclass(frozen=True)
class Division:
    """One standing division (a group of repos or a standalone repo)."""

    name: str
    short: str = ""
    description: str = ""
    parent: str | None = None
    cwd: Path | None = None
    repos: tuple[Path, ...] = ()
    repo_prefixes: tuple[str, ...] = ()
    repo_globs: tuple[str, ...] = ()
    remote_prefixes: tuple[str, ...] = ()
    kind: str | None = None
    standalone: bool = False
    remotes: tuple[str, ...] = ()
    workspace_prefix: str = ""

    @property
    def tag(self) -> str:
        """Stable division shorthand, falling back to ``name``."""
        return self.short or self.name

    @property
    def display_prefix(self) -> str:
        """Prefix shared by the leader and worker workspace labels."""
        return self.workspace_prefix or self.tag


def workspace_label(division: Division | str | None) -> str:
    """Return ``oversee`` for general staff, or ``<short>:ovr`` for a division."""
    if division is None:
        return "oversee"
    tag = division.display_prefix if isinstance(division, Division) else division
    return f"{tag}:ovr"


def leader_workspace_labels(division: Division) -> tuple[str, ...]:
    """Accept the current, pre-rename and legacy labels in that order."""
    return tuple(
        dict.fromkeys(
            (
                workspace_label(division),
                workspace_label(division.tag),
                f"ovr:{division.tag}",
            )
        )
    )


GENERAL_WORKER_LABEL = "oversee:ao"
GENERAL_WORKER_TAB_PREFIX = "ao:"


def worker_workspace_label(division: Division | str | None) -> str:
    """Return ``<short>:ao`` for a division, or ``ao`` when none."""
    raw = (
        division.display_prefix if isinstance(division, Division) else (division or "")
    )
    tag = raw.strip().lstrip("-")
    return f"{tag}:ao" if tag else "ao"


def worker_workspace_labels(division: Division) -> tuple[str, ...]:
    """Accept both current and pre-rename labels during a staged rename."""
    return tuple(
        dict.fromkeys(
            (worker_workspace_label(division), worker_workspace_label(division.tag))
        )
    )


def is_worker_workspace(label: str) -> bool:
    """True for ``<short>:ao`` and legacy ``ao`` / ``agent-ops:*`` / ``agent-runs:*``."""
    return (
        label == "ao"
        or label.endswith(":ao")
        or label.startswith(("agent-ops:", "agent-runs:"))
    )


def agent_name(division: Division | str | None) -> str:
    """Return the Herdr agent name for general staff or a division leader."""
    if division is None:
        return "oversee"
    tag = division.tag if isinstance(division, Division) else division
    slug = _SLUG_RE.sub("-", tag.lower()).strip("-") or "div"
    return f"ovr-{slug}"[:_AGENT_NAME_MAX]


def compact_tab_label(candidates: Sequence[str], prefix: str = "") -> str:
    """Return a concise ``<=10``-char Herdr tab/pane label with no trailing hyphen."""
    limit = TAB_LABEL_MAX - len(prefix)
    if limit <= 0:
        return prefix[:TAB_LABEL_MAX].rstrip("-") or "worker"
    slug = next(
        (
            s
            for raw in candidates
            if (s := _TAB_SEP_RE.sub("-", raw.lower()).strip("-"))
        ),
        "worker",
    )
    while len(slug) > limit:
        trimmed = _TAB_STRIP_RE.sub("", slug, count=1)
        if not trimmed or trimmed == slug:
            break
        slug = trimmed
    if len(slug) > limit:
        head = slug[:limit]
        cut = head.rfind("-")
        kept = head[:cut] if slug[limit] != "-" and cut >= max(1, limit - 2) else head
        slug = kept.rstrip("-") or head
    return f"{prefix}{slug}"
