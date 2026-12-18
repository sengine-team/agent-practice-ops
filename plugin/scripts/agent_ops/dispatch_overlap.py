"""Guard dispatch launches with a build design check and an overlap check."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_context,
    dispatch_stale,
    dispatch_worktree,
    offload,
    prompts,
)
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse

    from agent_ops.commands import Runner
    from agent_ops.dispatch_stale import EntryCtx, Probe
    from agent_ops.dispatch_worker import DispatchOptions
    from agent_ops.dispatch_worktree import DispatchWorktree


def repo_root(repo: Path, git: Runner) -> Path:
    top = git(["-C", str(repo), "rev-parse", "--show-toplevel"])
    return Path(top.stdout.strip()).resolve() if top.returncode == 0 else repo


def _check_entry(
    ident: str,
    row: JsonObject,
    wt: DispatchWorktree | None,
    ctx: EntryCtx,
    *,
    reported: bool,
) -> tuple[str, bool]:
    wanted, repo, git, remote, _probe = ctx
    task = prompts.dispatch_task(ident, row.get("task"))
    if task is None:
        return dispatch_stale.stale_or_error(ident, row, wt, ctx), False
    if wanted.isdisjoint(prompts.task_references(task, repo, git)):
        return "", False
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


def overlap(
    opts: DispatchOptions,
    repo: Path,
    git: Runner,
    herdr: Runner | None = None,
    notes: list[str] | None = None,
) -> str:
    wanted = prompts.task_references(opts.task, repo, git)
    if not wanted and not opts.supersedes:
        return ""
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
    herdr_run = dispatch_worker.make_runner("herdr") if herdr is None else herdr
    probe: Probe = (herdr_run, {}, notes)
    ctx: EntryCtx = (wanted, repo, git, remote, probe)
    matches: list[str] = []
    for ident in sorted(launches.keys() | remote.keys() | wts.keys()):
        row, wt, reported = (
            launches.get(ident, JsonObject()),
            wts.get(ident),
            ident in done,
        )
        if dispatch_context.finished(row, wt, reported):
            continue
        err, hit = _check_entry(ident, row, wt, ctx, reported=reported)
        if err:
            return err
        if hit:
            matches.append(ident)
    if dispatch_stale.supersedes_ok(
        matches, opts.supersedes, launches.keys() | remote.keys() | wts.keys()
    ):
        return ""
    return f"Overlapping dispatch: {', '.join(matches) or 'none'}; --supersedes must name the sole overlap"


BUILD_SCOPES = ("existing-module-fix", "docs-only")
_BUILD_METADATA = (
    "--design <repo-relative .md> or --scope existing-module-fix|docs-only"
)


def add_build_flags(cmd: argparse.ArgumentParser) -> None:
    """Register the mutually exclusive build metadata options."""
    metadata = cmd.add_mutually_exclusive_group()
    _ = metadata.add_argument(
        "--design",
        metavar="REPO_RELATIVE_MD",
        help="build design or plan tracked at the target repository HEAD",
    )
    _ = metadata.add_argument(
        "--scope",
        choices=BUILD_SCOPES,
        help="build scope for a small existing-module fix or documentation-only change",
    )


def validate_build_metadata(
    opts: DispatchOptions, repo: Path, *, base: str = ""
) -> tuple[str, str]:
    """Return an error or the commit containing the checked design."""
    design, scope = opts.design, opts.scope
    if opts.mode != "build":
        return (
            "--design and --scope require build mode" if design or scope else ""
        ), ""
    if opts.legacy_build and not (design or scope):
        return "", ""
    if bool(design) == bool(scope):
        return f"build dispatch requires exactly one of {_BUILD_METADATA}", ""
    if scope:
        return ("", "") if scope in BUILD_SCOPES else (f"use {_BUILD_METADATA}", "")
    path = PurePosixPath(design)
    if (
        path.is_absolute()
        or path.suffix != ".md"
        or ".." in path.parts
        or "\0" in design
    ):
        return f"--design must name a repo-relative .md file: {design!r}", ""
    return _design_base(repo, str(path), base or "HEAD")


def _design_base(repo: Path, design: str, ref: str) -> tuple[str, str]:
    git = make_runner("git")
    base = git(["-C", str(repo), "rev-parse", "--verify", "-q", ref])
    commit = base.stdout.strip()
    if base.returncode != 0 or not commit:
        return "could not read the target build base for --design", ""
    listed = git(
        [
            "-C",
            str(repo),
            "ls-tree",
            "--full-tree",
            "--format=%(objectmode) %(objectsize)",
            commit,
            "--",
            f":(literal){design}",
        ]
    )
    mode, _, size = listed.stdout.strip().partition(" ")
    if (
        listed.returncode == 0
        and mode in {"100644", "100755"}
        and size.isdecimal()
        and int(size) > 0
    ):
        return "", commit
    return (
        f"--design {design!r} must be a nonempty regular Markdown file at the target build base",
        "",
    )
