"""Dispatch overlap checks."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_stale,
    dispatch_worktree,
    prompts,
)
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.dispatch_stale import EntryCtx
    from agent_ops.dispatch_worker import DispatchOptions
    from agent_ops.dispatch_worktree import DispatchWorktree


def valid_path(name: str) -> bool:
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute():
        return False
    return (
        str(path) == name
        and ".." not in path.parts
        and ".git" not in path.parts
        and not any(c in name for c in "*?[]\\")
        and name.isprintable()
    )


def _claims_overlap(
    opts: DispatchOptions,
    row: JsonObject,
    wt: DispatchWorktree | None,
    shared: set[str],
    ctx: EntryCtx,
) -> bool:
    # A plan unit or shared brief is still a common goal, even for disjoint edits.
    if _plan_claimed(opts, row, wt):
        return True
    raw = row.get("write_paths")
    if not opts.write_paths or not is_list(raw) or not raw:
        return bool(shared)
    if _paths_overlap(opts.write_paths, raw):
        return True
    return _shared_base_changed(opts, row, wt=wt, shared=shared, ctx=ctx)


def _plan_claimed(
    opts: DispatchOptions, row: JsonObject, wt: DispatchWorktree | None
) -> bool:
    prior = row.get("plan_units")
    links = dispatch_worktree.plan_link_pairs(opts.plan, opts.unit)
    return any(
        (wt and link in wt.plan_links) or (is_list(prior) and list(link) in prior)
        for link in links
    )


def _paths_overlap(paths: Sequence[str], raw: list[object]) -> bool:
    for old in raw:
        if not isinstance(old, str) or not valid_path(old):
            return True
        if any(
            old == new or old.startswith(new + "/") or new.startswith(old + "/")
            for new in paths
        ):
            return True
    return False


def _shared_base_changed(
    opts: DispatchOptions,
    row: JsonObject,
    *,
    wt: DispatchWorktree | None,
    shared: set[str],
    ctx: EntryCtx,
) -> bool:
    if not shared:
        return False
    base = wt.base_commit if wt else row.get("base_commit")
    if not isinstance(base, str) or shared != {base}:
        return True
    # The sole common reference must be both workers' starting revision.
    _, repo, git, _, _ = ctx
    head = git(["-C", str(repo), "rev-parse", "--verify", opts.design_base or "HEAD"])
    return head.returncode != 0 or head.stdout.strip() != base


def check_entry(
    ident: str,
    row: JsonObject,
    worktree: tuple[DispatchWorktree | None, bool],
    ctx: EntryCtx,
    *,
    opts: DispatchOptions,
) -> tuple[str, bool]:
    wt, reported = worktree
    wanted, repo, git, remote, _probe = ctx
    task = prompts.dispatch_task(ident, row.get("task"))
    if task is None:
        return dispatch_stale.stale_or_error(ident, row, wt, ctx), False
    shared = (
        wanted.intersection(prompts.task_references(task, repo, git))
        if wanted
        else set[str]()
    )
    if not _claims_overlap(opts, row, wt, shared, ctx):
        return "", False
    if row.get("launching") is True:
        return f"Dispatch {ident} is still launching with an overlapping claim", False
    if wt is not None and not dispatch_stale.stale_or_error(
        ident, row, wt, ctx, wt_mode="landed" if reported else "advanced"
    ):
        return "", False
    local = (row.get("machine"), row.get("mode")) == ("local", "garden")
    if (
        not (wt or local or remote.get(ident) == "active")
        or row.get("agent_kind") == ""
    ):
        return dispatch_stale.stale_or_error(ident, row, wt, ctx), False
    return "", True
