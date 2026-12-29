"""The stale reaper removes a worktree only while everything it saved still holds."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean_archive,
    clean_orphans,
    clean_stale_reap,
    clean_stale_store,
    dispatch_worktree,
    merge_holds,
    verification_batch,
)
from agent_ops.commands import make_runner
from test_clean_stale_kept import Rig, busy
from test_clean_stale_reap import (
    DID,
    Herdr,
    Hooks,
    git,
    record,
    repo_with_worktree,
    row,
    sweep_at,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from pathlib import Path

    from agent_ops.clean_sweep import Sweep

LATE = 1000.0 + clean_orphans.STALE_AGENT_SECONDS


def _state(tmp_path: Path) -> Path:
    return tmp_path / "xdg_state_home" / "agent-ops"


def _reap(
    tmp_path: Path, during_close: Callable[[], object] = lambda: None
) -> tuple[Sweep, Herdr]:
    herdr = Herdr(on_close=during_close)
    for at in (1000.0, LATE):
        sweep = sweep_at(_state(tmp_path), herdr, "uncommitted worktree changes", at)
        clean_stale_reap.reap_stale(sweep, row(tmp_path), Hooks().build())
    return sweep, herdr


def _setup(tmp_path: Path, *, dirty: bool = True) -> Path:
    repo = repo_with_worktree(tmp_path, dirty=dirty, commit=False)
    _state(tmp_path).mkdir(parents=True, exist_ok=True)
    record(_state(tmp_path), repo, tmp_path)
    return repo


def _kept(tmp_path: Path) -> None:
    assert (tmp_path / "wt").is_dir()
    [found] = dispatch_worktree.load_worktrees(_state(tmp_path))
    assert found.status != "reaped"


def _write(path: Path, text: str) -> None:
    _ = path.write_text(text, encoding="utf-8")


def _batch(repo: Path) -> verification_batch.Batch:
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    batch.folder.mkdir(parents=True, exist_ok=True)
    return batch


def _plan(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _batch(repo).record("planned", dispatch=DID, previous="a", candidate="b")


def _commit(tmp_path: Path) -> None:
    _ = git(tmp_path / "wt", "commit", "-qam", "late")


def _hold(tmp_path: Path) -> None:
    held = merge_holds.new_hold(DID, "wait", "lead")
    _ = merge_holds.add_hold(held, state_dir=_state(tmp_path))


def _brief(tmp_path: Path) -> None:
    item = briefs.BriefInput("ap", "Stuck", "Why", "blocker", run_id=DID, notify=False)
    _ = briefs.add_brief(item, state_dir=_state(tmp_path))


def _rerecord(tmp_path: Path) -> None:
    found = dispatch_worktree.load_worktrees(_state(tmp_path))[0]
    changed = replace(found, status="conflict")
    dispatch_worktree.upsert_record(changed, _state(tmp_path))


def _launch(tmp_path: Path, pane: str) -> None:
    folder = _state(tmp_path) / "dispatches"
    folder.mkdir(exist_ok=True)
    _write(folder / f"{DID}.json", f'{{"dispatch_id":"{DID}","pane":"{pane}"}}')


CHANGES: dict[str, Callable[[Path], object]] = {
    "edited tracked file": lambda t: _write(t / "wt" / "a.txt", "again\n"),
    "new file": lambda t: _write(t / "wt" / "late.txt", "late\n"),
    "new commit": _commit,
    "detached": lambda t: git(t / "wt", "checkout", "-q", "--detach"),
    "brief": _brief,
    "merge hold": _hold,
    "fence": lambda t: (_state(t) / f"retirement-{DID}.json").touch(),
    "pending batch": _plan,
    "unreadable ledger": lambda t: _write(
        _batch(t / "repo").folder / "ledger.jsonl", "{bad"
    ),
    "record": _rerecord,
}


@pytest.mark.parametrize("case", CHANGES)
def test_change_after_the_archive_keeps_the_worktree(tmp_path: Path, case: str) -> None:
    _ = _setup(tmp_path)
    sweep, _ = _reap(tmp_path, lambda: CHANGES[case](tmp_path))
    assert "w:1" in sweep.acc.closed
    _kept(tmp_path)
    assert any("kept" in e for e in sweep.acc.errors)


@pytest.mark.parametrize("who", ["agent", "pane", "pane cwd", "no herdr", "process"])
def test_live_work_keeps_the_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    _ = _setup(tmp_path)
    wt = tmp_path / "wt"

    def resume() -> None:
        _launch(tmp_path, "w:9")

    herdr_rows: dict[str, list[dict[str, str]]] = {
        "agent": [{"pane_id": "w:8", "name": f"ao-{DID}"}],
        "pane": [{"pane_id": "w:9"}],
        "pane cwd": [{"pane_id": "w:7", "cwd": str(wt)}],
    }
    if who == "process":
        monkeypatch.setattr("agent_ops.cleanup_git.proc_cwds", lambda: (wt.resolve(),))
    if who == "pane":
        resume()
    herdr = Herdr(live=herdr_rows.get(who, []), listing=who != "no herdr")
    for at in (1000.0, LATE):
        sweep = sweep_at(_state(tmp_path), herdr, "uncommitted worktree changes", at)
        clean_stale_reap.reap_stale(sweep, row(tmp_path), Hooks().build())
    assert herdr.closed
    _kept(tmp_path)


def test_pending_batch_member_is_left_alone(tmp_path: Path) -> None:
    repo = _setup(tmp_path)
    _plan(tmp_path)
    sweep, herdr = _reap(tmp_path)
    assert herdr.closed == []
    assert sweep.acc.closed == {}
    assert not git(repo, "for-each-ref", "refs/archive/")
    _kept(tmp_path)


def test_busy_repository_lock_is_skipped(tmp_path: Path) -> None:
    repo = _setup(tmp_path)
    with dispatch_worktree.dispatch_lock(repo, _state(tmp_path)):
        sweep, _ = _reap(tmp_path)
    assert any("dispatch lock busy" in e for e in sweep.acc.errors)
    _kept(tmp_path)


def test_failed_removal_leaves_the_record_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _setup(tmp_path)
    real = clean_archive.run_git

    def refuse(
        args: list[str], cwd: str, env: dict[str, str] | None = None
    ) -> str | None:
        if args[:2] == ["worktree", "remove"]:
            return None
        return real(args, cwd, env)

    monkeypatch.setattr(clean_archive, "run_git", refuse)
    sweep, _ = _reap(tmp_path)
    assert any("could not remove" in e for e in sweep.acc.errors)
    _kept(tmp_path)


def test_worktree_detached_before_saving_is_kept(tmp_path: Path) -> None:
    _ = _setup(tmp_path)
    _ = git(tmp_path / "wt", "checkout", "-q", "--detach")
    sweep, _ = _reap(tmp_path)
    assert any("not on its branch" in e for e in sweep.acc.errors)
    _kept(tmp_path)


def test_file_written_while_waiting_for_the_hold_lock_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    real = merge_holds.hold_lock

    def late(path: Path) -> AbstractContextManager[None]:
        _ = (rig.wt / "late.txt").write_text("late", encoding="utf-8")
        return real(path)

    monkeypatch.setattr(merge_holds, "hold_lock", late)
    _ = rig.close()
    assert (rig.wt / "late.txt").is_file()


def test_corrupt_store_is_preserved_and_alerted_once(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    _ = (rig.state / "clean-stale-kept.json").write_text("{bad", encoding="utf-8")
    herdr = Herdr()
    for _ in range(3):
        found = sweep_at(rig.state, herdr, "uncommitted worktree changes", rig.at)
        clean_stale_reap.reap_stale(found, row(rig.tmp), rig.hooks.build())
        rig.at += clean_orphans.STALE_AGENT_SECONDS
    assert herdr.closed == []
    clean_stale_store.put(rig.state, DID, None)
    assert (rig.state / "clean-stale-kept.json").read_text(encoding="utf-8") == "{bad"
    assert [division for division, _, _ in rig.hooks.notices] == ["oversee"]


def test_damaged_brief_file_raises_one_alert_per_damage(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    path = rig.state / "briefs" / "other.json"
    path.parent.mkdir(exist_ok=True)
    for _ in range(2):
        _ = path.write_text("{bad", encoding="utf-8")
        rig.again()
        rig.again()
        _ = path.write_text("[]", encoding="utf-8")
        rig.again()
    assert [division for division, _, _ in rig.hooks.notices] == ["oversee"] * 2
    assert all(str(path) in body for _, _, body in rig.hooks.notices)


def test_waits_for_an_exiting_process_without_the_hold_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    free = busy(monkeypatch, rig, [2])
    assert rig.close() == []
    assert free == [True, True]
    assert not rig.wt.exists()
    assert rig.status() == "reaped"


@pytest.mark.parametrize(
    ("name", "kept"),
    [("offload-returns.json", False), ("dispatch-worktrees.json", True)],
)
def test_only_the_record_store_keeps_a_worktree_during_a_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, kept: bool
) -> None:
    rig = Rig(tmp_path)
    real = merge_holds.hold_lock

    def breaks(path: Path) -> AbstractContextManager[None]:
        _ = (rig.state / name).write_text("[1", encoding="utf-8")
        return real(path)

    monkeypatch.setattr(merge_holds, "hold_lock", breaks)
    _ = rig.close()
    assert rig.wt.is_dir() is kept
    if not kept:
        [found] = dispatch_worktree.load_worktrees(rig.state)
        assert found.status == "reaped"
