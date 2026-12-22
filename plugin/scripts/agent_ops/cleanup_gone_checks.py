"""Evidence that keeps a dispatch record open although its worktree is absent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree, merge_holds
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner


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


def _refs(git: Runner, repo: str, *options: str) -> frozenset[str] | None:
    res = git(
        ["-C", repo, "for-each-ref", "--format=%(refname)", *options, "refs/heads"]
    )
    return frozenset(res.stdout.split()) if res.returncode == 0 else None


def _repo_refusals(
    git: Runner, repo: str, records: Sequence[dispatch_worktree.DispatchWorktree]
) -> dict[str, str]:
    """List the refs once; a branch must be absent or contained in the base."""
    keys = {rec.dispatch_id: f"refs/heads/{rec.branch}" for rec in records}
    if not (Path(repo) / ".git").exists():
        return dict.fromkeys(keys, "repo missing or unreadable")
    heads = _refs(git, repo)
    if heads is None:
        return dict.fromkeys(keys, "git failed")
    present = {ident: ref for ident, ref in keys.items() if ref in heads}
    if not present:
        return {}
    try:
        base = dispatch_worktree.integration_branch(repo, git)
    except (OSError, ValueError):
        return dict.fromkeys(present, "integration branch unknown")
    merged = _refs(git, repo, f"--merged=refs/heads/{base}")
    if merged is None:
        return dict.fromkeys(keys, "git failed")
    return {
        ident: "branch has unlanded commits"
        for ident, ref in present.items()
        if ref not in merged
    }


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
