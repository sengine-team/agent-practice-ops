"""A worktree kept after its pane closed is retried, and the lead hears once."""

from __future__ import annotations

import fcntl
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean_archive,
    clean_orphans,
    clean_stale_reap,
    dispatch_worktree,
    merge_holds,
)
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
    from pathlib import Path

STEP = clean_orphans.STALE_AGENT_SECONDS


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp: Path = tmp_path
        self.state: Path = tmp_path / "xdg_state_home" / "agent-ops"
        self.repo: Path = repo_with_worktree(tmp_path, dirty=True, commit=False)
        self.wt: Path = tmp_path / "wt"
        self.hooks: Hooks = Hooks()
        self.state.mkdir(parents=True, exist_ok=True)
        record(self.state, self.repo, tmp_path)
        self.at: float = 1000.0

    def close(self, during: Callable[[], object] = lambda: None) -> list[str]:
        herdr = Herdr(on_close=during)
        errors: list[str] = []
        for _ in range(2):
            sweep = sweep_at(self.state, herdr, "uncommitted worktree changes", self.at)
            clean_stale_reap.reap_stale(sweep, row(self.tmp), self.hooks.build())
            errors.extend(sweep.acc.errors)
            self.at += STEP
        assert herdr.closed
        return errors

    def again(self) -> None:
        sweep = sweep_at(self.state, Herdr(), "held", self.at)
        clean_stale_reap.reap_stale(sweep, [], self.hooks.build())
        self.at += STEP

    def status(self) -> str:
        return dispatch_worktree.load_worktrees(self.state)[0].status

    def archived(self, name: str) -> list[str]:
        refs = git(self.repo, "for-each-ref", "--format=%(refname)", "refs/archive/")
        found = [git(self.repo, "ls-tree", "--name-only", r) for r in refs.split()]
        return [tree for tree in found if name in tree.split()]


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    monkeypatch.setattr(
        "agent_ops.clean_stale_guard.EXIT_WAIT_SECONDS", 0.2, raising=False
    )
    return Rig(tmp_path)


def hold_lock_is_free(state: Path) -> bool:
    store = merge_holds.store_path(state)
    with (store.parent / f"{store.name}.lock").open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return True


def _busy(monkeypatch: pytest.MonkeyPatch, rig: Rig, times: list[int]) -> list[bool]:
    free: list[bool] = []

    def cwds() -> tuple[Path, ...]:
        if times[0] <= 0:
            return ()
        times[0] -= 1
        free.append(hold_lock_is_free(rig.state))
        return (rig.wt.resolve(),)

    monkeypatch.setattr("agent_ops.cleanup_git.proc_cwds", cwds)
    return free


def test_waits_for_an_exiting_process_without_the_hold_lock(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    free = _busy(monkeypatch, rig, [2])
    assert rig.close() == []
    assert free == [True, True]
    assert not rig.wt.exists()
    assert rig.status() == "reaped"


def test_process_that_stays_is_retried_and_noticed_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = [10_000]
    _ = _busy(monkeypatch, rig, left)
    assert rig.close()
    rig.again()
    rig.again()
    [(division, key, body)] = rig.hooks.notices
    assert (division, key) == ("agent-practice", f"clean-reap-kept:{DID}")
    assert f"refs/archive/dispatch/{DID}/" in body
    assert rig.wt.is_dir()
    left[0] = 0
    rig.again()
    assert not rig.wt.exists()
    assert rig.status() == "reaped"


def test_change_after_saving_is_saved_again_before_removal(rig: Rig) -> None:
    late = rig.wt / "late.txt"
    _ = rig.close(lambda: late.write_text("late\n", encoding="utf-8"))
    assert not rig.archived("late.txt")
    rig.again()
    assert rig.wt.is_dir(), "a changed tree waits one more sweep"
    assert rig.archived("late.txt")
    rig.again()
    assert not rig.wt.exists()
    keys = [key for _, key, _ in rig.hooks.notices]
    assert keys.count(f"clean-reap-kept:{DID}") == 1


def test_resolved_brief_lets_the_retry_remove(rig: Rig) -> None:
    item = briefs.BriefInput("ap", "Stuck", "Why", "blocker", run_id=DID, notify=False)
    found: list[str] = []
    _ = rig.close(lambda: found.append(briefs.add_brief(item, state_dir=rig.state).id))
    rig.again()
    assert rig.wt.is_dir()
    _ = briefs.resolve_brief(found[0], state_dir=rig.state)
    rig.again()
    assert not rig.wt.exists()


def test_failed_removal_is_retried(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    real, fail = clean_archive.run_git, [True]

    def refuse(
        args: list[str], cwd: str, env: dict[str, str] | None = None
    ) -> str | None:
        if fail[0] and args[:2] == ["worktree", "remove"]:
            return None
        return real(args, cwd, env)

    monkeypatch.setattr(clean_archive, "run_git", refuse)
    assert rig.close()
    assert len(rig.hooks.notices) == 1
    fail[0] = False
    rig.again()
    assert not rig.wt.exists()


def test_damaged_brief_file_raises_one_alert_per_damage(rig: Rig) -> None:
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


def test_notice_that_did_not_send_is_tried_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _busy(monkeypatch, rig, [10_000])
    sent: list[str] = []

    def notify(_division: str, key: str, _body: str) -> bool:
        sent.append(key)
        return len(sent) > 1

    build = rig.hooks.build
    monkeypatch.setattr(rig.hooks, "build", lambda: replace(build(), notify=notify))
    assert rig.close()
    for _ in range(3):
        rig.again()
    assert sent == [f"clean-reap-kept:{DID}"] * 2


def test_second_pane_kept_for_the_same_dispatch_adds_no_notice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _busy(monkeypatch, rig, [10_000])
    assert rig.close()
    assert rig.close()
    assert len(rig.hooks.notices) == 1
