"""Record and resolve commit-to-unit links."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.divisions import make_id
from agent_ops.jsontypes import is_list
from agent_ops.verification_link_git import (
    common_dir,
    patch_id,
    resolve_commit,
    resolve_link,
)
from agent_ops.verification_link_store import (
    RECORD_PREFIX,
    Link,
    active_links,
    append_row,
    dispatch_records,
    evidence_rows,
    read_rows,
    retract_link,
    retracted_ids,
)
from agent_ops.verification_patch import has_own_work, is_ancestor

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "Link",
    "LinkDraft",
    "active_links",
    "add_links",
    "merged_record_links",
    "resolve_link",
    "retract_link",
]


@dataclass(frozen=True)
class LinkDraft:
    repo: Path
    commits: tuple[str, ...]
    plan: str
    unit: str
    dispatch: str
    recorded_by: str


def add_links(draft: LinkDraft, *, now: float | None = None) -> tuple[Link, ...]:
    if not draft.commits:
        raise ValueError("need at least one commit")
    _ = read_rows()
    _ = active_links()
    root = draft.repo.resolve()
    moment = time.time() if now is None else now
    prepared: list[Link] = []
    for raw in draft.commits:
        sha = resolve_commit(root, raw)
        prepared.append(
            Link(
                make_id("l", moment),
                str(root),
                sha,
                patch_id(root, sha),
                draft.plan,
                draft.unit,
                draft.dispatch,
                draft.recorded_by,
                moment,
            )
        )
    for link in prepared:
        append_row(
            {
                "id": link.id,
                "repo": link.repo,
                "commit": link.commit,
                "patch_id": link.patch_id,
                "plan": link.plan,
                "unit": link.unit,
                "dispatch": link.dispatch,
                "recorded_by": link.recorded_by,
                "time": link.time,
            }
        )
    return tuple(prepared)


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _claimed_units(row: Mapping[str, object], plan: str) -> list[str]:
    pairs = row.get("plan_links")
    if not is_list(pairs):
        return []
    return [
        pair[1]
        for pair in pairs
        if is_list(pair)
        and len(pair) == 2
        and pair[0] == plan
        and isinstance(pair[1], str)
    ]


def _verified_candidates(repo: Path, dispatch: str) -> list[str]:
    """Passed evidence candidates that are more than synced target, newest first."""
    found = [
        _text(event, "candidate")
        for event in evidence_rows()
        if event.get("run_id") == dispatch
        and event.get("passed") is True
        and has_own_work(repo, _text(event, "candidate"), _text(event, "target"))
    ]
    return found[::-1]


def _landed_work(repo: Path, row: Mapping[str, object], target: str) -> str:
    """The dispatch's own commit inside ``target``: recorded landing, else verified."""
    base = _text(row, "base_commit")
    landed = _text(row, "landed_commit")
    tried = (
        [landed] if landed else _verified_candidates(repo, _text(row, "dispatch_id"))
    )
    for name in tried:
        try:
            commit = resolve_commit(repo, name)
        except ValueError:
            continue
        # A commit already in the base holds none of the dispatch's work.
        if (
            base
            and is_ancestor(repo, commit, target)
            and not is_ancestor(repo, commit, base)
        ):
            return commit
    return ""


def _merged_and_kept(row: Mapping[str, object], retracted: set[str]) -> bool:
    link_id = f"{RECORD_PREFIX}{_text(row, 'dispatch_id')}"
    return row.get("status") == "merged" and link_id not in retracted


def merged_record_links(repo: Path, plan: str, target: str) -> tuple[Link, ...]:
    """Links implied by merged dispatch records that claimed this plan's units.

    Any ledger row for the same unit and dispatch wins, retracted ones included.
    """
    home = common_dir(repo)
    retracted = retracted_ids()
    ledgered = {
        (_text(row, "unit"), _text(row, "dispatch"))
        for row in read_rows()
        if _text(row, "plan") == plan
    }
    found: list[Link] = []
    for row in dispatch_records():
        dispatch, stored = _text(row, "dispatch_id"), _text(row, "repo")
        units = [u for u in _claimed_units(row, plan) if (u, dispatch) not in ledgered]
        named = bool(dispatch and stored and units)
        live = _merged_and_kept(row, retracted)
        if not (named and live) or common_dir(Path(stored)) != home:
            continue
        if not (commit := _landed_work(repo, row, target)):
            continue
        found.extend(
            Link(
                f"{RECORD_PREFIX}{dispatch}",
                stored,
                commit,
                "",
                plan,
                unit,
                dispatch,
                "dispatch-record",
                0.0,
            )
            for unit in units
        )
    return tuple(found)
