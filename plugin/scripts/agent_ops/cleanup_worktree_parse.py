"""Cleanup worktree parse."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WtMeta:
    """Metadata parsed from ``git worktree list --porcelain``."""

    path: Path
    branch: str
    is_primary: bool
    detached: bool
    locked: bool
    prunable: bool


def _parse_block(block: str, *, is_primary: bool) -> WtMeta | None:
    raw_path, branch = "", ""
    detached, locked, prunable = False, False, False
    for line in block.splitlines():
        if line.startswith("worktree "):
            raw_path = line.removeprefix("worktree ").strip()
        elif line.startswith("branch "):
            branch = line.removeprefix("branch ").strip().removeprefix("refs/heads/")
        elif line == "detached":
            detached = True
        elif line == "locked" or line.startswith("locked "):
            locked = True
        elif line == "prunable" or line.startswith("prunable "):
            prunable = True
    return (
        WtMeta(Path(raw_path).resolve(), branch, is_primary, detached, locked, prunable)
        if raw_path
        else None
    )


def parse_worktrees(output: str) -> tuple[WtMeta, ...]:
    blocks = [b for b in output.split("\n\n") if b.strip()]
    return tuple(
        m
        for idx, block in enumerate(blocks)
        if (m := _parse_block(block, is_primary=idx == 0)) is not None
    )
