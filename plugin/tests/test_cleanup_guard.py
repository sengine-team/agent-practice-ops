"""Sweeps keep pending batch members and lock or recheck before removing work."""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    dispatch_worktree,
    host_clean,
    merge_holds,
    verification_batch,
)
from agent_ops.commands import CommandResult, make_runner
from cleanup_worktree_helpers import dw, fake_herdr, git, init_repo, rec, sweep

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

DID = "d-member"
BRANCH = f"dispatch/{DID}"
FAR = 10_000_000_000.0


def _batch(repo: Path) -> verification_batch.Batch:
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    batch.folder.mkdir(parents=True, exist_ok=True)
    return batch


def _plan(repo: Path) -> None:
    _batch(repo).record("planned", dispatch=DID, previous="a", candidate="b")


def _corrupt(repo: Path) -> None:
    _ = (_batch(repo).folder / "ledger.jsonl").write_text("{bad", encoding="utf-8")


def _locked(repo: Path, state: Path) -> bool:
    try:
        with dispatch_worktree.dispatch_lock(repo, state, fail_fast=True):
            return False
    except BlockingIOError:
        return True


def _merged(tmp_path: Path, *, present: str) -> tuple[Path, Path, Path]:
    """A merged dispatch with its ``tree``, only its ``branch``, or ``neither``."""
    state, repo = tmp_path / "state", tmp_path / "repo"
    base = init_repo(repo)
    wt = dw(repo, DID, "work.txt")
    _ = git(repo, "merge", "--ff-only", BRANCH)
    if present != "tree":
        _ = git(repo, "worktree", "remove", str(wt))
    if present == "neither":
        _ = git(repo, "branch", "-D", BRANCH)
    dispatch_worktree.upsert_record(rec(DID, repo, wt, base), state)
    return state, repo, wt


@pytest.mark.parametrize("ledger", [_plan, _corrupt], ids=["pending", "unreadable"])
@pytest.mark.parametrize("present", ["tree", "branch", "neither"])
def test_batch_member_survives_every_sweep(
    tmp_path: Path, present: str, ledger: Callable[[Path], None]
) -> None:
    state, repo, wt = _merged(tmp_path, present=present)
    ledger(repo)
    before = dispatch_worktree.load_worktrees(state)
    result = sweep(state, repo, now=FAR)
    assert result.worktrees_reaped == result.branches_pruned == ()
    assert result.records_closed == ()
    assert dispatch_worktree.load_worktrees(state) == before
    assert wt.is_dir() == (present == "tree")
    assert bool(git(repo, "branch", "--list", BRANCH)) == (present != "neither")


def test_reaped_record_is_written_under_the_repo_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo, _ = _merged(tmp_path, present="tree")
    real, seen = dispatch_worktree.finish_records, list[bool]()

    def finish(ids: frozenset[str], status: str, folder: Path) -> None:
        if ids:
            seen.append(_locked(repo, folder))
            assert status == "reaped"
            real(ids, "reaped", folder)

    monkeypatch.setattr(dispatch_worktree, "finish_records", finish)
    assert sweep(state, repo, now=FAR).worktrees_reaped == (DID,)
    assert seen == [True]
    assert dispatch_worktree.load_worktrees(state)[0].status == "reaped"


def test_record_that_moved_after_removal_stays_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo, wt = _merged(tmp_path, present="tree")
    moved = tmp_path / "returned"
    moved.mkdir()
    real = dispatch_worktree.load_worktrees
    elsewhere = replace(real(state)[0], worktree=str(moved))

    def reread(folder: Path | None = None) -> list[dispatch_worktree.DispatchWorktree]:
        if not wt.exists():
            return [elsewhere]
        return real(folder)

    monkeypatch.setattr(dispatch_worktree, "load_worktrees", reread)
    _ = sweep(state, repo, now=FAR)
    assert real(state)[0].status == "active"


def _host(tmp_path: Path, *, present: bool = True) -> tuple[Path, Path, Path]:
    state = tmp_path / "xdg_state_home" / "agent-ops"
    warm = tmp_path / "warm"
    repo, ws = warm / "proj", tmp_path / "offload" / f"dispatch-{DID}"
    _ = init_repo(repo)
    _ = git(repo, "worktree", "add", "-q", "-b", BRANCH, str(ws))
    old = time.time() - 400 * 3600.0
    os.utime(ws, (old, old))
    if not present:
        shutil.rmtree(ws)
        _ = git(repo, "worktree", "prune")
    state.mkdir(parents=True, exist_ok=True)
    return state, repo, ws


def _clean(
    tmp_path: Path, scanned: Callable[[], object] = lambda: None
) -> host_clean.HostCleanReport:
    empty = fake_herdr()

    def herdr(args: Sequence[str]) -> CommandResult:
        _ = scanned()
        return empty(args)

    cfg = host_clean.HostCleanConfig(
        warm_root=tmp_path / "warm", workspace_roots=(tmp_path / "offload",)
    )
    runners = host_clean.HostCleanRunners(make_runner("git"), herdr, None, lambda: ())
    return host_clean.run_host_clean(cfg, runners, dry_run=False)


def _brief(state: Path) -> None:
    item = briefs.BriefInput("ap", "Stuck", "Why", "blocker", run_id=DID, notify=False)
    _ = briefs.add_brief(item, state_dir=state)


def _hold(state: Path) -> None:
    held = merge_holds.new_hold(BRANCH, "wait", "lead")
    _ = merge_holds.add_hold(held, state_dir=state)


def _bad(state: Path, name: str) -> None:
    path = state / name
    path.parent.mkdir(exist_ok=True)
    _ = path.write_text("{bad", encoding="utf-8")


DOUBTS: dict[str, Callable[[Path, Path], object]] = {
    "pending batch": lambda _s, r: _plan(r),
    "unreadable ledger": lambda _s, r: _corrupt(r),
    "open brief": lambda s, _r: _brief(s),
    "merge hold": lambda s, _r: _hold(s),
    "unreadable briefs": lambda s, _r: _bad(s, "briefs/x.json"),
    "unreadable holds": lambda s, _r: _bad(s, "merge-holds.json"),
    "fence": lambda s, _r: (s / f"retirement-{DID}.json").touch(),
}


@pytest.mark.parametrize("case", DOUBTS)
@pytest.mark.parametrize("present", [True, False], ids=["workspace", "branch"])
def test_host_clean_keeps_doubtful_work(
    tmp_path: Path, case: str, present: bool
) -> None:
    if case == "fence" and not present:
        pytest.skip("a fence is checked per workspace and by host dispatch ids")
    state, repo, ws = _host(tmp_path, present=present)
    _ = DOUBTS[case](state, repo)
    report = _clean(tmp_path)
    assert report.removed == report.branches == []
    assert ws.is_dir() == present
    assert git(repo, "branch", "--list", BRANCH)


def test_host_clean_skips_a_busy_repository(tmp_path: Path) -> None:
    state, repo, ws = _host(tmp_path)
    with dispatch_worktree.dispatch_lock(repo, state):
        report = _clean(tmp_path)
    assert report.removed == report.branches == []
    assert f"{ws}: dispatch lock busy" in report.kept
    assert ws.is_dir()


def test_host_clean_reads_the_ledger_again_under_the_lock(tmp_path: Path) -> None:
    state, repo, ws = _host(tmp_path)
    record = rec(DID, repo, ws, "a")
    report = _clean(tmp_path, lambda: dispatch_worktree.upsert_record(record, state))
    assert report.removed == report.branches == []
    assert ws.is_dir()


def test_host_clean_still_removes_idle_merged_work(tmp_path: Path) -> None:
    _, repo, ws = _host(tmp_path)
    assert _clean(tmp_path).removed == [f"{ws} (proj)"]
    assert not git(repo, "branch", "--list", BRANCH)
