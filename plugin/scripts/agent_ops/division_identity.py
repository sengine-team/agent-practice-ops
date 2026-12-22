"""Division definitions and Herdr workspace and agent names."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_AGENT_NAME_MAX = 32
_WORKER_STEM_MAX = 24
INTERACTIVE_PREFIX = "int:"
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_WORKER_AGENT_RE = re.compile(r"^ao-(.+)-[0-9a-f]{4}$")
_UNIT_AGENT_RE = re.compile(r"^ar-(?:[0-9a-f]{4}-)?(.+)$")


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
    excluded_repos: tuple[str, ...] = ()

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
    current = workspace_label(division)
    legacy = f"ovr:{division.tag}"
    return tuple(dict.fromkeys((current, workspace_label(division.tag), legacy)))


def desk_tag(label: str) -> str:
    """Return ``<short>`` for ``<short>:ovr`` or legacy ``ovr:<short>``, else empty."""
    if label.endswith(":ovr") and len(label) > 4:
        return label[:-4]
    if label.startswith("ovr:") and len(label) > 4:
        return label[4:]
    return ""


GENERAL_WORKER_LABEL = "oversee:ao"
URGENT_LOGIN_WORKSPACE = "URGENT-agent-login"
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
    current = worker_workspace_label(division)
    legacy = worker_workspace_label(division.tag)
    return (current,) if current == legacy else (current, legacy)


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


def normalize_slug(raw: str, *, fallback: str = "session") -> str:
    return _SLUG_RE.sub("-", raw.strip().lower()).strip("-_") or fallback


def worker_tab_slug(name: str, repo_name: str, mode: str) -> str:
    cleaned = normalize_slug(name.strip() or f"{mode}-{repo_name}", fallback="worker")
    return cleaned[:_WORKER_STEM_MAX].rstrip("-_") or "worker"


def workspace_tab_label(ws_label: str, suffix: str = "") -> str:
    clean = normalize_slug(suffix, fallback="") if suffix else ""
    return f"{ws_label}-{clean}" if clean else ws_label


def interactive_tab_label(ws_label: str, slug: str) -> str:
    return f"{ws_label}-int-{normalize_slug(slug, fallback='session')}"


def is_interactive_label(label: str) -> bool:
    return (
        label.startswith((INTERACTIVE_PREFIX, "oversee-int-", "chat-int-"))
        or ":ovr-int-" in label
        or (label.startswith("ovr:") and "-int-" in label)
    )


def interactive_slug_from_label(label: str) -> str:
    if label.startswith(INTERACTIVE_PREFIX):
        return normalize_slug(label.removeprefix(INTERACTIVE_PREFIX))
    if is_interactive_label(label) and "-int-" in label:
        return normalize_slug(label.split("-int-", 1)[1])
    return ""


def suffix_from_agent(agent_name: str) -> str:
    for pattern in (_WORKER_AGENT_RE, _UNIT_AGENT_RE):
        if match := pattern.match(agent_name):
            return normalize_slug(match.group(1), fallback="")
    return ""
