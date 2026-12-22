"""Identify why Git stopped a merge before its commit."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Literal

from agent_ops.commands import make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_ops.commands import CommandResult, Runner


@dataclass(frozen=True)
class MergeFailure:
    kind: Literal["conflict", "hook", "merge"]
    detail: str
    paths: tuple[str, ...] = ()


def failed_hooks(trace: Iterable[str]) -> tuple[str, ...]:
    running: dict[tuple[str, int], str] = {}
    failed: list[str] = []
    root: object = None
    for line in trace:
        event = loads_object(line)
        if event is None:
            continue
        sid, child = event.get("sid"), event.get("child_id")
        root = root or sid
        if sid != root or not isinstance(sid, str) or not isinstance(child, int):
            continue
        key = (sid, child)
        hook = event.get("hook_name")
        if event.get("event") == "child_start" and isinstance(hook, str):
            running[key] = hook
        if event.get("event") == "child_exit" and event.get("code") != 0:
            failed.append(running.pop(key, ""))
    return tuple(dict.fromkeys(filter(None, failed)))


def _diff_paths(git: Runner, repo: str, *args: str) -> tuple[str, ...] | None:
    done = git(["-C", repo, "diff", "--name-only", "--no-renames", "-z", *args, "--"])
    if done.returncode:
        return None
    return tuple(sorted({path for path in done.stdout.split("\0") if path}))


def merge_failure(
    git: Runner, repo: str, result: CommandResult, hooks: tuple[str, ...]
) -> MergeFailure:
    conflicts = _diff_paths(git, repo, "--diff-filter=U")
    if conflicts:
        return MergeFailure(
            "conflict",
            f"the merge failed (conflict in {', '.join(conflicts)})",
            conflicts,
        )
    output = f"{result.stdout}\n{result.stderr}".strip()
    hook_ids = tuple(
        dict.fromkeys(
            re.findall(r"(?m)\.{3,}Failed[^\S\n]*\n- hook id: ([^\s]+)", output)
        )
    )
    if hooks or hook_ids:
        names = ", ".join((*hooks, *hook_ids))
        # Git's ort strategy saves the merged tree before running commit hooks.
        staged = _diff_paths(git, repo, "--cached", "AUTO_MERGE") or ()
        unstaged = _diff_paths(git, repo) or ()
        rewritten = tuple(sorted(set(staged) | set(unstaged)))
        detail = f"merge commit hook failed ({names})"
        if rewritten:
            detail += f". Tracked files rewritten by hooks: {', '.join(rewritten)}"
        return MergeFailure("hook", detail, rewritten)
    detail = f"git merge failed with exit {result.returncode}"
    return MergeFailure("merge", f"{detail}\n{output[-4000:]}".strip())


def merge_commit(
    repo: str, *args: str, git: Runner | None = None
) -> tuple[CommandResult, tuple[str, ...]]:
    argv = ["-C", repo, "merge", "--no-ff", "--no-edit", *args]
    if git is not None:
        return git(argv), ()
    with TemporaryDirectory(prefix="agent-ops-merge-") as folder:
        trace = Path(folder) / "trace.jsonl"
        result = make_runner("git", env={"GIT_TRACE2_EVENT": str(trace)})(argv)
        if result.returncode == 0 or not trace.is_file():
            return result, ()
        with trace.open(encoding="utf-8", errors="replace") as events:
            return result, failed_hooks(events)
