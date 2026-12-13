"""Formatting, receipts and read-only git access for dirty-checkout reports."""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING

from agent_ops import divisions

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.dirty_inspect import DirtyItem

HANDOFF_TITLE = "Garden: dirty checkouts"
STATUS_FAILED = "?? <git-status-failed>"
_READ_ONLY = ("--no-optional-locks", "-c", "color.ui=never")
_SAMPLE_LIMIT = 3
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def read_only(git: Runner) -> Runner:
    """Wrap ``git`` so inspection never takes optional index locks or adds color."""
    return lambda args: git([*_READ_ONLY, *args])


def summarize_status(porcelain: str) -> str:
    """Summarize ``git status --porcelain`` into concise counts and sample paths."""
    lines = [line for line in porcelain.splitlines() if line.strip()]
    if not lines:
        return "clean"
    new = sum(1 for line in lines if line.startswith("??"))
    kinds = ((len(lines) - new, "tracked"), (new, "untracked"))
    counts = ", ".join(f"{n} {kind}" for n, kind in kinds if n)
    head = lines[:_SAMPLE_LIMIT]
    sample = ", ".join(p for x in head if (p := x[3:].strip().split(" -> ")[-1]))
    extra = f", +{len(lines) - len(head)} more" if len(lines) > len(head) else ""
    return f"{counts} ({sample}{extra})" if sample else counts


def dirty_receipt(division: str, cwds: Sequence[str]) -> str:
    """Build the stable receipt ``clean-dirty-<division>-<cwd-hash>``."""
    slug = _SLUG_RE.sub("-", division.strip()).strip("-") or divisions.OVERSEE_DIVISION
    payload = "\n".join(sorted(set(cwds))).encode("utf-8")
    return f"clean-dirty-{slug}-{hashlib.sha256(payload).hexdigest()[:12]}"


def format_dirty_summary(
    items: Sequence[DirtyItem], *, scope: str = "worktrees"
) -> str:
    """Format a deterministic division summary listing every dirty or unmerged item."""
    ordered = sorted(items, key=lambda x: (x.division, x.repo, x.worktree, x.branch))
    dirty_n = sum(x.status_summary != "clean" for x in ordered)
    ahead_n = sum((x.unmerged_commits or 0) > 0 for x in ordered)
    header = (
        f"{len(ordered)} {scope} reported ({dirty_n} dirty, {ahead_n} with unmerged "
        "commits); files stay on disk. Dispatch a `--mode garden` worker to commit, "
        "integrate, or discard:"
    )
    lines = [
        f"- [{x.division}] {x.repo} | {x.worktree} | branch={x.branch} | "
        f"status={x.status_summary} | diffstat={x.diffstat} | unmerged="
        f"{'unknown' if x.unmerged_commits is None else x.unmerged_commits}"
        for x in ordered
    ]
    return "\n".join([header, *lines])
