"""Nested repositories, run batch members and the locks around each removal."""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    clean_archive,
    clean_orphans,
    clean_stale_reap,
    dispatch_worktree,
    dispatch_worktree_store,
    host_clean,
    merge_holds,
    verification_batch,
)
from agent_ops.commands import CommandResult, make_runner
from cleanup_worktree_helpers import (
    commit_file,
    dw,
    fake_herdr,
    git,
    init_repo,
    rec,
    sweep,
)
from test_clean_stale_kept import Rig, hold_lock_is_free
from test_clean_stale_reap import DID, Herdr, Hooks, row, sweep_at

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

FAR = 10_000_000_000.0
RUN = "r-one"
RUN_BRANCH = f"run/{RUN}/integration"


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    monkeypatch.setattr(
        "agent_ops.clean_stale_guard.EXIT_WAIT_SECONDS", 0.0, raising=False
    )
    return Rig(tmp_path)


def _nest(tree: Path, *, ignored: bool) -> Path:
    inner = tree / "vendor" / "inner"
    _ = init_repo(inner)
    if ignored:
        common = git(tree, "rev-parse", "--git-common-dir").strip()
        exclude = (tree / common).resolve() / "info" / "exclude"
        _ = exclude.write_text("vendor/\n", encoding="utf-8")
    return inner / "README.md"


@pytest.mark.parametrize("ignored", [True, False], ids=["ignored", "untracked"])
def test_stale_reap_keeps_a_nested_repository(rig: Rig, ignored: bool) -> None:
    inner = _nest(rig.wt, ignored=ignored)
    assert any("nested" in error for error in rig.close())
    assert inner.is_file()


def test_stale_reap_keeps_a_dirty_submodule(rig: Rig, tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    _ = init_repo(lib)
    allow = ("-c", "protocol.file.allow=always")
    _ = git(rig.wt, *allow, "submodule", "add", "-q", str(lib), "sub")
    _ = (rig.wt / "sub" / "README.md").write_text("changed\n", encoding="utf-8")
    assert any("nested" in error for error in rig.close())
    assert (rig.wt / "sub" / "README.md").read_text(encoding="utf-8") == "changed\n"


def test_worktree_reaper_keeps_an_ignored_nested_repository(tmp_path: Path) -> None:
    state, repo = tmp_path / "state", tmp_path / "repo"
    base = init_repo(repo)
    wt = dw(repo, "d-nest")
    dispatch_worktree.upsert_record(rec("d-nest", repo, wt, base), state)
    inner = _nest(wt, ignored=True)
    result = sweep(state, repo, now=FAR)
    assert result.worktrees_reaped == ()
    assert inner.is_file()


def _host(tmp_path: Path) -> tuple[Path, Path, Path]:
    state = tmp_path / "xdg_state_home" / "agent-ops"
    repo, ws = tmp_path / "warm" / "proj", tmp_path / "offload" / "dispatch-d-x"
    _ = init_repo(repo)
    _ = git(repo, "worktree", "add", "-q", "-b", "dispatch/d-x", str(ws))
    old = time.time() - 400 * 3600.0
    os.utime(ws, (old, old))
    state.mkdir(parents=True, exist_ok=True)
    return state, repo, ws


def _clean(
    tmp_path: Path, git_run: Callable[[Sequence[str]], CommandResult] | None = None
) -> host_clean.HostCleanReport:
    cfg = host_clean.HostCleanConfig(
        warm_root=tmp_path / "warm", workspace_roots=(tmp_path / "offload",)
    )
    runners = host_clean.HostCleanRunners(
        git_run or make_runner("git"), fake_herdr(), None, lambda: ()
    )
    return host_clean.run_host_clean(cfg, runners, dry_run=False)


def test_host_clean_keeps_an_ignored_nested_repository(tmp_path: Path) -> None:
    _, _, ws = _host(tmp_path)
    inner = _nest(ws, ignored=True)
    old = time.time() - 400 * 3600.0
    os.utime(ws, (old, old))
    assert _clean(tmp_path).removed == []
    assert inner.is_file()


def test_host_clean_removes_under_the_merge_hold_lock(tmp_path: Path) -> None:
    state, _, ws = _host(tmp_path)
    real, free = make_runner("git"), list[bool]()

    def watch(args: Sequence[str]) -> CommandResult:
        if "remove" in args:
            free.append(hold_lock_is_free(state))
        return real(args)

    assert _clean(tmp_path, watch).removed == [f"{ws} (proj)"]
    assert free == [False]


def test_host_clean_checks_the_workspace_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, ws = _host(tmp_path)

    def commit(*_args: object) -> None:
        commit_file(ws, "late.txt", "late")

    monkeypatch.setattr(host_clean, "close_panes", commit)
    assert _clean(tmp_path).removed == []
    assert ws.is_dir()


@pytest.mark.parametrize("present", [True, False], ids=["tree", "branch"])
def test_pending_run_member_keeps_its_worktree_and_branch(
    tmp_path: Path, present: bool
) -> None:
    state, repo = tmp_path / "state", tmp_path / "repo"
    base = init_repo(repo)
    wt = repo / ".worktrees" / f"run-{RUN}-integration"
    _ = git(repo, "worktree", "add", "-q", "-b", RUN_BRANCH, str(wt))
    commit_file(wt, "work.txt", "work")
    _ = git(repo, "merge", "--ff-only", RUN_BRANCH)
    if not present:
        _ = git(repo, "worktree", "remove", str(wt))
    record = dispatch_worktree_store.DispatchWorktree(
        RUN, "agent-practice", str(repo), str(wt), RUN_BRANCH, base, "", 10.0
    )
    dispatch_worktree.upsert_record(record, state)
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    batch.folder.mkdir(parents=True, exist_ok=True)
    batch.record("planned", dispatch=RUN, previous=base, candidate=base)
    result = sweep(state, repo, now=FAR)
    assert result.worktrees_reaped == result.branches_pruned == ()
    assert wt.is_dir() == present
    assert git(repo, "branch", "--list", RUN_BRANCH)


def _reap(rig: Rig, during: Callable[[], object], herdr: Herdr | None = None) -> None:
    herdr = herdr or Herdr(on_close=during)
    for at in (1000.0, 1000.0 + clean_orphans.STALE_AGENT_SECONDS):
        found = sweep_at(rig.state, herdr, "uncommitted worktree changes", at)
        clean_stale_reap.reap_stale(found, row(rig.tmp), Hooks().build())


def _bad(path: Path) -> None:
    path.parent.mkdir(exist_ok=True)
    _ = path.write_text("{bad", encoding="utf-8")


def _branch_hold(state: Path) -> None:
    held = merge_holds.new_hold(f"dispatch/{DID}", "wait", "lead")
    _ = merge_holds.add_hold(held, state_dir=state)


@pytest.mark.parametrize("case", ["briefs", "holds", "branch hold"])
def test_stale_reap_keeps_on_late_doubt(rig: Rig, case: str) -> None:
    doubts: dict[str, Callable[[], object]] = {
        "briefs": lambda: _bad(rig.state / "briefs" / "x.json"),
        "holds": lambda: _bad(rig.state / "merge-holds.json"),
        "branch hold": lambda: _branch_hold(rig.state),
    }
    _reap(rig, doubts[case])
    assert rig.wt.is_dir()
    assert rig.status() != "reaped"


def test_stale_removal_holds_the_merge_hold_lock(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, free = clean_archive.run_git, list[bool]()

    def watch(
        args: list[str], cwd: str, env: dict[str, str] | None = None
    ) -> str | None:
        if args[:2] == ["worktree", "remove"]:
            free.append(hold_lock_is_free(rig.state))
        return real(args, cwd, env)

    monkeypatch.setattr(clean_archive, "run_git", watch)
    _reap(rig, lambda: None)
    assert free == [False]
    assert not rig.wt.exists()


def test_herdr_is_read_without_the_merge_hold_lock(rig: Rig) -> None:
    free: list[bool] = []

    class Watching(Herdr):
        def __call__(self, args: Sequence[str]) -> CommandResult:
            if list(args[1:]) == ["list"]:
                free.append(hold_lock_is_free(rig.state))
            return super().__call__(args)

    _reap(rig, lambda: None, Watching())
    assert free
    assert all(free)


def test_saved_state_records_the_branch_tip(rig: Rig) -> None:
    record = dispatch_worktree.load_worktrees(rig.state)[0]
    _ = git(rig.wt, "checkout", "-q", "--detach")
    before = clean_archive.work_state(record)
    who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    other = git(rig.repo, *who, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "x")
    _ = git(rig.repo, "update-ref", f"refs/heads/{record.branch}", other.strip())
    after = clean_archive.work_state(record)
    assert before is not None
    assert before != after


def test_hold_added_after_the_slow_checks_keeps_the_worktree(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, calls = clean_archive.work_state, list[int]()

    def late(
        record: dispatch_worktree.DispatchWorktree,
    ) -> clean_archive.WorkState | None:
        calls.append(1)
        if len(calls) == 2:  # the removal check, after holds were first read
            _branch_hold(rig.state)
        return real(record)

    monkeypatch.setattr(clean_archive, "work_state", late)
    _reap(rig, lambda: None)
    assert rig.wt.is_dir()
