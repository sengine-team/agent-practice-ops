"""Live-symlink root walking and merge-time ``verification-receipt verify`` checks."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.commands import receipts_enforced, verify_receipt
from agent_ops.merge_holds import Hold

if TYPE_CHECKING:
    import os
    from collections.abc import Sequence

    from agent_ops.commands import Runner

RECEIPT_MISSING = "receipt-missing"
_LIVE_PLACES = (
    ".config/omarchy/plugins",
    ".config/systemd/user",
    ".local/bin",
    ".claude/skills",
    ".agents/skills",
)
_EXCLUDED_CONFIG_DIRS = (Path("agent-practice-sprawl/portfolio-repos"),)


def _config_home() -> Path:
    return divisions.xdg_path("XDG_CONFIG_HOME", (".config",)).parent


def _excluded_paths() -> tuple[Path, ...]:
    config = _config_home()
    return tuple(config / rel for rel in _EXCLUDED_CONFIG_DIRS)


def _is_excluded(path: Path, excluded: Sequence[Path]) -> bool:
    return any(path.is_relative_to(item) for item in excluded)


def _repo_relative(target: Path, repo: os.stat_result) -> str | None:
    """``target`` relative to the repo if it lies inside it, matched by inode."""
    for parent in (target, *target.parents):
        if not parent.exists():
            continue
        found = parent.stat()
        if (found.st_dev, found.st_ino) == (repo.st_dev, repo.st_ino):
            return target.relative_to(parent).as_posix()
    return None


def _symlinks(root: Path) -> list[Path]:
    found = [root] if root.is_symlink() else []
    if root.is_dir():
        found.extend(p for p in root.rglob("*") if p.is_symlink())
    return found


def live_roots() -> tuple[Path, ...]:
    """Config and runtime symlink roots checked by the live-config backstop."""
    config = _config_home()
    home = Path.home()
    roots = [config]
    for place in _LIVE_PLACES:
        root = home / place
        # rglob does not descend into symlinked directories it encounters.
        if not root.is_relative_to(config) or any(
            parent.is_symlink()
            for parent in (root, *root.parents)
            if parent != config and parent.is_relative_to(config)
        ):
            roots.append(root)
    return tuple(roots)


def _resolve_target(link: Path) -> Path | None:
    try:
        return link.resolve()
    except (OSError, RuntimeError):
        return None


def live_config_targets(repo: Path, roots: Sequence[Path]) -> dict[str, str]:
    """Map each repo path a live symlink under ``roots`` points into to that link."""
    if not repo.is_dir():
        return {}
    identity = repo.stat()
    excluded = _excluded_paths()
    found: dict[str, str] = {}
    for link in (p for root in roots for p in _symlinks(root)):
        if _is_excluded(link, excluded):
            continue
        target = _resolve_target(link)
        rel = None if target is None else _repo_relative(target, identity)
        if rel is not None:
            found.setdefault(rel, str(link))
    return found


def _finish_failure(key: str, output: str) -> Hold | None:
    if receipts_enforced(divisions.config_path()):
        return Hold(
            RECEIPT_MISSING, key, RECEIPT_MISSING, "owner", 0.0, "receipt", output
        )
    summary = "; ".join(line.strip() for line in output.splitlines() if line.strip())
    print(f"warning: {RECEIPT_MISSING}: {summary}", file=sys.stderr)
    return None


def receipt_refusal(
    key: str, repo: str, diff: tuple[str, str], git: Runner
) -> Hold | None:
    """Verify receipts for ``diff`` (target, tip); warn in observe, refuse in enforce."""
    found = git(["-C", repo, "merge-base", diff[0], diff[1]])
    base = found.stdout.strip()
    if found.returncode != 0 or not base:
        return _finish_failure(
            key, found.stderr.strip() or "could not resolve merge base"
        )
    output = verify_receipt(Path(repo), diff[1], base)
    return _finish_failure(key, output) if output else None
