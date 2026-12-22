"""Git patch-id lookup and rebase resolution for commit-to-unit links."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from tempfile import TemporaryFile
from typing import TYPE_CHECKING

from agent_ops import division_plan_git
from agent_ops.divisions import read_json_list
from agent_ops.verification_link_store import Link, state_root

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

from agent_ops.verification_patch import GIT_TIMEOUT_SECONDS as _GIT_TIMEOUT_SECONDS
from agent_ops.verification_patch import common_dir as common_dir
from agent_ops.verification_patch import patch_id as patch_id
from agent_ops.verification_patch import repository_ids as repository_ids
from agent_ops.verification_patch import resolve_commit as resolve_commit

_STORE = "dispatch-worktrees.json"


@dataclass(frozen=True)
class Resolved:
    stored: str
    sha: str
    reason: str


def _merged_dispatches(repo: Path) -> frozenset[str]:
    """Read the worktree ledger once for all links targeting ``repo``."""
    root_for = cache(common_dir)
    root = root_for(repo)
    merged: set[str] = set()
    for row in read_json_list(state_root() / _STORE):
        stored = row.get("repo")
        if (
            row.get("status") == "merged"
            and isinstance(stored, str)
            and root_for(Path(stored)) == root
        ):
            dispatch = row.get("dispatch_id")
            if isinstance(dispatch, str) and dispatch:
                merged.add(dispatch)
    return frozenset(merged)


def _patch_candidates(
    repo: Path, target: str, wanted: frozenset[str]
) -> Mapping[str, tuple[str, ...]]:
    """Stream non-merge commits through Git's stable reader."""
    matches: dict[str, list[str]] = {patch: [] for patch in wanted}
    args = [
        "git",
        "-C",
        str(repo),
        "log",
        "--no-merges",
        "--format=commit %H",
        "--no-color",
        "--no-ext-diff",
        "-p",
        target,
        "--",
    ]
    env = dict(
        os.environ,
        GIT_NO_LAZY_FETCH="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
    )
    try:
        with (
            TemporaryFile(mode="w+t", encoding="ascii") as output,
            subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
            ) as history,
        ):
            try:
                _ = subprocess.run(
                    ["git", "patch-id", "--stable"],
                    stdin=history.stdout,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=_GIT_TIMEOUT_SECONDS,
                    env=env,
                )
                if history.wait(timeout=_GIT_TIMEOUT_SECONDS):
                    return {}
            finally:
                if history.poll() is None:
                    history.kill()
            _ = output.seek(0)
            for line in output:
                patch, sha = line.split()
                if patch in matches and len(matches[patch]) < 2:
                    matches[patch].append(sha)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    return {patch: tuple(commits) for patch, commits in matches.items()}


def resolve_links(
    links: Iterable[Link], repo: Path, target: str
) -> dict[str, Resolved]:
    """Resolve the selected repository and plan once, keyed by ledger link ID."""
    root = repo.resolve()
    selected = tuple(links)
    if not selected:
        return {}
    try:
        target_commit = resolve_commit(root, target)
    except ValueError:
        return {
            link.id: Resolved(link.commit, "", "no commit matches an unreadable target")
            for link in selected
        }
    landed = division_plan_git.on_head(
        root, target_commit, [link.commit for link in selected]
    )
    result: dict[str, Resolved] = {}
    unresolved: list[Link] = []
    for link in selected:
        if link.commit in landed:
            result[link.id] = Resolved(link.commit, link.commit, "")
        else:
            unresolved.append(link)
    if not unresolved:
        return result
    merged = _merged_dispatches(root)
    eligible = tuple(link for link in unresolved if link.dispatch in merged)
    candidates: Mapping[str, tuple[str, ...]] = (
        _patch_candidates(
            root, target_commit, frozenset(link.patch_id for link in eligible)
        )
        if eligible
        else {}
    )
    for link in unresolved:
        if link.dispatch not in merged:
            result[link.id] = Resolved(
                link.commit, "", f"no merge record for dispatch {link.dispatch}"
            )
            continue
        result[link.id] = _patch_result(link, candidates.get(link.patch_id, ()))
    return result


def _patch_result(link: Link, matches: tuple[str, ...]) -> Resolved:
    if len(matches) == 1:
        return Resolved(link.commit, matches[0], "")
    reason = (
        "more than one commit matches patch-id"
        if matches
        else "no commit matches patch-id and dispatch ID"
    )
    return Resolved(link.commit, "", reason)


def resolve_link(link: Link, repo: Path, target: str) -> Resolved:
    """Resolve one link through the same batched implementation."""
    return resolve_links((link,), repo, target)[link.id]
