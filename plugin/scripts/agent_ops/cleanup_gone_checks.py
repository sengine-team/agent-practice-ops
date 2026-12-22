"""Evidence that keeps a dispatch record open although its worktree is absent."""

from __future__ import annotations

import json
import re
from operator import attrgetter
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree, merge_holds
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def held_keys(state: Path) -> frozenset[str] | None:
    try:
        holds = merge_holds.load_holds(state)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return None
    return frozenset(hold.key for hold in holds if hold.released is None)


def _launch_refusal(path: Path) -> str:
    try:
        row = loads_object(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        row = None
    if row is None:
        return "launch record unreadable"
    if row.get("launching"):
        return "live"
    return "" if row.get("machine", "local") == "local" else "remote return pending"


def offload_refusals(state: Path, idents: Sequence[str]) -> dict[str, str] | None:
    """Why remote or unfinished launches protect ``idents``; None when unreadable."""
    try:
        text = (state / "offload-returns.json").read_text(encoding="utf-8")
        rows: object = json.loads(text, object_pairs_hook=JsonObject)
    except FileNotFoundError:
        rows = []
    except (OSError, UnicodeError, ValueError):
        return None
    if not is_list(rows):
        return None
    out = {
        ident: why
        for ident in idents
        if (why := _launch_refusal(state / "dispatches" / f"{ident}.json"))
    }
    for row in rows:
        if isinstance(row, JsonObject) and row.get("status") != "returned":
            out[str(row.get("dispatch_id"))] = "remote return pending"
    return out


def _lines(git: Runner, repo: str, *args: str) -> frozenset[str] | None:
    res = git(["-C", repo, *args])
    return frozenset(res.stdout.splitlines()) if res.returncode == 0 else None


def _refs(git: Runner, repo: str, *options: str) -> frozenset[str] | None:
    return _lines(git, repo, "for-each-ref", "--format=%(refname)", *options)


def _known_bases(
    git: Runner, repo: str, records: Sequence[dispatch_worktree.DispatchWorktree]
) -> frozenset[str] | None:
    """Recorded base commits that this repository still has, in one call."""
    wanted = set(filter(_OID.fullmatch, map(attrgetter("base_commit"), records)))
    if not wanted:
        return frozenset()
    args = ("rev-list", "--no-walk", "--ignore-missing", *sorted(wanted))
    return _lines(git, repo, *args)


def _ref_refusals(
    git: Runner,
    repo: str,
    base: str,
    *,
    records: Sequence[dispatch_worktree.DispatchWorktree],
    refs: frozenset[str],
) -> dict[str, str]:
    """Every ref named for a dispatch must be contained in the integration branch.

    A branch renamed to a name without the dispatch ID cannot be detected.
    """
    own = {rec.dispatch_id: f"refs/heads/{rec.branch}" for rec in records}
    named = {
        ident: found
        for ident, ref in own.items()
        if (found := frozenset(r for r in refs if r == ref or ident in r))
    }
    merged = _refs(git, repo, f"--merged=refs/heads/{base}")
    if merged is None:
        return dict.fromkeys(own, "git failed")
    return {
        ident: "branch has unlanded commits"
        if own[ident] in found - merged
        else "another ref has unlanded commits"
        for ident, found in named.items()
        if found - merged
    }


def _repo_refusals(
    git: Runner, repo: str, records: Sequence[dispatch_worktree.DispatchWorktree]
) -> dict[str, str]:
    """A fixed number of git calls per repository, whatever the record count."""
    idents = [rec.dispatch_id for rec in records]
    if not (Path(repo) / ".git").exists():
        return dict.fromkeys(idents, "repo missing or unreadable")
    bases = _known_bases(git, repo, records)
    trees = _lines(git, repo, "worktree", "list", "--porcelain")
    refs = _refs(git, repo)
    if bases is None or trees is None or refs is None:
        return dict.fromkeys(idents, "git failed")
    try:
        base = dispatch_worktree.integration_branch(repo, git)
    except (OSError, ValueError):
        return dict.fromkeys(idents, "integration branch unknown")
    tip = f"refs/heads/{base}"
    outside = _lines(git, repo, "rev-list", *sorted(bases), "--not", tip, "--")
    if outside is None:
        return dict.fromkeys(idents, "git failed")
    refusals = _ref_refusals(git, repo, base, records=records, refs=refs)
    for rec in records:
        if f"branch refs/heads/{rec.branch}" in trees:
            refusals[rec.dispatch_id] = "branch checked out elsewhere"
        # A missing branch proves nothing unless its base is in the integration branch.
        if rec.base_commit in outside:
            _ = refusals.setdefault(rec.dispatch_id, "base not in integration branch")
        if rec.base_commit not in bases:
            refusals[rec.dispatch_id] = "history replaced"
    return refusals


def branch_refusals(
    git: Runner, records: Sequence[dispatch_worktree.DispatchWorktree]
) -> dict[str, str]:
    by_repo: dict[str, list[dispatch_worktree.DispatchWorktree]] = {}
    for rec in records:
        by_repo.setdefault(rec.repo, []).append(rec)
    refusals: dict[str, str] = {}
    for repo, rows in by_repo.items():
        refusals.update(_repo_refusals(git, repo, rows))
    return refusals
