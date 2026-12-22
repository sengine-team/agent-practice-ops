"""Preview or finish a provider-pinned, independently reviewed retirement."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    dispatch_cleanup_checks as checks,
)
from agent_ops import (
    dispatch_worktree as worktrees,
)
from agent_ops import (
    divisions,
    handoff_identity,
    merge_holds,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from agent_ops.commands import Runner

# Separate activation from pickup denial. This table stays empty until the
# copied readers have been verified on every participating host and drained.
# Values name the rollout proof, lead acceptance and independent staff review.
from agent_ops.dispatch_retirement_proof import AUTHORIZATIONS as AUTHORIZATIONS
from agent_ops.dispatch_retirement_proof import need as _need
from agent_ops.dispatch_retirement_proof import retirement_proof as _proof
from agent_ops.dispatch_retirement_proof import run_git_command as _git


def _save(path: Path, value: object) -> None:
    data = (json.dumps(value, sort_keys=True) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        _ = stream.write(data)
        os.fchmod(stream.fileno(), 0o644)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        _need(not path.is_symlink() and path.resolve() == path, "unsafe ledger")
        _ = temp.replace(path)
        fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        _need(path.read_bytes() == data, "ledger read-back failed")
    finally:
        temp.unlink(missing_ok=True)


def _ref(git: Runner, repo: Path, ref: str) -> str:
    link = git(["-C", str(repo), "symbolic-ref", "-q", ref])
    _need(link.returncode == 1, "symbolic or unreadable ref")
    res = git(["-C", str(repo), "show-ref", "--verify", "--quiet", ref])
    _need(res.returncode in (0, 1), "cannot verify ref")
    return _git(git, repo, "rev-parse", "--verify", ref) if res.returncode == 0 else ""


def _check_pin(
    ident: str, pin: merge_holds.RetirementExpectation
) -> tuple[Path, str, str]:
    repo = Path(pin["repo"])
    tip = pin["retired_tip"]
    archive = pin["archive_ref"]
    _need(
        re.fullmatch("d-[a-zA-Z0-9-]+", ident)
        and archive == f"refs/archive/retired/{ident}"
        and all(
            re.fullmatch("[a-f0-9]{40}(?:[a-f0-9]{24})?", oid)
            for oid in (tip, pin["landed_oid"])
        ),
        "unsafe retirement pin",
    )
    return repo, tip, archive


def _progress(
    ident: str,
    pin: merge_holds.RetirementExpectation,
    hold: merge_holds.Hold,
    tree: Path,
) -> JsonObject:
    return JsonObject(
        dispatch=ident,
        pin=pin,
        hold_created=hold.created,
        worktree=str(tree),
    )


def _check_journal(journal: Path, progress: JsonObject) -> bool:
    started = journal.exists(follow_symlinks=False)
    if started:
        _need(
            journal.resolve() == journal
            and json.loads(journal.read_bytes()) == progress,
            "unverified cleanup journal",
        )
    return started


class _RetirementTarget(NamedTuple):
    repo: Path
    branch_ref: str
    tip: str
    started: bool


def _check_archive_and_branch(
    git: Runner, target: _RetirementTarget, archive: str
) -> tuple[str, str]:
    repo, branch_ref, tip, started = target
    archive_oid = _ref(git, repo, archive)
    _need(
        archive_oid in ("", tip) and (not started or archive_oid == tip),
        "archive mismatch",
    )
    branch = _ref(git, repo, branch_ref)
    _need(branch == tip or (started and not branch), "branch changed")
    return archive_oid, branch


def _check_worktree(
    git: Runner, target: _RetirementTarget, tree: Path, branch: str
) -> bool:
    repo, branch_ref, tip, started = target
    listed = _git(git, repo, "worktree", "list", "--porcelain", "-z").split("\0")
    present = tree.exists(follow_symlinks=False)
    if not present:
        _need(
            started
            and "worktree " + str(tree) not in listed
            and "branch " + branch_ref not in listed,
            "worktree removal unverified",
        )
        return False
    _need(
        branch == tip
        and listed.count("worktree " + str(tree)) == 1
        and listed.count("branch " + branch_ref) == 1
        and _git(git, tree, "symbolic-ref", "HEAD") == branch_ref
        and _git(git, tree, "rev-parse", "HEAD") == tip,
        "worktree drift",
    )
    _need(
        not any(value.startswith("locked") for value in listed)
        and not _git(
            git, tree, "status", "--porcelain", "--ignored", "--untracked-files=all"
        ),
        "locked or dirty worktree",
    )
    return True


def _archive(git: Runner, repo: Path, archive: str, tip: str) -> None:
    _ = _git(
        git,
        repo,
        "-c",
        "core.fsync=reference",
        "update-ref",
        "--no-deref",
        archive,
        tip,
        "0" * len(tip),
    )
    _need(_ref(git, repo, archive) == tip, "archive not durable")


def _close_retirement(
    ledger: Path,
    hold: merge_holds.Hold,
    pin: merge_holds.RetirementExpectation,
    ident: str,
    division: str,
) -> None:
    tip = pin["retired_tip"]
    receipt = {
        "receipt": {},
        "agent_ops.retirement.v1": dict(pin, predecessor=ident, archive_oid=tip),
    }
    closed = replace(
        hold,
        released=time.time(),
        released_by=f"lead {division}",
        release_note="verified retirement",
        action_receipts=(*hold.action_receipts, receipt),
    )
    rows = merge_holds.read_store(ledger, exact=True)
    _need(hold in rows, "hold changed")
    _save(ledger, [asdict(closed if row == hold else row) for row in rows])
    _need(
        merge_holds.retirement_evidence(ledger, ident, merge_holds.RETIREMENTS)
        == "verified",
        "receipt read-back failed",
    )


def _step(state: Path, ident: str, tools: checks.Tools, *, apply: bool) -> str:
    pin = merge_holds.RETIREMENTS[ident]
    repo, tip, archive = _check_pin(ident, pin)
    ledger = merge_holds.store_path(state)
    journal = state / f"retirement-{ident}.json"
    git = tools.git
    evidence = merge_holds.retirement_evidence(ledger, ident, merge_holds.RETIREMENTS)
    if evidence == "verified":
        _need(_ref(git, repo, archive) == tip, "archive no longer verified")
        return "closed"
    hold, old = _proof(state, ident, tools)
    tree = Path(old.worktree)
    ref = "refs/heads/" + old.branch
    if apply:
        _need(
            divisions.require_orchestrator(os.environ) is None
            and handoff_identity.is_live_leader(old.division),
            "owning lead required",
        )
    progress = _progress(ident, pin, hold, tree)
    started = _check_journal(journal, progress)
    target = _RetirementTarget(repo, ref, tip, started)
    existing, branch = _check_archive_and_branch(git, target, archive)
    present = _check_worktree(git, target, tree, branch)
    if not apply:
        return "cleanup pending" if present or branch else "release pending"
    if not existing:
        _archive(git, repo, archive, tip)
    if not started:
        _save(journal, progress)
        return "continue"
    if present:
        _ = _git(git, repo, "worktree", "remove", str(tree))
        return "continue"
    if branch:
        _ = _git(
            git,
            repo,
            "-c",
            "core.fsync=reference",
            "update-ref",
            "--no-deref",
            "-d",
            ref,
            tip,
        )
        return "continue"
    _close_retirement(ledger, hold, pin, ident, old.division)
    return "closed"


def inspect(ident: str, tools: checks.Tools, *, apply: bool) -> str:
    state = divisions.state_path()
    pin = merge_holds.RETIREMENTS.get(ident)
    if pin is None:
        raise ValueError("dispatch not in activated retirement set")
    if not apply:
        return _step(state, ident, tools, apply=False)
    with (
        worktrees.dispatch_lock(Path(pin["repo"]), state, fail_fast=True),
        merge_holds.hold_lock(merge_holds.store_path(state)),
    ):
        for _ in range(4):
            result = _step(state, ident, tools, apply=True)
            if result != "continue":
                return result
    raise ValueError("cleanup incomplete")
