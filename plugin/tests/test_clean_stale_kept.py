"""A worktree kept after its pane closed is retried, and the lead hears once."""

from __future__ import annotations

import fcntl
import os
from dataclasses import replace
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import (
    briefs,
    clean_archive,
    clean_orphans,
    clean_stale_reap,
    clean_stale_save,
    clean_stale_store,
    dispatch_worktree,
    dispatch_worktree_finish,
    merge_holds,
)
from agent_ops.commands import TIMED_OUT, CommandResult, make_runner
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
    from collections.abc import Callable, Sequence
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
    assert division == "agent-practice"
    assert key.startswith(f"clean-reap:{DID}:")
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
        raise KeyboardInterrupt

    seen: list[str] = []
    with monkeypatch.context() as broken:
        broken.setattr("agent_ops.clean_stale_guard.wait_for_exit", interrupt)
        with pytest.raises(KeyboardInterrupt):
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

    keys = set[tuple[str, str]]()

    def notify(division: str, key: str, body: str) -> bool:
        if division not in up:
            return False
        if (division, key) not in keys:
            keys.add((division, key))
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


class Closing(Herdr):
    """Answers ``pane close`` with a failure."""

    def __init__(self, code: int) -> None:
        super().__init__()
        self.code: int = code

    def __call__(self, args: Sequence[str]) -> CommandResult:
        result = super().__call__(args)
        closing = list(args[:2]) == ["pane", "close"]
        return CommandResult(self.code, "", "no") if closing else result


def _refused(rig: Rig, code: int) -> None:
    herdr = Closing(code)
    for _ in range(2):
        sweep = sweep_at(rig.state, herdr, "uncommitted worktree changes", rig.at)
        clean_stale_reap.reap_stale(sweep, row(rig.tmp), rig.hooks.build())
        rig.at += STEP
    assert herdr.closed


def test_refused_close_restores_the_tree_awaiting_retry(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _kept_after_process(rig, monkeypatch)
    _refused(rig, 1)
    left[0] = 0
    rig.again()
    assert not rig.wt.exists()


def test_close_that_timed_out_is_still_reported(rig: Rig) -> None:
    _refused(rig, TIMED_OUT)
    rig.again()
    assert rig.refs()[0] in rig.hooks.notices[0][2]


def test_an_unsent_notice_outlives_a_later_report(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = busy(monkeypatch, rig, [10_000])
    up: list[str] = []
    sent = _notify_only(rig, monkeypatch, up)
    _ = rig.close()
    first = rig.refs()[0]
    _ = (rig.wt / "late.txt").write_text("late", encoding="utf-8")
    _ = rig.close()
    up.append("oversee")
    rig.again()
    assert first in " ".join(body for _, body in sent)


def test_a_sweep_that_overlaps_another_leaves_the_stale_panes(rig: Rig) -> None:
    lines: list[str] = []

    def overlap() -> None:
        sweep = sweep_at(rig.state, Herdr(), "held", rig.at)
        clean_stale_reap.reap_stale(sweep, [], rig.hooks.build())
        lines.extend(sweep.acc.dirty_lines)

    assert rig.close(overlap) == []
    assert any("another sweep" in line for line in lines)
    [(_, _, body)] = rig.hooks.notices
    assert "did not finish" not in body


@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_busy_dispatch_lock_is_retried_unless_also_claimed(
    rig: Rig, held: bool
) -> None:
    lock = dispatch_worktree.dispatch_lock(rig.repo, rig.state, fail_fast=True)

    def take() -> None:
        _ = lock.__enter__()
        if held:
            hold = merge_holds.new_hold(DID, "wait", "lead")
            _ = merge_holds.add_hold(hold, state_dir=rig.state)

    assert rig.close(take)
    _ = lock.__exit__(None, None, None)
    for hold in merge_holds.load_holds(rig.state):
        _ = merge_holds.release_hold(hold.id, {}, "done", state_dir=rig.state)
    rig.again()
    assert rig.wt.is_dir() == held


def test_retry_that_raises_is_alerted_once_and_skipped(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _kept_after_process(rig, monkeypatch)
    left[0] = 0

    def broken(_record: object) -> None:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(clean_archive, "work_state", broken)
        rig.again()
        rig.again()
    assert [d for d, _, _ in rig.hooks.notices] == ["agent-practice", "oversee"]
    rig.again()
    assert not rig.wt.exists()


def test_unreadable_store_skips_retries_until_repaired(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _kept_after_process(rig, monkeypatch)
    left[0] = 0
    saved = (rig.state / STORE).read_text(encoding="utf-8")
    _ = (rig.state / STORE).write_text("{bad", encoding="utf-8")
    sweep = sweep_at(rig.state, Herdr(), "held", rig.at)
    clean_stale_reap.reap_stale(sweep, [], rig.hooks.build())
    assert any("unreadable" in error for error in sweep.acc.errors)
    assert rig.wt.is_dir()
    assert "recorded dispatch worktree" in rig.hooks.notices[-1][2]
    _ = (rig.state / STORE).write_text(saved, encoding="utf-8")
    rig.again()
    assert not rig.wt.exists()


def test_close_that_keeps_timing_out_reuses_the_ref_and_notices_once(rig: Rig) -> None:
    for _ in range(4):
        _refused(rig, TIMED_OUT)
    [ref] = rig.refs()
    [(_, _, body)] = rig.hooks.notices
    assert ref in body
    _ = (rig.wt / "late.txt").write_text("late", encoding="utf-8")
    for _ in range(3):
        _refused(rig, TIMED_OUT)
    assert len(rig.refs()) == len(rig.hooks.notices) == len(("first", "changed"))
    assert all(any(r in body for _, _, body in rig.hooks.notices) for r in rig.refs())
    assert rig.close() == []
    assert not rig.wt.exists()


def test_close_that_keeps_timing_out_does_not_grow_an_unsent_notice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    up: list[str] = []
    sent = _notify_only(rig, monkeypatch, up)
    for _ in range(4):
        _refused(rig, TIMED_OUT)
    up.append("oversee")
    rig.again()
    rig.again()
    [(_, body)] = sent
    assert body.count(rig.refs()[0]) == 1


def test_timed_out_entry_is_dropped_once_the_record_moves(rig: Rig) -> None:
    _refused(rig, TIMED_OUT)
    dispatch_worktree.finish_records(DID, "reaped", rig.state)
    rig.again()
    rig.again()
    assert DID not in (rig.state / STORE).read_text(encoding="utf-8")
    assert len(rig.hooks.notices) == 1


def test_refused_close_reports_the_ref_it_saved_once(rig: Rig) -> None:
    for _ in range(3):
        _refused(rig, 1)
    rig.again()
    [ref] = rig.refs()
    [(_, _, body)] = rig.hooks.notices
    assert ref in body


def _bodies(rig: Rig) -> str:
    return " ".join(body for _, _, body in rig.hooks.notices)


def _close_changing_the_tree(rig: Rig) -> None:
    late = rig.wt / "during.txt"
    _ = rig.close(lambda: late.write_text("late", encoding="utf-8"))


def test_report_after_a_delivered_timeout_is_sent_under_its_own_key(rig: Rig) -> None:
    _refused(rig, TIMED_OUT)
    rig.again()
    _close_changing_the_tree(rig)
    [first, second] = rig.hooks.notices
    assert all((first[1], second[1]))
    assert first[1] != second[1]
    assert "changed since it was saved" in second[2]
    assert DID not in (rig.state / STORE).read_text(encoding="utf-8")


def test_a_later_report_carries_the_unsent_timeout_notice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    up: list[str] = []
    sent = _notify_only(rig, monkeypatch, up)
    for _ in range(2):
        _refused(rig, TIMED_OUT)
    _close_changing_the_tree(rig)
    up.append("oversee")
    rig.again()
    text = " ".join(body for _, body in sent)
    assert "did not finish closing" in text
    assert "changed since it was saved" in text


def test_removal_after_a_timeout_leaves_no_entry(rig: Rig) -> None:
    _refused(rig, TIMED_OUT)
    # One sweep: a second one would drop a left-over entry and hide it.
    sweep = sweep_at(rig.state, Herdr(), "uncommitted worktree changes", rig.at)
    clean_stale_reap.reap_stale(sweep, row(rig.tmp), rig.hooks.build())
    assert not rig.wt.exists()
    assert DID not in (rig.state / STORE).read_text(encoding="utf-8")


def test_timeout_with_nothing_to_save_is_still_reported(rig: Rig) -> None:
    _ = git(rig.wt, "checkout", "-q", "a.txt")
    (rig.wt / "new.txt").unlink()
    _refused(rig, TIMED_OUT)
    rig.again()
    assert rig.refs() == []
    assert "did not finish closing" in _bodies(rig)


@pytest.mark.parametrize("damage", ["deleted", "repointed"])
def test_a_ref_that_no_longer_holds_the_work_is_saved_again(
    rig: Rig, damage: str
) -> None:
    _refused(rig, TIMED_OUT)
    [ref] = rig.refs()
    moved = ["-d", ref] if damage == "deleted" else [ref, "HEAD"]
    _ = git(rig.repo, "update-ref", *moved)
    _refused(rig, TIMED_OUT)
    assert rig.archived("new.txt")


def test_detached_head_does_not_save_a_new_ref_every_sweep(rig: Rig) -> None:
    _ = git(rig.wt, "checkout", "-q", "a.txt")
    (rig.wt / "new.txt").unlink()
    _ = (rig.repo / "a.txt").write_text("kept\n", encoding="utf-8")
    _ = git(rig.wt, "commit", "-q", "--allow-empty", "-m", "on the branch")
    _ = (rig.wt / "b.txt").write_text("b\n", encoding="utf-8")
    _ = git(rig.wt, "add", "b.txt")
    _ = git(rig.wt, "commit", "-q", "-m", "work")
    _ = git(rig.wt, "checkout", "-q", "--detach")
    _ = git(rig.wt, "commit", "-q", "--allow-empty", "-m", "detached")
    _ = (rig.wt / "c.txt").write_text("c\n", encoding="utf-8")
    _ = git(rig.wt, "add", "c.txt")
    _ = git(rig.wt, "commit", "-q", "-m", "detached work")
    for _ in range(3):
        _refused(rig, TIMED_OUT)
    assert len(rig.refs()) == 1


def test_timed_out_close_keeps_the_retry(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _kept_after_process(rig, monkeypatch)
    _refused(rig, TIMED_OUT)
    left[0] = 0
    rig.again()
    assert not rig.wt.exists()


def test_a_changed_state_under_the_same_ref_is_recorded(rig: Rig) -> None:
    rec = dispatch_worktree.load_worktrees(rig.state)[0]
    first = clean_archive.WorkState("h", "1", "1", "t", "")
    later = replace(first, head="2")
    _ = clean_stale_store.begin(rig.state, rec, "", first)
    assert clean_stale_store.begin(rig.state, rec, "", later).saved == later


def test_force_added_ignored_file_is_archived(rig: Rig) -> None:
    _ = (rig.repo / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
    _ = (rig.wt / "forced.log").write_text("only copy\n", encoding="utf-8")
    _ = git(rig.wt, "add", "-f", "forced.log")
    assert rig.close() == []
    assert not rig.wt.exists()
    assert rig.archived("forced.log")


def _forced(rig: Rig, *names: str) -> None:
    """Force-add files that the repository ignores."""
    _ = (rig.repo / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
    for name in names:
        (rig.wt / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (rig.wt / name).write_text("only copy\n", encoding="utf-8")
    _ = git(rig.wt, "--literal-pathspecs", "add", "-f", "--", *names)


def _tree_names(rig: Rig) -> str:
    [ref] = rig.refs()
    return git(rig.repo, "ls-tree", "-r", "--name-only", ref)


def test_force_added_name_that_is_not_utf8_is_archived(rig: Rig) -> None:
    _forced(rig, os.fsdecode(b"bad\xff.log"))
    assert rig.close() == []
    assert "bad\\377.log" in _tree_names(rig)


def test_force_added_list_longer_than_an_argument_list_is_archived(rig: Rig) -> None:
    _ = (rig.repo / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
    for number in range(11_000):
        (rig.wt / f"{number:0>200}.log").touch()
    _ = git(rig.wt, "add", "-f", ".")
    assert rig.close() == []
    assert f"{10_999:0>200}.log" in _tree_names(rig)


def test_force_added_name_is_not_read_as_a_pattern(rig: Rig) -> None:
    _forced(rig, "*.log")
    (rig.wt / "node_modules").mkdir()
    _ = (rig.wt / "node_modules/x.log").write_text("cache\n", encoding="utf-8")
    assert rig.close() == []
    assert "node_modules" not in _tree_names(rig)


def test_force_added_file_under_a_new_symlink_does_not_block_archiving(
    rig: Rig,
) -> None:
    _forced(rig, "dir/forced.log")
    elsewhere = rig.tmp / "elsewhere"
    _ = (rig.wt / "dir").rename(elsewhere)
    (rig.wt / "dir").symlink_to(elsewhere)
    assert rig.close() == []
    assert not rig.wt.exists()
    assert rig.archived("new.txt")


def _becomes_a_folder(rig: Rig) -> Path:
    (rig.wt / "dir/forced.log").unlink()
    (rig.wt / "dir/forced.log").mkdir()
    return rig.wt / "dir/forced.log/inner.log"


def _moves_behind_a_link(rig: Rig) -> Path:
    _ = (rig.wt / "dir").rename(rig.wt / "moved")
    (rig.wt / "dir").symlink_to("moved")
    return rig.wt / "moved/forced.log"


def _is_deleted(rig: Rig) -> Path:
    (rig.wt / "dir/forced.log").unlink()
    return rig.wt / "new.txt"


@pytest.mark.parametrize(
    "change", [_becomes_a_folder, _moves_behind_a_link, _is_deleted]
)
def test_a_force_added_path_that_cannot_be_archived_keeps_the_tree(
    rig: Rig, change: Callable[[Rig], Path]
) -> None:
    _forced(rig, "dir/forced.log")
    survivor = change(rig)
    _ = survivor.write_text("only copy\n", encoding="utf-8")
    herdr = Herdr()
    for _ in range(4):
        sweep = sweep_at(rig.state, herdr, "uncommitted worktree changes", rig.at)
        clean_stale_reap.reap_stale(sweep, row(rig.tmp), rig.hooks.build())
        rig.at += STEP
    assert herdr.closed == []
    assert survivor.read_text(encoding="utf-8") == "only copy\n"
    [(division, _, body)] = rig.hooks.notices
    assert division == "agent-practice"
    assert "dir/forced.log" in body


def test_a_path_that_stops_being_archivable_during_the_close_is_named(
    rig: Rig,
) -> None:
    _forced(rig, "dir/forced.log")
    _ = rig.close(lambda: _becomes_a_folder(rig).write_text("x", encoding="utf-8"))
    assert rig.wt.is_dir()
    assert "dir/forced.log" in _bodies(rig)


def test_a_notice_that_raises_does_not_stop_the_sweep(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        msg = "cannot"
        raise OSError(msg)

    monkeypatch.setattr("agent_ops.clean_stale_save.save", broken)
    hooks = replace(rig.hooks.build(), notify=broken)
    for _ in range(2):
        sweep = sweep_at(rig.state, Herdr(), "uncommitted worktree changes", rig.at)
        clean_stale_reap.reap_stale(sweep, row(rig.tmp), hooks)
        rig.at += STEP
    assert "w:1" in clean_orphans.load_tracker(rig.state)


def test_a_tree_that_fails_to_archive_does_not_stop_the_sweep(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        msg = "cannot archive"
        raise RuntimeError(msg)

    monkeypatch.setattr("agent_ops.clean_stale_save.save", broken)
    herdr = Herdr()
    rows = [*row(rig.tmp), {**row(rig.tmp)[0], "pane_id": "w:2"}]
    for _ in range(2):
        sweep = sweep_at(rig.state, herdr, "uncommitted worktree changes", rig.at)
        sweep.acc.hold.hold_pane("w:2", clean_stale_reap.LIVE_CHILD)
        clean_stale_reap.reap_stale(sweep, rows, rig.hooks.build())
        rig.at += STEP
    assert herdr.closed == ["w:2"]
    assert any(error.startswith("w:1:") for error in sweep.acc.errors)
    assert rig.wt.is_dir()
    assert "w:1" in clean_orphans.load_tracker(rig.state)
    assert len(rig.hooks.notices) == 1


def test_damaged_brief_file_rewritten_while_damaged_alerts_once(rig: Rig) -> None:
    path = rig.state / "briefs" / "other.json"
    path.parent.mkdir(exist_ok=True)
    for text in ("{bad", "{worse"):
        _ = path.write_text(text, encoding="utf-8")
        rig.again()
    assert len(rig.hooks.notices) == 1


def _failures(rig: Rig) -> list[str]:
    return [b for _, k, b in rig.hooks.notices if k.startswith("clean-reap-failed:")]


def _sweep(rig: Rig, *, dry_run: bool = False) -> None:
    sweep = sweep_at(
        rig.state, Herdr(), "uncommitted worktree changes", rig.at, dry_run=dry_run
    )
    clean_stale_reap.reap_stale(sweep, row(rig.tmp), rig.hooks.build())
    rig.at += STEP


def _failing(monkeypatch: pytest.MonkeyPatch, *errors: Exception) -> None:
    queue = list(errors)

    def broken(*_args: object) -> None:
        raise queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr("agent_ops.clean_stale_save.save", broken)


def test_dry_run_sends_nothing_when_the_preview_fails(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        msg = "no preview"
        raise OSError(msg)

    monkeypatch.setattr("agent_ops.clean_stale_save.preview", broken)
    _sweep(rig)  # starts the five-minute clock
    for _ in range(3):
        _sweep(rig, dry_run=True)
    assert rig.hooks.notices == []


def test_failure_notice_names_the_dispatch_and_error_and_ignores_temp_names(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = [OSError(28, "No space left", f"/tmp/agent-ops-archive-{n}") for n in "abc"]
    _failing(monkeypatch, *gone)
    for _ in range(4):
        _sweep(rig)
    [(_, _, body)] = rig.hooks.notices
    assert DID in body
    assert "No space left" in body
    assert "agent-ops-archive-" not in body


def test_a_new_error_and_a_recurrence_after_success_are_sent(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as broken:
        _failing(broken, RuntimeError("first"))
        _sweep(rig)
        _sweep(rig)
        _failing(broken, RuntimeError("second"))
        _sweep(rig)
    assert len(_failures(rig)) == len(("first", "second"))
    _sweep(rig, dry_run=True)
    herdr = Closing(1)  # saves the work and leaves the pane: the failure is over
    sweep = sweep_at(rig.state, herdr, "uncommitted worktree changes", rig.at)
    clean_stale_reap.reap_stale(sweep, row(rig.tmp), rig.hooks.build())
    rig.at += STEP
    _ = (rig.wt / "more.txt").write_text("more", encoding="utf-8")
    _failing(monkeypatch, RuntimeError("second"))
    _sweep(rig)
    assert len(_failures(rig)) == len(("first", "second", "second again"))


def test_unreadable_state_on_retry_names_the_path(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forced(rig, "dir/forced.log")
    left = _kept_after_process(rig, monkeypatch)
    _ = _becomes_a_folder(rig)
    left[0] = 0
    rig.again()
    assert "its state cannot be read" in _bodies(rig)
    assert "dir/forced.log" in _bodies(rig)


def _commits_ignored(rig: Rig) -> None:
    _forced(rig, "dir/forced.log")
    _ = git(rig.wt, "commit", "-q", "-m", "ignored")


@pytest.mark.parametrize("skip_worktree", [False, True])
def test_removing_a_committed_ignored_file_does_not_keep_the_tree(
    rig: Rig, *, skip_worktree: bool
) -> None:
    _commits_ignored(rig)
    if skip_worktree:
        _ = git(rig.wt, "update-index", "--skip-worktree", "dir/forced.log")
    (rig.wt / "dir/forced.log").unlink()
    assert rig.close() == []
    assert not rig.wt.exists()


def test_a_staged_change_to_a_deleted_ignored_file_keeps_the_tree(rig: Rig) -> None:
    _commits_ignored(rig)
    _ = (rig.wt / "dir/forced.log").write_text("staged only", encoding="utf-8")
    _ = git(rig.wt, "add", "-f", "dir/forced.log")
    (rig.wt / "dir/forced.log").unlink()
    _sweep(rig)
    _sweep(rig)
    assert rig.wt.is_dir()
    assert "dir/forced.log" in _bodies(rig)


def _ignores(rig: Rig, *names: str, size: int = 8) -> None:
    _ = (rig.repo / ".git" / "info" / "exclude").write_text(
        "*.log\n.env\nnode_modules/\nbuild/\n", encoding="utf-8"
    )
    for name in names:
        (rig.wt / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (rig.wt / name).write_text("s" * size, encoding="utf-8")


@pytest.mark.parametrize("dirty", [True, False])
def test_small_ignored_files_are_archived_and_named(rig: Rig, *, dirty: bool) -> None:
    if not dirty:
        _ = git(rig.wt, "checkout", "-q", "a.txt")
        (rig.wt / "new.txt").unlink()
    _ignores(rig, ".env", "sub/notes.log", "node_modules/x.log", "build/out.log")
    assert rig.close() == []
    assert not rig.wt.exists()
    names = _tree_names(rig)
    assert ".env" in names
    assert "sub/notes.log" in names
    assert "node_modules" not in names
    assert "build/" not in names
    assert ".env" in _bodies(rig)
    assert "sub/notes.log" in _bodies(rig)


def test_large_ignored_files_keep_the_tree_and_report_once(rig: Rig) -> None:
    _ignores(rig, "big.log", size=10_000_001)
    for _ in range(4):
        _sweep(rig)
    assert rig.wt.is_dir()
    assert rig.refs() == []
    [(_, _, body)] = rig.hooks.notices
    assert "big.log" in body


def test_an_ignored_file_written_during_the_close_keeps_the_tree(rig: Rig) -> None:
    _ = rig.close(lambda: _ignores(rig, "late.log"))
    assert (rig.wt / "late.log").exists()


def test_a_folder_that_vanishes_twice_keeps_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def walk(
        top: Path, onerror: Callable[[OSError], None]
    ) -> list[tuple[str, list[str], list[str]]]:
        calls.append(1)
        onerror(FileNotFoundError(str(top / "gone")))
        return []

    monkeypatch.setattr("os.walk", walk)
    assert dispatch_worktree_finish.holds_nested_repo(tmp_path)
    assert len(calls) == len(("first", "again"))


def test_a_folder_that_vanishes_once_is_walked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def walk(
        top: Path, onerror: Callable[[OSError], None]
    ) -> list[tuple[str, list[str], list[str]]]:
        calls.append(1)
        if len(calls) == 1:
            onerror(FileNotFoundError(str(top / "gone")))
        return []

    monkeypatch.setattr("os.walk", walk)
    assert not dispatch_worktree_finish.holds_nested_repo(tmp_path)
    assert len(calls) == len(("first", "again"))


_TAG = "Signature: 8a477f597d28d172789f06886806bc55\n# cache\n"


def _ignored(rig: Rig, files: dict[str, str]) -> None:
    """Write files that the repository ignores and never tracked."""
    exclude = rig.repo / ".git" / "info" / "exclude"
    _ = exclude.write_text("".join(f"/{n}\n" for n in files), encoding="utf-8")
    for name, text in files.items():
        (rig.wt / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (rig.wt / name).write_text(text, encoding="utf-8")


def test_known_caches_and_tagged_folders_are_not_archived(rig: Rig) -> None:
    skipped = [
        ".agent-practice-docs/index.db",
        ".agent-practice-docs/index.db.build-lock.sqlite",
        ".agent-practice-docs/session-start-sha",
        ".agent-practice-docs/session-baseline.json",
        ".docgraph/index.db",
        ".docgraph/index.db.build-lock.sqlite-journal",
        ".docgraph/session-start-sha",
        ".pnpm-store/v3/a",
        ".ci-cache/a",
        ".complexipy_cache/a",
        ".uv-proof-cache/a",
    ]
    files = dict.fromkeys(skipped, "cache")
    files |= {"tagged/CACHEDIR.TAG": _TAG, "tagged/deep/a": "cache"}
    saved = [
        ".superpowers/notes.md",
        ".docgraph/integrated-plan.md",
        ".docgraph/validation/index.db",
        ".docgraph/session-notes.md",
        ".agent-practice-docs/session-notes.md",
        ".agent-practice-docs/index.db.bak",
        ".agent-practice-docs/operations/cleanup-1.json",
        ".agent-practice-docs/memory-promotion-state/locators/a",
        "untagged/CACHEDIR.TAG",
        "untagged/a",
    ]
    _ignored(rig, files | dict.fromkeys(saved, "work"))
    assert rig.close() == []
    names = _tree_names(rig).splitlines()
    assert set(saved) <= set(names)
    assert not set(files) & set(names)


def test_more_ignored_files_than_the_cap_keep_the_tree_and_report_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_ops.clean_ignored.FILES", 3)
    _ignored(rig, {f"many/{n}": "x" for n in range(4)})
    for _ in range(4):
        _sweep(rig)
    assert rig.wt.is_dir()
    [(_, _, body)] = rig.hooks.notices
    assert "many/" in body


def test_an_over_limit_notice_names_the_largest_folders(rig: Rig) -> None:
    files = {f"small{n:02}": "x" for n in range(60)}
    _ignored(rig, files | {"zz/huge": "x" * 10_000_001})
    _sweep(rig)
    _sweep(rig)
    [(_, _, body)] = rig.hooks.notices
    assert "zz/" in body
    assert "small59" not in body


@pytest.mark.parametrize("ignored", [True, False])
def test_an_unreadable_file_is_named(rig: Rig, *, ignored: bool) -> None:
    if ignored:
        _ignored(rig, {"locked": "x"})
    else:
        _ = (rig.wt / "locked").write_text("x", encoding="utf-8")
    (rig.wt / "locked").chmod(0)
    _sweep(rig)
    _sweep(rig)
    assert rig.wt.is_dir()
    [(_, _, body)] = rig.hooks.notices
    assert "cannot read locked" in body


def test_skipped_build_folders_are_named_in_the_archive_notice(rig: Rig) -> None:
    _ignored(rig, {"build/hand.txt": "x", "sub/dist/hand.txt": "x", ".cache/a": "x"})
    assert rig.close() == []
    assert "Skipped ignored folders: build/, sub/dist/." in _bodies(rig)


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({}, "patch-equivalent"),
        ({".env": "secret"}, "would archive"),
        ({"huge": "x" * 10_000_001}, "would keep the tree"),
    ],
)
def test_preview_says_what_the_real_run_would_do(
    rig: Rig, files: dict[str, str], expected: str
) -> None:
    _ = git(rig.wt, "checkout", "-q", "a.txt")
    (rig.wt / "new.txt").unlink()
    _ignored(rig, files)
    rec = dispatch_worktree.load_worktrees(rig.state)[0]
    assert expected in clean_stale_save.preview(make_runner("git"), rec)


def test_an_unreadable_folder_is_not_called_a_nested_repository(rig: Rig) -> None:
    locked = rig.wt / "locked"
    locked.mkdir()
    _ = (locked / "a").write_text("x", encoding="utf-8")
    locked.chmod(0)
    try:
        _sweep(rig)
        _sweep(rig)
        rig.again()
    finally:
        locked.chmod(0o755)
    assert rig.wt.is_dir()
    assert "a folder that cannot be read: locked" in _bodies(rig)
    assert "nested" not in _bodies(rig)


def test_a_preview_leaves_no_object_in_the_repository(rig: Rig) -> None:
    _ignored(rig, {".env": "secret"})
    objects = rig.repo / ".git" / "objects"
    before = {path for path in objects.rglob("*") if path.is_file()}
    rec = dispatch_worktree.load_worktrees(rig.state)[0]
    assert "would archive" in clean_stale_save.preview(make_runner("git"), rec)
    assert {path for path in objects.rglob("*") if path.is_file()} == before
