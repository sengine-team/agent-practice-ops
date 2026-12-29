"""A worktree kept after its pane closed is retried, and the lead hears once."""

from __future__ import annotations

import fcntl
from dataclasses import replace
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import (
    briefs,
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

    from agent_ops.dispatch_worktree import WorktreeStatus

STEP = clean_orphans.STALE_AGENT_SECONDS
STORE = "clean-stale-kept.json"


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

    def refs(self) -> list[str]:
        listed = git(self.repo, "for-each-ref", "--format=%(refname)", "refs/archive/")
        return listed.split()

    def archived(self, name: str) -> list[str]:
        found = [git(self.repo, "ls-tree", "--name-only", r) for r in self.refs()]
        return [tree for tree in found if name in tree.split()]


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    monkeypatch.setattr("agent_ops.clean_stale_guard.EXIT_WAIT_SECONDS", 0.2)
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


def busy(monkeypatch: pytest.MonkeyPatch, rig: Rig, times: list[int]) -> list[bool]:
    free: list[bool] = []

    def cwds() -> tuple[Path, ...]:
        if times[0] <= 0:
            return ()
        times[0] -= 1
        free.append(hold_lock_is_free(rig.state))
        return (rig.wt.resolve(),)

    monkeypatch.setattr("agent_ops.cleanup_git.proc_cwds", cwds)
    return free


def _kept_after_process(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    _ = busy(monkeypatch, rig, left := [10_000])
    assert rig.close()
    return left


def test_process_that_stays_is_retried_and_noticed_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _kept_after_process(rig, monkeypatch)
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


def _still_kept(rig: Rig, status: str = "active") -> None:
    rig.again()
    rig.again()
    assert rig.wt.is_dir()
    assert rig.status() == status


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", v)
        for v in ["conflict", "failed", "returned", "merged", "reaped", "reverted"]
    ]
    + [("branch", "other"), ("worktree", "/elsewhere")],
)
def test_retry_drops_an_entry_whose_record_moved(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> None:
    left = _kept_after_process(rig, monkeypatch)
    found = dispatch_worktree.load_worktrees(rig.state)[0]
    status = cast("WorktreeStatus", value if field == "status" else found.status)
    changed = replace(
        found,
        status=status,
        branch=value if field == "branch" else found.branch,
        worktree=value if field == "worktree" else found.worktree,
    )
    dispatch_worktree.upsert_record(changed, rig.state)
    left[0] = 0
    _still_kept(rig, status)
    assert len(rig.hooks.notices) == 1  # dropped without another report


@pytest.mark.parametrize("claim", ["brief", "hold", "late hold"])
def test_released_claim_does_not_retry(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, claim: str
) -> None:
    undo: list[Callable[[], object]] = []

    def add() -> None:
        if claim != "brief":
            held = merge_holds.new_hold(DID, "wait", "lead")
            _ = merge_holds.add_hold(held, state_dir=rig.state)
            undo.append(
                lambda: merge_holds.release_hold(
                    held.id, {}, "done", state_dir=rig.state
                )
            )
            return
        item = briefs.BriefInput("ap", "S", "W", "blocker", run_id=DID, notify=False)
        found = briefs.add_brief(item, state_dir=rig.state)
        undo.append(lambda: briefs.resolve_brief(found.id, state_dir=rig.state))

    if claim == "late hold":  # claimed only after a process kept the tree
        left = _kept_after_process(rig, monkeypatch)
        add()
        rig.again()
        left[0] = 0
    else:
        _ = rig.close(add)
    _ = undo[0]()
    _still_kept(rig)
    assert len(rig.hooks.notices) == 1 + (claim == "late hold")


def test_entry_is_stored_before_the_close_and_survives_interruption(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(_tree: Path) -> None:
        raise TimeoutError

    seen: list[str] = []
    with monkeypatch.context() as broken:
        broken.setattr("agent_ops.clean_stale_guard.wait_for_exit", interrupt)
        with pytest.raises(TimeoutError):
            _ = rig.close(
                lambda: seen.append((rig.state / STORE).read_text(encoding="utf-8"))
            )
    assert DID in seen[0]
    _still_kept(rig)
    [(_, _, body)] = rig.hooks.notices
    assert f"refs/archive/dispatch/{DID}/" in body


def test_unreadable_state_stops_archiving(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = busy(monkeypatch, rig, left := [10_000])
    _ = rig.close(
        lambda: git(rig.repo, "update-ref", "-d", f"refs/heads/dispatch/{DID}")
    )
    left[0] = 0
    before = rig.refs()
    for _ in range(6):
        rig.again()
    assert rig.refs() == before
    assert rig.wt.is_dir()
    assert "cannot be read" in rig.hooks.notices[1][2]


def test_changed_tree_is_saved_once_and_never_removed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _kept_after_process(rig, monkeypatch)
    _ = (rig.wt / "late.txt").write_text("late", encoding="utf-8")
    left[0] = 0
    _still_kept(rig)
    _still_kept(rig)
    assert len(rig.refs()) == 2
    assert len(rig.archived("late.txt")) == 1
    bodies = [body for _, _, body in rig.hooks.notices]
    assert len(bodies) == 2
    assert any(ref in bodies[1] for ref in rig.refs() if ref not in bodies[0])


def _notify_only(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, up: list[str]
) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    def notify(division: str, _key: str, body: str) -> bool:
        if division not in up:
            return False
        sent.append((division, body))
        return True

    build = rig.hooks.build
    monkeypatch.setattr(rig.hooks, "build", lambda: replace(build(), notify=notify))
    return sent


@pytest.mark.parametrize("stays", [0, 10_000], ids=["removed", "kept"])
def test_notice_that_did_not_send_is_tried_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, stays: int
) -> None:
    _ = busy(monkeypatch, rig, [stays])
    up: list[str] = []
    sent = _notify_only(rig, monkeypatch, up)
    _ = rig.close()
    rig.again()
    up.append("oversee")
    rig.again()
    rig.again()
    [(_, body)] = sent
    assert rig.refs()[0] in body
    assert rig.wt.is_dir() == bool(stays)


def test_second_pane_kept_for_the_same_dispatch_adds_no_notice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _kept_after_process(rig, monkeypatch)
    assert rig.close()
    assert len(rig.hooks.notices) == 1
