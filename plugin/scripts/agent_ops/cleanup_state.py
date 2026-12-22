from __future__ import annotations

import shutil
import time
from typing import TYPE_CHECKING

from agent_ops.cleanup_events import StateCleanup, prune_events
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

from agent_ops.cleanup_protection import DispatchSnapshot as DispatchSnapshot
from agent_ops.cleanup_protection import cleanup_state_dir as cleanup_state_dir
from agent_ops.cleanup_protection import (
    protected_dispatch_ids as protected_dispatch_ids,
)

_LIVE = frozenset({"running", "paused", "draining", "wrapping-up"})


def _old(path: Path, cutoff: float) -> bool:
    try:
        return path.stat().st_mtime < cutoff
    except OSError:
        return False


def run_is_live(folder: Path) -> bool:
    """True when ``folder/run.json`` is missing, unreadable, or still active."""
    try:
        raw = loads_object((folder / "run.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return True
    status = raw.get("status") if raw is not None else None
    return not isinstance(status, str) or status in _LIVE


def _keep_prompt(path: Path) -> bool:
    return path.name.startswith("handoff-") and path.suffix == ".md"


def _keep_dispatch(path: Path, keep_ids: frozenset[str] | None) -> bool:
    if keep_ids is None:
        return True
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return True
    dispatch_id = None if raw is None else raw.get("dispatch_id")
    return raw is None or (isinstance(dispatch_id, str) and dispatch_id in keep_ids)


def _drop(path: Path, *, tree: bool = False) -> bool:
    try:
        shutil.rmtree(path) if tree else path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _prune(
    items: Iterable[Path],
    cutoff: float,
    *,
    apply: bool,
    keep: Callable[[Path], bool],
    drop: Callable[[Path], bool] = _drop,
) -> StateCleanup:
    removed = 0
    for path in items:
        if keep(path) or not _old(path, cutoff):
            continue
        if apply and not drop(path):
            continue
        removed += 1
    return StateCleanup(removed)


def _dir_items(state_dir: Path, name: str) -> list[Path]:
    folder = state_dir / name
    return sorted(folder.iterdir()) if folder.is_dir() else []


def prune_state(state_dir: Path, retention_days: float, *, apply: bool) -> StateCleanup:
    cutoff = time.time() - max(0.0, retention_days) * 86400.0
    keep_ids = protected_dispatch_ids(state_dir)
    garden = state_dir / "garden"
    garden_files = (
        sorted([*garden.glob("*.md"), *garden.glob("divisions/*.md")])
        if garden.is_dir()
        else []
    )
    parts = (
        prune_events(state_dir / "events.jsonl", cutoff, apply=apply),
        _prune(
            sorted((state_dir / "dispatches").iterdir())
            if (state_dir / "dispatches").is_dir()
            else [],
            cutoff,
            apply=apply,
            keep=lambda path: (
                not path.is_file()
                or path.is_symlink()
                or _keep_dispatch(path, keep_ids)
            ),
        ),
        _prune(
            sorted((state_dir / "runs").iterdir())
            if (state_dir / "runs").is_dir()
            else [],
            cutoff,
            apply=apply,
            keep=lambda path: (
                (not path.is_dir()) or path.is_symlink() or run_is_live(path)
            ),
            drop=lambda path: _drop(path, tree=True),
        ),
        _prune(
            [*_dir_items(state_dir, "prompts"), *_dir_items(state_dir, "plugin-scope")],
            cutoff,
            apply=apply,
            keep=lambda path: (
                not path.is_file() or path.is_symlink() or _keep_prompt(path)
            ),
        ),
        _prune(
            garden_files,
            cutoff,
            apply=apply,
            keep=lambda path: path.name == "latest.md",
        ),
    )
    return StateCleanup(sum(part.removed for part in parts))
