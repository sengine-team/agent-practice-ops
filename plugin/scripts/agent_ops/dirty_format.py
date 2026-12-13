"""Formatting and receipt helpers for division dirty-checkout reports."""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING

from agent_ops import divisions

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.dirty_inspect import DirtyItem

HANDOFF_TITLE = "Garden: dirty checkouts"
_OVERSEE = divisions.OVERSEE_DIVISION
_SAMPLE_LIMIT = 3
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def summarize_status(porcelain: str) -> str:
    """Summarize ``git status --porcelain`` into concise counts and sample paths."""
    lines = [line for line in porcelain.splitlines() if line.strip()]
    if not lines:
        return "clean"
    untracked = sum(1 for line in lines if line.startswith("??"))
    tracked = len(lines) - untracked
    counts = [
        *(f"{tracked} tracked" for _ in (1,) if tracked),
        *(f"{untracked} untracked" for _ in (1,) if untracked),
    ]
    paths = [
        line[3:].strip().split(" -> ")[-1].strip() for line in lines[:_SAMPLE_LIMIT]
    ]
    extra = (
        f", +{len(lines) - _SAMPLE_LIMIT} more" if len(lines) > _SAMPLE_LIMIT else ""
    )
    sample = ", ".join(p for p in paths if p)
    return f"{', '.join(counts)}{f' ({sample}{extra})' if sample else ''}"


def dirty_receipt(division: str, cwds: Sequence[str]) -> str:
    """Build the stable receipt ``clean-dirty-<division>-<cwd-hash>``."""
    slug = _SLUG_RE.sub("-", division.strip()).strip("-") or _OVERSEE
    payload = "\n".join(sorted(set(cwds))).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:12]
    return f"clean-dirty-{slug}-{digest}"


def format_dirty_summary(
    items: Sequence[DirtyItem], *, scope: str = "worktrees"
) -> str:
    """Format a deterministic division summary listing every dirty or unmerged item."""
    ordered = sorted(items, key=lambda x: (x.division, x.repo, x.worktree, x.branch))
    dirty_n = sum(1 for item in ordered if item.status_summary != "clean")
    unmerged_n = sum(
        1
        for item in ordered
        if item.unmerged_commits is not None and item.unmerged_commits > 0
    )
    header = (
        f"{len(ordered)} {scope} kept ({dirty_n} dirty, {unmerged_n} with unmerged "
        "commits). Dispatch a `--mode garden` worker to commit, integrate, or discard:"
    )
    lines = [
        f"- [{x.division}] {x.repo} | {x.worktree} | branch={x.branch} | "
        f"status={x.status_summary} | diffstat={x.diffstat} | "
        f"unmerged={x.unmerged_commits if x.unmerged_commits is not None else 'unknown'}"
        for x in ordered
    ]
    return "\n".join([header, *lines])
