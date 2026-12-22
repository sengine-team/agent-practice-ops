"""Resolve Git checkout references and read origin URLs without spawning Git."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.projects_root import git_common_dir, main_checkout, projects_root

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.divisions import Division

_ORIGIN_HEADER_RE = re.compile(r'^\[\s*remote\s+"origin"\s*\]\s*$')
_SECTION_RE = re.compile(r"^\[.*\]\s*$")
_URL_RE = re.compile(r"^\s*url\s*=\s*(.+?)\s*$")


def _git_config_path(repo: Path) -> Path | None:
    common = git_common_dir(repo)
    cfg = common / "config" if common is not None else None
    return cfg if cfg is not None and cfg.is_file() else None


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


def enclosing_checkouts(repo: Path) -> tuple[Path, ...]:
    """List enclosing checkouts from nearest to farthest for a nested Git repo."""
    if not (repo / ".git").exists():
        return ()
    return tuple(parent for parent in repo.parents if (parent / ".git").exists())


def brief_repo(raw: str, loaded: Mapping[str, Division]) -> str:
    raw = raw.strip()
    if not raw:
        return raw
    if "/" in raw or raw in {".", ".."}:
        checkout = main_checkout(Path(raw))
        return str(checkout) if checkout else raw
    candidates = {
        repo for div in loaded.values() for repo in div.repos if repo.name == raw
    }
    candidates.add(projects_root() / raw)
    checkouts = {
        checkout for repo in candidates if (checkout := main_checkout(repo)) is not None
    }
    return str(checkouts.pop()) if len(checkouts) == 1 else raw
