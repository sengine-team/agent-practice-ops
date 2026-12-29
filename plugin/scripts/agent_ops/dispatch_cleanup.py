"""``agent-ops dispatch-cleanup``: remove one untouched dispatch worktree safely.

This is the worktree-removal carve-out in ``oversee/SKILL.md``: a clean
worktree whose HEAD is still its base commit, with no live agent and no live
process inside it, goes away with its branch, idle panes and record, without
``--force``. Every check reuses an existing cleanup function.
"""

from __future__ import annotations

import json
import os
import re
import sys
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    cleanup_git,
    cleanup_prune,
    dispatch_context,
    dispatch_worktree_store,
    guards_base,
    merge_holds,
)
from agent_ops import dispatch_cleanup_checks as checks
from agent_ops.commands import make_runner
from agent_ops.dispatch_overlap import repo_root
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from agent_ops.dispatch_worktree_store import DispatchWorktree

from agent_ops.dispatch_retire_cli import cmd_retire as cmd_retire

type ArchiveEvidence = Callable[[str, Mapping[str, object], Path, Path, str], str]
type RemoteStatuses = Callable[[Path], Mapping[str, str]]

GUARD = "dispatch-cleanup"


@dataclass
class Report:
    dispatch_id: str
    applied: bool
    head: str = ""
    panes: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)


def _check_pre_delete(
    rec: DispatchWorktree, head: str, tools: checks.Tools, state: Path
) -> str:
    """Refuse an unsafe removal; name the ignored folders that would go."""
    sub = cleanup_prune.WorktreeSubject(
        Path(rec.repo),
        Path(rec.worktree),
        "dispatch",
        rec.dispatch_id,
        rec.branch,
        None,
        head,
    )
    if why := cleanup_prune.pre_delete_refusal(
        tools.git, state, sub, cleanup_prune.ReapDecision()
    ):
        raise checks.Refused("recheck", why)
    # ``git status`` hides an ignored nested repository that removal would delete.
    if cleanup_git.holds_nested_repo(sub.worktree):
        raise checks.Refused("nested", f"{sub.worktree} holds a nested repository")
    from agent_ops import dispatch_worktree_finish

    why, dropped = dispatch_worktree_finish.scan_ignored(sub.worktree, tools.git)
    if why:
        raise checks.Refused("ignored", why)
    return dropped


def _apply(
    rec: DispatchWorktree, head: str, panes: list[str], tools: checks.Tools, rep: Report
) -> None:
    repo, wt = Path(rec.repo), Path(rec.worktree)
    state = dispatch_worktree_store.state_root()
    if dropped := _check_pre_delete(rec, head, tools, state):
        rep.actions.append(f"ignored files in {dropped} go with the tree")
    dispatch_worktree_store.require_launch_state(rec.division)
    for pane in panes:
        if tools.herdr(["pane", "close", pane]).returncode != 0:
            raise checks.Refused("herdr", f"could not close pane {pane}")
    info = cleanup_git.repo_info(tools.git, repo, include_runs=False)
    guard = cleanup_git.BranchDeleteGuard(expected_oid=head)
    if info is None or not cleanup_git.remove_worktree_and_branch(
        tools.git, info, wt, rec.branch, guard=guard
    ):
        removed = not wt.exists()
        rep.actions.append(f"worktree removed: {removed}; branch {rec.branch} kept")
        if not removed:
            raise checks.Refused("git", f"git could not remove {wt}")
    else:
        rep.actions.append(f"removed {wt} and branch {rec.branch}")
    dispatch_worktree_store.finish_records(rec.dispatch_id, "reaped", state)
    rep.actions.append("record reaped")
    guards_base.record(
        "dispatch-cleanup", GUARD, "reaped", dispatch=rec.dispatch_id, head=head
    )


def cleanup(ident: str, *, apply: bool, tools: checks.Tools) -> Report:
    """Run checks 1-6 in order and, with ``apply``, remove the leftovers."""
    if merge_holds.fenced(ident):
        raise checks.Refused("retirement", "use dispatch-retire for this predecessor")
    state = dispatch_worktree_store.state_root()
    rec = dispatch_worktree_store.find_worktree(ident, state)
    rep = Report(ident, apply)
    if rec is None:
        raise checks.Refused(
            "unknown", f"no dispatch-worktrees.json record for {ident}"
        )
    if rec.status in ("reaped", "merged") and not Path(rec.worktree).exists():
        rep.actions.append(f"already {rec.status}; nothing to do")
        return rep
    if (machine := checks.machine(state, ident)) != "local":
        raise checks.Refused(
            "remote", f"{ident} ran on {machine}; run dispatch-cleanup there"
        )
    with ExitStack() as stack:
        try:
            stack.enter_context(
                dispatch_worktree_store.dispatch_lock(
                    Path(rec.repo), state, fail_fast=True
                )
            )
        except BlockingIOError as exc:
            raise checks.Refused(
                "lock", "the repo's dispatch lock is busy; retry later"
            ) from exc
        rep.head = checks.check_worktree(rec, tools.git)
        rep.panes = checks.check_live(rec, tools)
        if apply:
            _apply(rec, rep.head, rep.panes, tools, rep)
        else:
            if dropped := _check_pre_delete(rec, rep.head, tools, state):
                rep.actions.append(f"ignored files in {dropped} go with the tree")
            rep.actions.append(
                f"would close panes {rep.panes}, remove {rec.worktree}, delete {rec.branch}"
            )
    return rep


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def _validate_archivable(
    ident: str,
    row: Mapping[str, object] | None,
    raw_repo: str,
    remote_status: str | None,
) -> Mapping[str, object]:
    if row is None or row.get("repo") != raw_repo or row.get("dispatch_id") != ident:
        raise ValueError(f"{ident} has invalid launch metadata")
    if dispatch_worktree_store.find_worktree(ident) is not None:
        raise ValueError(f"{ident} has a worktree record")
    if merge_holds.fenced(ident):
        raise ValueError(f"{ident} has an active retirement hold")
    if not (
        dispatch_context.provisional_local(ident, row, bound=remote_status is not None)
        or dispatch_context.archivable_remote(row, remote_status=remote_status)
    ):
        raise ValueError(
            f"{ident} is not an unbound local or closed remote launch record"
        )
    return row


def archive_record(
    ident: str,
    evidence: str,
    file_evidence: ArchiveEvidence,
    remote_statuses: RemoteStatuses | None = None,
) -> tuple[Path, str]:
    """Move a verified provisional launch record after filing its evidence."""
    if re.fullmatch(r"d-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}", ident) is None:
        raise ValueError("expected a dispatch ID")
    if not evidence.strip():
        raise ValueError("--evidence must describe how the launch was ruled out")
    state = dispatch_worktree_store.state_root()
    source = state / "dispatches" / f"{ident}.json"
    initial = loads_object(source.read_text(encoding="utf-8"))
    raw_repo = initial.get("repo") if initial else None
    if not isinstance(raw_repo, str) or not Path(raw_repo).is_absolute():
        raise ValueError(f"{ident} has no recorded repository")
    repo = repo_root(Path(raw_repo).resolve(), make_runner("git"))
    with dispatch_worktree_store.dispatch_lock(repo, state, fail_fast=True):
        archive = state / "dispatch-archive" / source.name
        if archive.exists() or archive.is_symlink():
            raise ValueError(f"archive already exists at {archive}")
        remote_status = remote_statuses(repo).get(ident) if remote_statuses else None
        row = _validate_archivable(
            ident,
            loads_object(source.read_text(encoding="utf-8")),
            raw_repo,
            remote_status,
        )
        brief = file_evidence(ident, row, repo, archive, evidence)
        archive.parent.mkdir(parents=True, exist_ok=True)
        _ = source.rename(archive)
        return archive, brief


def cmd_archive_args(
    args: argparse.Namespace,
    file_evidence: ArchiveEvidence,
    remote_statuses: RemoteStatuses | None = None,
) -> int:
    """Archive one provisional dispatch and file its evidence."""
    try:
        archive, brief = archive_record(
            args.dispatch_id, args.evidence, file_evidence, remote_statuses
        )
    except (OSError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 1
    _ = sys.stdout.write(f"Archived {args.dispatch_id} to {archive} (brief {brief})\n")
    return 0


def register(sub: _SubParsers) -> None:
    """Register dispatch cleanup and launch-record archival."""
    retire = sub.add_parser(
        "dispatch-retire",
        help="inspect superseded dispatches or retire exact activated IDs",
    )
    _ = retire.add_argument("ids", nargs="*")
    _ = retire.add_argument("--apply", action="store_true")
    archive = sub.add_parser(
        "dispatch-archive",
        help="archive an unbound local or closed remote launch record",
    )
    _ = archive.add_argument("dispatch_id", metavar="DISPATCH_ID")
    _ = archive.add_argument(
        "--evidence",
        required=True,
        help="how you verified that the dispatch never launched",
    )
    cmd = sub.add_parser(
        "dispatch-cleanup", help="remove one untouched dispatch worktree"
    )
    cmd.description = (
        "Remove one untouched dispatch worktree under the oversee carve-out."
    )
    _ = cmd.add_argument("dispatch_id", metavar="DISPATCH_ID")
    _ = cmd.add_argument(
        "--apply", action="store_true", help="remove; default previews"
    )
    _ = cmd.add_argument("--json", dest="json_out", action="store_true")


def cmd_args(args: argparse.Namespace) -> int:
    """CLI entry point. Workers may run it: the live-agent check refuses their own dispatch."""
    tools = checks.Tools(make_runner("git"), make_runner("herdr"), checks.proc_cwds)
    ident = str(args.dispatch_id)
    try:
        rep = cleanup(ident, apply=bool(args.apply), tools=tools)
    except checks.Refused as exc:
        division = guards_base.division_of(os.environ)
        guards_base.record(
            guards_base.DENY, GUARD, exc.code, division=division, dispatch=ident
        )
        _ = sys.stderr.write(
            f"agent-ops dispatch-cleanup: refused ({exc.code}): {exc}\n"
        )
        return 1
    if args.json_out:
        _ = sys.stdout.write(json.dumps(rep.__dict__) + "\n")
    else:
        _ = sys.stdout.write("\n".join(rep.actions) + "\n")
    return 0
