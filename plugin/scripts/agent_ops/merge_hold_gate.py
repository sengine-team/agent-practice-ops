"""Decide whether integration may merge: parse brief holds, check live config links.

``refusal`` is what ``tick-dispatches`` and ``integrate`` call before a merge.
It stores a hold for each ``hold: <reason>`` line or sentence in a worker
brief for the key. ``hold: owner-review``, or any reason naming the owner,
needs the owner; other reasons need a lead. With no open hold it lists the
symlinks under the config home (``~/.config``) that point into the repo,
matched by inode, and opens an owner ``live-config`` hold when the diff
touches a path they expose. A released ``live-config`` hold covers later diffs.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions
from agent_ops.merge_holds import (
    Authority,
    Hold,
    HoldStoreError,
    add_hold,
    load_holds,
    new_hold,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from agent_ops.commands import Runner

LIVE_CONFIG = "live-config"
_HOLD_LINE = re.compile(
    r"(?:^|[.;]\s+)hold:[ \t]*([^\n.;]+)", re.IGNORECASE | re.MULTILINE
)
_NOT_HOLDS = frozenset({"", "none", "no", "n/a"})


def brief_hold_reasons(text: str) -> list[str]:
    """The reasons of every ``hold: <reason>`` line or sentence in ``text``."""
    found = (m[1].strip() for m in _HOLD_LINE.finditer(text))
    return [r for r in dict.fromkeys(found) if r.lower() not in _NOT_HOLDS]


def sync_brief_holds(key: str, state_dir: Path | None = None) -> None:
    """Store a hold for each ``hold:`` line in a worker brief filed for ``key``."""
    for brief in briefs.list_briefs(None, include_resolved=True, state_dir=state_dir):
        if brief.run_id != key or not brief.is_worker_result:
            continue
        for reason in brief_hold_reasons(f"{brief.title}\n{brief.summary}"):
            authority: Authority = "owner" if "owner" in reason.lower() else "lead"
            hold = new_hold(key, reason, authority, source=brief.id)
            _ = add_hold(hold, state_dir=state_dir)


def _repo_relative(target: Path, repo: os.stat_result) -> str | None:
    """``target`` relative to the repo if it lies inside it, matched by inode."""
    for parent in (target, *target.parents):
        if not parent.exists():
            continue
        found = parent.stat()
        if (found.st_dev, found.st_ino) == (repo.st_dev, repo.st_ino):
            return target.relative_to(parent).as_posix()
    return None


def live_config_targets(repo: Path, config_dir: Path) -> dict[str, str]:
    """Map each repo path a symlink under ``config_dir`` points into to that link."""
    if not repo.is_dir() or not config_dir.is_dir():
        return {}
    identity = repo.stat()
    found: dict[str, str] = {}
    for folder, dirs, files in os.walk(config_dir):
        for name in (*dirs, *files):
            link = Path(folder, name)
            target = link.resolve() if link.is_symlink() else None
            rel = None if target is None else _repo_relative(target, identity)
            if rel is not None:
                found.setdefault(rel, str(link))
    return found


def live_paths(changed: Iterable[str], targets: Mapping[str, str]) -> list[str]:
    """The changed paths that a live config symlink exposes."""
    return sorted(
        path
        for path in changed
        if any(t in {".", path} or path.startswith(f"{t}/") for t in targets)
    )


def _changed(repo: str, diff: tuple[str, str], git: Runner) -> list[str] | None:
    done = git(
        ["-C", repo, "diff", "--name-only", "--no-renames", "-z", "...".join(diff)]
    )
    if done.returncode != 0:
        return None
    return [name for name in done.stdout.split("\0") if name]


def _live_hold(
    keys: Sequence[str], repo: str, diff: tuple[str, str], git: Runner
) -> Hold | None:
    config = divisions.xdg_path("XDG_CONFIG_HOME", (".config",)).parent
    targets = live_config_targets(Path(repo), config)
    changed = _changed(repo, diff, git) if targets else []
    touched = sorted(targets) if changed is None else live_paths(changed, targets)
    if not touched:
        return None
    links = sorted(
        {link for t, link in targets.items() if live_paths(touched, {t: link})}
    )
    detail = f"{', '.join(touched)} live through {', '.join(links)}"
    return new_hold(keys[0], LIVE_CONFIG, "owner", source="symlink", detail=detail)


def refusal(
    keys: Sequence[str],
    repo: str,
    diff: tuple[str, str],
    git: Runner,
    *,
    state_dir: Path | None = None,
) -> Hold | None:
    """The open hold that refuses merging ``diff`` (base, tip) for ``keys``, or None.

    Parses worker briefs for each key first. Without an open hold, a diff
    touching a live config symlink target opens a ``live-config`` hold,
    unless one was already released for these keys. A diff Git cannot list
    counts as touching every target. An unreadable store refuses.
    """
    try:
        for key in keys:
            sync_brief_holds(key, state_dir)
        holds = [h for h in load_holds(state_dir) if h.key in keys]
    except HoldStoreError as exc:
        return Hold(
            "store", ", ".join(keys), "unreadable", "owner", 0.0, "store", str(exc)
        )
    held = next((h for h in holds if h.released is None), None)
    if held is not None or any(h.reason == LIVE_CONFIG for h in holds):
        return held
    live = _live_hold(keys, repo, diff, git)
    return None if live is None else add_hold(live, state_dir=state_dir)
