"""``agent-ops hook-change``: stage hook files, show them for review, grant them."""

from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from agent_ops import briefs, divisions, hook_change
from agent_ops import hook_change_files as files
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree_store import load_worktrees, state_root
from agent_ops.hook_change_caller import in_pane
from agent_ops.hook_change_files import HookChangeError
from agent_ops.hook_change_judge import Change, change_for, judge
from agent_ops.hook_change_review import (
    check_review,
    launch,
    require_launched_for,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from agent_ops.commands import Runner

_OPTIONS = {
    "checker": files.CHECKER,
    "profile": files.PROFILE,
    "claude": files.CLAUDE,
    "codex": files.CODEX,
}
_TARGET = re.compile(
    r"(?P<dispatch>d-[\w-]+)@(?P<base>[0-9a-f]{40})\.\.(?P<tip>[0-9a-f]{40})"
)


class _Commands(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(commands: _Commands) -> None:
    """Register ``agent-ops hook-change``."""
    cmd = commands.add_parser("hook-change", help="reviewed changes to project hooks")
    sub = cmd.add_subparsers(dest="hook_cmd", required=True)
    stage_cmd = sub.add_parser("stage", help="commit hook files from scratch copies")
    for name, path in _OPTIONS.items():
        _ = stage_cmd.add_argument(f"--{name}", default="", help=f"new {path}")
    _ = stage_cmd.add_argument("--message", required=True)
    show_cmd = sub.add_parser("show", help="print the lines a review must quote")
    _ = show_cmd.add_argument("dispatch")
    review_cmd = sub.add_parser("review", help="the review dispatch's own verdict")
    _ = review_cmd.add_argument("dispatch", help="the build dispatch under review")
    verdict = review_cmd.add_mutually_exclusive_group(required=True)
    _ = verdict.add_argument(
        "--approve", action="store_const", const="approve", dest="verdict"
    )
    _ = verdict.add_argument(
        "--reject", action="store_const", const="reject", dest="verdict"
    )
    grant_cmd = sub.add_parser("grant", help="record a lead's grant for one commit")
    _ = grant_cmd.add_argument(
        "--target", required=True, help="<dispatch>@<base>..<tip>"
    )
    _ = grant_cmd.add_argument("--decision", required=True, metavar="BRIEF")
    _ = grant_cmd.add_argument("--expert", required=True, metavar="BRIEF")


def _git(git: Runner, *args: str) -> str:
    done = git(list(args))
    if done.returncode != 0:
        raise HookChangeError(
            f"git {' '.join(args[2:4])} failed: {done.stderr.strip()}"
        )
    return done.stdout.strip()


def _record(dispatch: str) -> tuple[str, str, str, tuple[str, ...]]:
    """Return the repo, worktree, branch and write paths of a build dispatch."""
    for rec in load_worktrees(state_root()):
        if rec.dispatch_id == dispatch:
            return rec.repo, rec.worktree, rec.branch, rec.write_paths
    raise HookChangeError(f"no build worktree is recorded for {dispatch or '(none)'}")


def _scratch(chosen: Mapping[str, str], worktree: Path) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for path, source in chosen.items():
        file = Path(source).resolve()
        if file.is_relative_to(worktree):
            raise HookChangeError(f"{source} must be a scratch copy outside the repo")
        found[path] = file.read_bytes()
    if not found:
        raise HookChangeError("name at least one new hook file")
    return found


def stage(chosen: Mapping[str, str], message: str, cwd: Path) -> str:
    """Commit exactly the scratch bytes on this dispatch's branch."""
    dispatch = os.environ.get("AGENT_OPS_DISPATCH_ID", "")
    repo, worktree, branch, write_paths = _record(dispatch)
    tree = Path(worktree).resolve()
    git = make_runner("git")
    at = ("-C", str(tree))
    if (
        cwd.resolve() != tree
        or _git(git, *at, "symbolic-ref", "--short", "HEAD") != branch
    ):
        raise HookChangeError("run this from the dispatch worktree, on its own branch")
    if not set(files.GRANTABLE) <= set(write_paths):
        raise HookChangeError("the dispatch was not started with --hook-change")
    _ = launch(dispatch, divisions.state_path(), repo, "build")
    contents = _scratch(chosen, tree)
    head = _git(git, *at, "rev-parse", "HEAD")
    _ = hook_change.check_scope(git, repo, head)
    with tempfile.TemporaryDirectory(prefix="hook-change-") as folder:
        index = make_runner("git", env={"GIT_INDEX_FILE": str(Path(folder) / "index")})
        _ = _git(index, *at, "read-tree", head)
        blobs: dict[str, str] = {}
        for number, (path, data) in enumerate(contents.items()):
            copy = Path(folder) / str(number)
            _ = copy.write_bytes(data)
            blob = _git(git, *at, "hash-object", "-w", "--no-filters", str(copy))
            blobs[path] = blob
            _ = _git(
                index,
                *at,
                "update-index",
                "--add",
                "--cacheinfo",
                f"100644,{blob},{path}",
            )
        made = _git(index, *at, "write-tree")
    tip = _git(git, *at, "commit-tree", made, "-p", head, "-m", message)
    # Every content rule is checked before the branch moves.
    weakens = judge(git, Change(repo, dispatch, head, tip), head)
    for path, blob in blobs.items():
        _restore_half_written(git, tree, path, blob)
    _ = _git(git, *at, "merge", "--ff-only", "--no-overwrite-ignore", tip)
    return "\n".join([f"staged {tip}", *weakens])


def _restore_half_written(git: Runner, tree: Path, path: str, blob: str) -> None:
    """Undo a crashed stage that wrote these exact bytes and never moved the branch."""
    at = ("-C", str(tree))
    if not _git(git, *at, "status", "--porcelain", "--", path):
        return
    if _git(git, *at, "hash-object", "--no-filters", path) != blob:
        raise HookChangeError(f"{path} has other uncommitted edits")
    if _git(git, *at, "ls-tree", "HEAD", "--", path):
        _ = _git(git, *at, "checkout", "HEAD", "--", path)
    else:
        _ = git([*at, "rm", "-q", "--cached", "--ignore-unmatch", "--", path])
        (tree / path).unlink()


def _current(git: Runner, dispatch: str) -> Change:
    from agent_ops.dispatch_worktree_target import integration_branch

    repo, _worktree, branch, _paths = _record(dispatch)
    target = f"refs/heads/{integration_branch(repo, git)}"
    return change_for(git, (dispatch, repo), (target, f"refs/heads/{branch}"))


def show(dispatch: str) -> str:
    git = make_runner("git")
    change = _current(git, dispatch)
    weakens = judge(git, change, change.base)
    return "\n".join(
        [
            f"repo: {change.repo}",
            f"review: git -C {change.repo} diff {change.base} {change.tip}",
            "decision brief lines:",
            change.grant_line,
            *weakens,
            "review dispatch task must contain:",
            f"hook-change-review:{change.tip}",
            "which then runs:",
            f"agent-ops hook-change review {dispatch} --approve (or --reject)",
        ]
    )


def review(dispatch: str, verdict: str, herdr: Runner) -> str:
    """File the review dispatch's own verdict, which no one else can file."""
    own = os.environ.get("AGENT_OPS_DISPATCH_ID", "")
    git = make_runner("git")
    change = _current(git, dispatch)
    state = divisions.state_path()
    record = launch(own, state, change.repo, "review")
    require_launched_for(record, change.tip)
    if not in_pane(herdr, str(record["pane"])):
        raise HookChangeError("this is not running in the pane of that review dispatch")
    division = hook_change.check_scope(git, change.repo, change.base)
    weakens = judge(git, change, change.base) if verdict == "approve" else []
    item = briefs.BriefInput(
        division,
        f"Hook change review: {verdict}",
        "\n".join([f"hook-change-review: {verdict} {change.tip}", *weakens]),
        "info",
        repo=change.repo,
        run_id=own,
        filed_by=own,
    )
    return f"filed {briefs.add_brief(item).id}"


def _require_lead(division: str, herdr: Runner) -> str:
    """Return the caller's pane, or refuse anyone but the division's leader."""
    if reason := divisions.require_orchestrator(os.environ):
        raise HookChangeError(reason)
    pane = os.environ.get("HERDR_PANE_ID", "")
    workspace = os.environ.get("HERDR_WORKSPACE_ID", "")
    owner = divisions.load_divisions()[division]
    if not (
        pane
        and workspace
        and divisions.pane_agent_name(divisions.live_agents(herdr), pane, workspace)
        == divisions.agent_name(owner)
        and in_pane(herdr, pane)
        and divisions.live_workspace_label(herdr, workspace)
        in divisions.leader_workspace_labels(owner)
    ):
        raise HookChangeError(f"only the {division} division lead records this grant")
    return pane


def grant(target: str, pair: tuple[str, str], herdr: Runner) -> str:
    """Check one grant as the merge will, then record it."""
    match = _TARGET.fullmatch(target)
    if match is None:
        raise HookChangeError("--target must be <dispatch>@<base>..<tip>, full IDs")
    git = make_runner("git")
    change = _current(git, match["dispatch"])
    if (change.base, change.tip) != (match["base"], match["tip"]):
        raise HookChangeError(f"the branch is now {change.grant_line}")
    division = hook_change.check_scope(git, change.repo, change.base)
    lead = _require_lead(division, herdr)
    weakens = judge(git, change, change.base)
    state = divisions.state_path()
    review = check_review(change, division, pair, weakens=weakens, state=state)
    if review.reviewer_pane == lead:
        raise HookChangeError("the expert is the lead")
    row: dict[str, object] = {
        "repo": change.repo,
        "division": division,
        "dispatch": change.dispatch,
        "base": change.base,
        "tip": change.tip,
        "decision": pair[0],
        "expert": pair[1],
        "reviewer": review.reviewer,
        "lead_pane": lead,
        "weakens": weakens,
        "granted_at": time.time(),
    }
    hook_change.record(row, change, state)
    return "\n".join([f"granted {change.grant_line}", *weakens])


def cmd_args(args: argparse.Namespace) -> int:
    """Run one ``hook-change`` subcommand."""
    values = cast("dict[str, str]", vars(args))
    try:
        if values["hook_cmd"] == "stage":
            chosen = {path: values[n] for n, path in _OPTIONS.items() if values[n]}
            text = stage(chosen, values["message"], Path.cwd())
        elif values["hook_cmd"] == "show":
            text = show(values["dispatch"])
        elif values["hook_cmd"] == "review":
            herdr = make_runner("herdr")
            text = review(values["dispatch"], values["verdict"], herdr)
        else:
            pair = values["decision"], values["expert"]
            text = grant(values["target"], pair, make_runner("herdr"))
    except (HookChangeError, OSError, ValueError) as exc:
        print(f"refused: {exc}")
        return 1
    print(text)
    return 0
