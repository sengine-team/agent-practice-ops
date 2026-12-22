from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup,
    dispatch_worktree_store,
    host_config,
    merge_holds,
)
from agent_ops.commands import CommandResult, Runner, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def git(repo: Path, *args: str) -> str:
    res = make_runner("git")(["-C", str(repo), *args])
    assert res.returncode == 0, res.stderr
    return res.stdout


def init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "master")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-qm", "base")
    return git(repo, "rev-parse", "HEAD").strip()


def add_worktree(
    repo: Path, folder: str, branch: str, *, commit_file: str = "", merge: bool = False
) -> Path:
    tree = repo / ".worktrees" / folder
    git(repo, "worktree", "add", "-b", branch, str(tree))
    if commit_file:
        (tree / commit_file).write_text(f"{branch}\n", encoding="utf-8")
        git(tree, "add", commit_file)
        git(tree, "commit", "-qm", f"add {commit_file}")
    if merge:
        git(repo, "merge", "--ff-only", branch)
    return tree


def rec(
    did: str,
    repo: Path,
    wt: Path,
    base: str,
    *,
    division: str = "agent-practice",
    ts: float = 10.0,
    status: dispatch_worktree_store.WorktreeStatus = "active",
) -> dispatch_worktree_store.DispatchWorktree:
    return dispatch_worktree_store.DispatchWorktree(
        did,
        division,
        str(repo),
        str(wt),
        f"dispatch/{did}",
        base,
        f"ao-{did}",
        ts,
        status,
    )


def fake_herdr(
    *,
    panes: Sequence[dict[str, object]] = (),
    agents: Sequence[dict[str, object]] = (),
    workspaces: Sequence[dict[str, object]] = (),
    fail: bool = False,
) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        if fail:
            return CommandResult(1, "", "herdr unavailable")
        tables: dict[tuple[str, str], dict[str, object]] = {
            ("pane", "list"): {"panes": list(panes)},
            ("agent", "list"): {"agents": list(agents)},
            ("workspace", "list"): {"workspaces": list(workspaces)},
            ("tab", "list"): {"tabs": []},
        }
        payload = tables.get((args[0], args[1])) if len(args) >= 2 else None
        body = json.dumps({"result": payload}) if payload is not None else "{}"
        return CommandResult(0, body, "")

    return run


def sweep(
    state: Path,
    *repos: Path,
    herdr: Runner | None = None,
    now: float = 10_000.0,
    dry_run: bool = False,
) -> cleanup.CleanupResult:
    return cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=dry_run,
            apply=False,
            apply_worktrees=not dry_run,
            state_dir=state,
            host=host_config.HostConfig(projects=repos),
            herdr=herdr or fake_herdr(),
            now=now,
        )
    )


def dw(repo: Path, did: str, commit: str = "") -> Path:
    return add_worktree(repo, f"dispatch-{did}", f"dispatch/{did}", commit_file=commit)


def head_oid(wt: Path) -> str:
    return git(wt, "rev-parse", "HEAD").strip()


def touch_dirty(wt: Path, name: str, ts: float, tree_ts: float | None = None) -> None:
    (wt / name).write_text("dirty\n", encoding="utf-8")
    os.utime(wt / name, (ts, ts))
    t = ts if tree_ts is None else tree_ts
    os.utime(wt, (t, t))


def sup_hold(
    state: Path,
    key: str,
    rep: str,
    tip: str,
    created: float,
    *,
    auth: merge_holds.Authority = "lead",
) -> None:
    detail = f"tip={tip}" if tip else ""
    hold = merge_holds.Hold(
        f"mh-{key}-{rep}-{auth}",
        key,
        f"superseded by {rep}",
        auth,
        created,
        source=rep,
        detail=detail,
    )
    merge_holds.add_hold(hold, state_dir=state)


def commit_file(wt: Path, name: str, msg: str) -> None:
    (wt / name).write_text(f"{msg}\n", encoding="utf-8")
    git(wt, "add", name)
    git(wt, "commit", "-qm", msg)
