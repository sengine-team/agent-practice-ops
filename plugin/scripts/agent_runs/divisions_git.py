"""Read git remote origin URLs without spawning git."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_ORIGIN_HEADER_RE = re.compile(r'^\[\s*remote\s+"origin"\s*\]\s*$')
_SECTION_RE = re.compile(r"^\[.*\]\s*$")
_URL_RE = re.compile(r"^\s*url\s*=\s*(.+?)\s*$")


def _worktree_config(repo: Path, dot_git: Path) -> Path | None:
    text = dot_git.read_text(encoding="utf-8", errors="ignore").strip()
    if not text.startswith("gitdir:"):
        return None
    gitdir = (repo / text.split(":", 1)[1].strip()).resolve()
    common = gitdir / "commondir"
    if common.is_file():
        base = (gitdir / common.read_text(encoding="utf-8").strip()).resolve()
        cfg = base / "config"
        return cfg if cfg.is_file() else None
    cfg = gitdir / "config"
    return cfg if cfg.is_file() else None


def _git_config_path(repo: Path) -> Path | None:
    dot_git = repo / ".git"
    if dot_git.is_dir():
        cfg = dot_git / "config"
        return cfg if cfg.is_file() else None
    if dot_git.is_file():
        return _worktree_config(repo, dot_git)
    return None


def origin_url(repo: Path) -> str:
    """Read ``remote.origin.url`` from ``repo``'s git config without spawning git."""
    cfg = _git_config_path(repo)
    if cfg is None:
        return ""
    in_origin = False
    for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = line.strip()
        if _ORIGIN_HEADER_RE.match(stripped):
            in_origin = True
            continue
        if in_origin and _SECTION_RE.match(stripped):
            break
        if in_origin and (match := _URL_RE.match(line)):
            return match.group(1).strip()
    return ""
