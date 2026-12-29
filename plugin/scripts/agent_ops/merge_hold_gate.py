"""Decide whether integration may merge: parse brief holds, check live config links."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, hook_change
from agent_ops.merge_holds import (
    Authority,
    Hold,
    HoldStoreError,
    add_hold,
    load_holds,
    new_hold,
    release_hold,
)
from agent_ops.merge_holds_cli import note_detail as note_detail
from agent_ops.merge_live_checks import live_config_targets, live_roots, receipt_refusal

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
    targets = live_config_targets(Path(repo), live_roots())
    changed = _changed(repo, diff, git) if targets else []
    touched = sorted(targets) if changed is None else live_paths(changed, targets)
    if not touched:
        return None
    links = sorted(
        {link for t, link in targets.items() if live_paths(touched, {t: link})}
    )
    detail = f"{', '.join(touched)} live through {', '.join(links)}"
    return new_hold(keys[0], LIVE_CONFIG, "owner", source="symlink", detail=detail)


def pipeline_hold(
    key: str, reason: str, state_dir: Path | None = None, *, release: bool = False
) -> None:
    if not release:
        _ = add_hold(new_hold(key, reason, "lead"), state_dir=state_dir)
        return
    for hold in load_holds(state_dir):
        ours = (key, reason, "lead", None)
        if (hold.key, hold.reason, hold.authority, hold.released) == ours:
            _ = release_hold(hold.id, {}, "pipeline landed", state_dir=state_dir)


type HoldScope = tuple[Sequence[str], str, tuple[str, str], str]


def refusal_for(
    scope: HoldScope, git: Runner, state_dir: Path | None = None
) -> Hold | None:
    """The open hold or derived receipt refusal for ``scope``."""
    keys, repo, diff, ignore_reason = scope
    try:
        for key in keys:
            sync_brief_holds(key, state_dir)
        holds = [h for h in load_holds(state_dir) if h.key in keys]
    except HoldStoreError as exc:
        return Hold(
            "store", ", ".join(keys), "unreadable", "owner", 0.0, "store", str(exc)
        )
    held = next(
        (
            h
            for h in holds
            if h.released is None and (h.reason, h.authority) != (ignore_reason, "lead")
        ),
        None,
    )
    if held is None and not any(h.reason == LIVE_CONFIG for h in holds):
        live = _live_hold(keys, repo, diff, git)
        held = None if live is None else add_hold(live, state_dir=state_dir)
    return (
        held
        or receipt_refusal(keys[0], repo, diff, git)
        or _hook_refusal(keys[0], (repo, diff), git, state_dir=state_dir)
    )


def _hook_refusal(
    key: str,
    where: tuple[str, tuple[str, str]],
    git: Runner,
    *,
    state_dir: Path | None,
) -> Hold | None:
    """A refusal no lead can release, checked again each time and never stored."""
    repo, diff = where
    why = hook_change.merge_refusal(git, (key, repo), diff, state_dir)
    if not why:
        return None
    return Hold("hook-change", key, "hook-change", "owner", 0.0, "hook-change", why)


def refusal(
    keys: Sequence[str],
    repo: str,
    diff: tuple[str, str],
    git: Runner,
    *,
    state_dir: Path | None = None,
) -> Hold | None:
    """The open hold or derived receipt refusal for merging ``diff`` (base, tip)."""
    return refusal_for((keys, repo, diff, ""), git, state_dir)
