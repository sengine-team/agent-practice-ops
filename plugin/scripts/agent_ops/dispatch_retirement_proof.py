"""Dispatch retirement proof."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    divisions,
    merge_holds,
)
from agent_ops import (
    dispatch_cleanup_checks as checks,
)
from agent_ops import (
    dispatch_worktree as worktrees,
)
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner


AUTHORIZATIONS: Mapping[str, tuple[str, str, str]] = {}


def need(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def run_git_command(git: Runner, repo: Path, *cmd: str) -> str:
    res = git(["--no-optional-locks", "-C", str(repo), *cmd])
    need(res.returncode == 0, f"git {cmd[0]} failed")
    return res.stdout.strip()


def _open_retirement_hold(state: Path, ident: str) -> merge_holds.Hold:
    branch = "dispatch/" + ident
    holds = merge_holds.read_store(merge_holds.store_path(state), exact=True)
    open_rows = [h for h in holds if h.key in (ident, branch) and h.released is None]
    need(len(open_rows) == 1, "expected one exclusive open hold")
    return open_rows[0]


def _check_hold(
    ident: str, pin: merge_holds.RetirementExpectation, hold: merge_holds.Hold
) -> None:
    replacement = pin["replacement_id"]
    tip = pin["retired_tip"]
    need(
        hold.id == pin["hold_id"]
        and hold.key == ident
        and hold.authority == "lead"
        and hold.source == replacement
        and hold.reason == f"superseded by {replacement}"
        and hold.detail
        in {f"retirement_tip={tip}", f"tip={tip}", f"superseded_tip={tip}"},
        "hold identity or tip mismatch",
    )
    need(
        not any("agent_ops.retirement.v1" in row for row in hold.action_receipts),
        "conflicting retirement receipt",
    )


def _replacement_records(
    state: Path, ident: str, replacement: str
) -> tuple[worktrees.DispatchWorktree, worktrees.DispatchWorktree]:
    records = worktrees.load_worktrees(state)
    old = [row for row in records if row.dispatch_id == ident]
    new = [row for row in records if row.dispatch_id == replacement]
    need(len(old) == len(new) == 1, "ambiguous dispatch records")
    return old[0], new[0]


def _check_replacement(
    ident: str,
    pin: merge_holds.RetirementExpectation,
    hold: merge_holds.Hold,
    records: tuple[worktrees.DispatchWorktree, worktrees.DispatchWorktree],
    git: Runner,
) -> None:
    old, new = records
    repo = Path(pin["repo"])
    replacement = pin["replacement_id"]
    need(
        old.repo == new.repo == str(repo)
        and old.division == new.division
        and old.branch == "dispatch/" + ident
        and new.branch == "dispatch/" + replacement
        and new.status == "merged"
        and old.created_at <= new.created_at <= hold.created <= time.time(),
        "missing ordered merged replacement",
    )
    tree = repo / ".worktrees" / f"dispatch-{ident}"
    need(old.worktree == str(tree) and tree.resolve() == tree, "unexpected worktree")
    need(
        repo.resolve() == repo
        and run_git_command(git, repo, "rev-parse", "--show-toplevel") == str(repo),
        "unexpected repo",
    )
    target = worktrees.integration_branch(str(repo), git)
    _ = run_git_command(
        git,
        repo,
        "merge-base",
        "--is-ancestor",
        pin["landed_oid"],
        "refs/heads/" + target,
    )
    need(
        run_git_command(git, repo, "rev-parse", pin["landed_oid"] + "^{commit}")
        == pin["landed_oid"],
        "invalid landing",
    )


def _retirement_revision(
    ident: str,
    pin: merge_holds.RetirementExpectation,
    hold: merge_holds.Hold,
    old: worktrees.DispatchWorktree,
    new: worktrees.DispatchWorktree,
) -> str:
    return hashlib.sha256(
        json.dumps(
            [ident, pin, hold.created, old.created_at, new.created_at], sort_keys=True
        ).encode()
    ).hexdigest()


def _check_authorizations(
    ident: str,
    revision: str,
    created: float,
    division: str,
) -> None:
    authorization = AUTHORIZATIONS.get(ident)
    if not authorization:
        raise ValueError("provider rollout and drain not verified")
    actors = (divisions.OVERSEE_DIVISION, division, divisions.OVERSEE_DIVISION)
    for evidence, actor, role in zip(
        authorization, actors, ("drained", "lead", "expert"), strict=True
    ):
        brief = briefs.find_info_brief(evidence, actor)
        need(
            brief
            and not brief.merged_into
            and brief.summary == f"retirement {role} {revision}"
            and brief.created >= created,
            "exact rollout, lead and expert evidence required",
        )


def _check_local_launch(
    state: Path, ident: str, repo: Path, old: worktrees.DispatchWorktree
) -> None:
    need(old.division != divisions.OVERSEE_DIVISION, "worker or pane still active")
    launch = state / "dispatches" / f"{ident}.json"
    raw: object = json.loads(launch.read_text(), object_pairs_hook=JsonObject)
    need(
        isinstance(raw, JsonObject)
        and raw.get("dispatch_id") == ident
        and raw.get("repo") == str(repo)
        and raw.get("machine") == "local"
        and raw.get("agent") == old.agent
        and not raw.get("launching"),
        "local launch unverified",
    )


def _check_remote_returns(state: Path, ident: str) -> None:
    remote = state / "offload-returns.json"
    if not remote.exists(follow_symlinks=False):
        return
    rows: object = json.loads(remote.read_text(), object_pairs_hook=JsonObject)
    need(
        is_list(rows)
        and all(
            isinstance(row, JsonObject)
            and row.get("dispatch_id")
            and row.get("dispatch_id") != ident
            for row in rows
        ),
        "remote work not excluded",
    )


def retirement_proof(
    state: Path, ident: str, tools: checks.Tools
) -> tuple[merge_holds.Hold, worktrees.DispatchWorktree]:
    pin = merge_holds.RETIREMENTS[ident]
    repo = Path(pin["repo"])
    hold = _open_retirement_hold(state, ident)
    _check_hold(ident, pin, hold)
    old, new = _replacement_records(state, ident, pin["replacement_id"])
    _check_replacement(ident, pin, hold, (old, new), tools.git)
    _check_authorizations(
        ident,
        _retirement_revision(ident, pin, hold, old, new),
        hold.created,
        old.division,
    )
    need(not checks.check_live(old, tools), "worker or pane still active")
    _check_local_launch(state, ident, repo, old)
    _check_remote_returns(state, ident)
    return hold, old
