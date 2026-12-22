"""Dispatch overlap inventory."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_context,
    dispatch_stale,
    dispatch_worktree,
    offload,
    prompts,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_stale import EntryCtx, Probe
    from agent_ops.dispatch_worker import DispatchOptions
    from agent_ops.dispatch_worktree import DispatchWorktree

from agent_ops.dispatch_overlap_checks import check_entry as _check_entry


@dataclass(frozen=True)
class _DispatchState:
    launches: dict[str, JsonObject]
    remote: dict[str, str]
    worktrees: dict[str, DispatchWorktree]
    reported: set[str]

    @property
    def known(self) -> set[str]:
        return self.launches.keys() | self.remote.keys() | self.worktrees.keys()


def repo_root(repo: Path, git: Runner) -> Path:
    top = git(["-C", str(repo), "rev-parse", "--show-toplevel"])
    return Path(top.stdout.strip()).resolve() if top.returncode == 0 else repo


def overlap(
    opts: DispatchOptions,
    repo: Path,
    git: Runner,
    herdr: Runner | None = None,
    notes: list[str] | None = None,
) -> str:
    wanted = prompts.task_references(opts.task, repo, git)
    if not (wanted or opts.supersedes or opts.write_paths or opts.plan):
        return ""
    state = _dispatch_state(repo, git)
    ctx: EntryCtx = (wanted, repo, git, state.remote, _make_probe(herdr, notes))
    matches, error = _overlapping_ids(opts, state, ctx)
    if error:
        return error
    if dispatch_stale.supersedes_ok(matches, opts.supersedes, state.known):
        return ""
    return f"Overlapping dispatch: {', '.join(matches) or 'none'}; --supersedes must name every overlap"


def _dispatch_state(repo: Path, git: Runner) -> _DispatchState:
    from agent_ops import dispatch_worker

    launches = dispatch_worker.launches(repo, git)
    remote = offload.return_statuses(repo)
    wts = {
        w.dispatch_id: w
        for w in dispatch_worktree.load_worktrees()
        if w.repo == str(repo)
    }
    done = {
        b.run_id
        for b in dispatch_worktree.worker_reports(None)
        if b.severity in {"info", "blocker"}
    }
    return _DispatchState(launches, remote, wts, done)


def _make_probe(herdr: Runner | None, notes: list[str] | None) -> Probe:
    from agent_ops import dispatch_worker

    herdr_run = dispatch_worker.make_runner("herdr") if herdr is None else herdr
    return herdr_run, {False: {}, True: {}}, notes


def _overlapping_ids(
    opts: DispatchOptions,
    state: _DispatchState,
    ctx: EntryCtx,
) -> tuple[list[str], str]:
    matches: list[str] = []
    for ident in sorted(state.known):
        row = state.launches.get(ident, JsonObject())
        wt = state.worktrees.get(ident)
        reported = ident in state.reported
        bound = wt is not None or ident in state.remote
        if dispatch_stale.finished(row, wt, reported) or (
            row.get("launching") is not True
            and dispatch_context.provisional_local(ident, row, bound=bound)
        ):
            continue
        err, hit = _check_entry(ident, row, (wt, reported), ctx, opts=opts)
        if err:
            return [], err
        if hit:
            matches.append(ident)
    return matches, ""
