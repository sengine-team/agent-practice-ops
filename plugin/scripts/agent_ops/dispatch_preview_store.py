"""Dispatch preview store."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from agent_ops import (
    dispatch_overlap,
    dispatch_queue_rows,
    dispatch_worktree_store,
    divisions,
    projects_root,
)
from agent_ops.dispatch_worktree_plan import parse_plan_links, plan_link_pairs
from agent_ops.jsontypes import JsonObject, is_list


@dataclass(frozen=True)
class Scope:
    label: str
    repo: Path
    paths: tuple[str, ...]
    links: tuple[tuple[str, str], ...]


def root(repo: Path) -> Path:
    for folder in (repo, *repo.parents):
        if (folder / ".git").exists():
            return projects_root.main_checkout(folder) or folder
    return repo


def _stored_scope(row: JsonObject) -> Scope | None:
    status = row["status"]
    if status in ("failed", "merged", "reaped", "returned", "reverted"):
        return None
    if (
        status not in ("active", "conflict")
        or not isinstance(row.get("repo"), str)
        or not row["repo"]
    ):
        raise ValueError("unverified worktree record")
    raw = row.get("write_paths", [])
    paths = tuple(path for path in raw if isinstance(path, str)) if is_list(raw) else ()
    if (
        not is_list(raw)
        or len(paths) != len(raw)
        or not all(dispatch_overlap.valid_path(path) for path in paths)
    ):
        paths = ()
    return Scope(
        f"{status} {row['dispatch_id']}",
        root(Path(str(row["repo"])).resolve()),
        paths,
        parse_plan_links(row.get("plan_links")),
    )


def stored(claimed: list[Scope]) -> None:
    store = dispatch_worktree_store.state_root() / "dispatch-worktrees.json"
    try:
        records: object = json.loads(
            store.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
        )
    except FileNotFoundError:
        records = []
    if not is_list(records):
        raise ValueError("invalid worktree registry")
    for row in records:
        if not isinstance(row, JsonObject):
            raise ValueError("invalid worktree record")
        if scope := _stored_scope(row):
            claimed.append(scope)
    queue, _ = dispatch_queue_rows.parse(divisions.state_path() / "dispatch-queue.json")
    claimed.extend(
        Scope(
            f"queued {item.id}",
            root(Path(item.repo).resolve()),
            item.write_paths
            if all(dispatch_overlap.valid_path(name) for name in item.write_paths)
            else (),
            plan_link_pairs(item.plan, item.unit),
        )
        for item in queue
        if item.mode == "build"
    )
