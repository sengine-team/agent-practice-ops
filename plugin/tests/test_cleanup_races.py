from __future__ import annotations

import json
import shutil
import time
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cleanup,
    cleanup_stale_dirty,
    cleanup_worktrees,
    dispatch_worktree,
    dispatch_worktree_store,
    host_config,
    merge_holds,
)
from agent_ops.commands import CommandResult, Runner, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


from cleanup_worktree_helpers import add_worktree as _add_worktree
from cleanup_worktree_helpers import commit_file as _commit_file
from cleanup_worktree_helpers import dw as _dw
from cleanup_worktree_helpers import fake_herdr as _fake_herdr
from cleanup_worktree_helpers import git as _git
from cleanup_worktree_helpers import head_oid as _head_oid
from cleanup_worktree_helpers import init_repo as _init_repo
from cleanup_worktree_helpers import rec as _rec
from cleanup_worktree_helpers import sup_hold as _sup_hold
from cleanup_worktree_helpers import sweep as _sweep
from cleanup_worktree_helpers import touch_dirty as _touch_dirty


def _racing_git_runner(
    triggers: Sequence[tuple[str, tuple[str, ...], object]],
    removed_calls: list[tuple[str, ...]],
) -> Runner:
    real_git = make_runner("git")
    fired: set[str] = set()

    def run(args: Sequence[str]) -> CommandResult:
        if "remove" in args and "worktree" in args:
            removed_calls.append(tuple(args))
        res = real_git(args)
        for tag, needles, action in triggers:
            if tag not in fired and all(needle in args for needle in needles):
                fired.add(tag)
                if callable(action):
                    action()
        return res

    return run


def test_dirty_check_reads_status_through_the_supplied_runner(tmp_path: Path) -> None:
    repo = tmp_path / "demo"
    _ = _init_repo(repo)
    calls: list[Sequence[str]] = []

    def refusing(args: Sequence[str]) -> CommandResult:
        calls.append(args)
        return CommandResult(1, "", "no status")

    assert cleanup_stale_dirty.has_newer_dirty_edits(refusing, repo, time.time())
    assert any("status" in args for args in calls)


def test_pre_delete_rechecks_tip_holds_and_dirty_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    base = _init_repo(repo)
    tip_wt = _dw(repo, "d-toctou-tip", "t1.txt")
    hold_wt = _dw(repo, "d-toctou-hold", "h1.txt")
    dirty_wt = _dw(repo, "d-toctou-dirty", "d1.txt")
    left_wt = _dw(repo, "d-toctou-left", "l1.txt")
    left_tip_wt = _dw(repo, "d-toctou-ltip", "lt1.txt")
    (dirty_wt / "old.txt").write_text("old\n", encoding="utf-8")
    tip_sha = _head_oid(tip_wt)
    left_tip, left_tip2 = _head_oid(left_wt), _head_oid(left_tip_wt)
    shutil.rmtree(left_wt)
    shutil.rmtree(left_tip_wt)
    sup_ts = time.time() + 10.0
    now = sup_ts + 200.0
    dispatch_worktree.upsert_record(
        _rec(
            "d-m",
            repo,
            repo / ".worktrees/dispatch-d-m",
            base,
            ts=sup_ts,
            status="merged",
        ),
        state,
    )
    for did, wt, tip in (
        ("d-toctou-tip", tip_wt, tip_sha),
        ("d-toctou-hold", hold_wt, _head_oid(hold_wt)),
        ("d-toctou-dirty", dirty_wt, _head_oid(dirty_wt)),
        ("d-toctou-left", left_wt, left_tip),
        ("d-toctou-ltip", left_tip_wt, left_tip2),
    ):
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=100.0), state)
        _sup_hold(state, did, "d-m", tip, sup_ts)
    removed_calls: list[tuple[str, ...]] = []
    triggers: list[tuple[str, tuple[str, ...], object]] = [
        (
            "tip",
            ("merge-base", tip_sha),
            lambda: _commit_file(tip_wt, "late.txt", "late"),
        ),
        (
            "hold",
            ("rev-parse", str(hold_wt)),
            lambda: merge_holds.add_hold(
                merge_holds.new_hold("d-toctou-hold", "stop", "owner"), state_dir=state
            ),
        ),
        (
            "dirty",
            ("status", "--untracked-files=all", str(dirty_wt)),
            lambda: _touch_dirty(dirty_wt, "late-edit.txt", sup_ts + 5.0),
        ),
        (
            "left",
            ("rev-parse", "refs/heads/dispatch/d-toctou-left"),
            lambda: merge_holds.add_hold(
                merge_holds.new_hold("d-toctou-left", "stop", "lead"), state_dir=state
            ),
        ),
        (
            "ltip",
            ("rev-parse", "refs/heads/dispatch/d-toctou-ltip"),
            lambda: _git(repo, "update-ref", "refs/heads/dispatch/d-toctou-ltip", base),
        ),
    ]
    res = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            git=_racing_git_runner(triggers, removed_calls),
            herdr=_fake_herdr(),
            now=now,
        )
    )
    assert res.worktrees_reaped == ()
    assert removed_calls == []
    assert "demo:dispatch/d-toctou-left" not in res.branches_pruned
    assert "demo:dispatch/d-toctou-ltip" not in res.branches_pruned
    assert {
        "d-toctou-tip: tip changed",
        "d-toctou-hold: merge hold",
        "d-toctou-dirty: dirty",
    } <= set(res.worktrees_refused)
    assert all(p.exists() for p in (tip_wt, hold_wt, dirty_wt))
    assert "dispatch/d-toctou-left" in _git(
        repo, "branch", "--list", "dispatch/d-toctou-left"
    )
    assert "dispatch/d-toctou-ltip" in _git(
        repo, "branch", "--list", "dispatch/d-toctou-ltip"
    )


def test_hold_added_during_worktree_removal_preserves_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    base = _init_repo(repo)
    own_wt = _dw(repo, "d-race-owner", "o.txt")
    lead_wt = _dw(repo, "d-race-lead", "l.txt")
    merged_wt = _add_worktree(
        repo,
        "dispatch-d-race-merged",
        "dispatch/d-race-merged",
        commit_file="m.txt",
        merge=True,
    )
    sup_ts = time.time() + 10.0
    now = sup_ts + 200.0
    dispatch_worktree.upsert_record(
        _rec(
            "d-m",
            repo,
            repo / ".worktrees/dispatch-d-m",
            base,
            ts=sup_ts,
            status="merged",
        ),
        state,
    )
    for did, wt in (
        ("d-race-owner", own_wt),
        ("d-race-lead", lead_wt),
        ("d-race-merged", merged_wt),
    ):
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=100.0), state)
    _sup_hold(state, "d-race-owner", "d-m", _head_oid(own_wt), sup_ts)
    _sup_hold(state, "d-race-lead", "d-m", _head_oid(lead_wt), sup_ts)

    real_git = make_runner("git")
    update_ref_calls: list[tuple[str, ...]] = []
    archives = {}
    for did, tree in (("d-race-owner", own_wt), ("d-race-lead", lead_wt)):
        tip = _head_oid(tree)
        archives[str(tree)] = (f"refs/archive/cleanup/dispatch/{did}/{tip}", tip)
    race_holds = {
        str(own_wt): merge_holds.new_hold("d-race-owner", "stop", "owner"),
        str(lead_wt): merge_holds.new_hold("dispatch/d-race-lead", "stop", "lead"),
        str(merged_wt): merge_holds.new_hold("d-race-merged", "stop", "owner"),
    }

    def racing_git(args: Sequence[str]) -> CommandResult:
        if "update-ref" in args:
            update_ref_calls.append(tuple(args))
        if "worktree" in args and "remove" in args and args[-1] in archives:
            ref, tip = archives[args[-1]]
            assert real_git(["-C", str(repo), "rev-parse", ref]).stdout.strip() == tip
        res = real_git(args)
        if (
            "worktree" in args
            and "remove" in args
            and (hold := race_holds.pop(args[-1], None))
        ):
            merge_holds.add_hold(hold, state_dir=state)
        return res

    res = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            git=racing_git,
            herdr=_fake_herdr(),
            now=now,
        )
    )
    assert sorted(update_ref_calls) == sorted(
        ("-C", str(repo), "update-ref", ref, tip, "0" * len(tip))
        for ref, tip in archives.values()
    )
    assert res.worktrees_reaped == ()
    assert res.branches_pruned == ()
    assert {
        "d-race-owner: merge hold",
        "d-race-lead: merge hold",
        "d-race-merged: merge hold",
    } <= set(res.worktrees_refused)
    for branch in (
        "dispatch/d-race-owner",
        "dispatch/d-race-lead",
        "dispatch/d-race-merged",
    ):
        assert branch in _git(repo, "branch", "--list", branch)
    by_id = {r.dispatch_id: r.status for r in dispatch_worktree.load_worktrees(state)}
    assert {by_id["d-race-owner"], by_id["d-race-lead"], by_id["d-race-merged"]} == {
        "active"
    }
    again = _sweep(state, repo, now=now)
    assert again.branches_pruned == ()
    for branch in (
        "dispatch/d-race-owner",
        "dispatch/d-race-lead",
        "dispatch/d-race-merged",
    ):
        assert branch in _git(repo, "branch", "--list", branch)


def test_dispatch_launched_after_cleanup_snapshot_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    base = _init_repo(repo)
    stale = _add_worktree(repo, "dispatch-d-stale", "dispatch/d-stale")
    dispatch_worktree.upsert_record(_rec("d-stale", repo, stale, base), state)
    new = repo / ".worktrees" / "dispatch-d-new"
    load = dispatch_worktree.load_worktrees
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))

    def launch_after_snapshot(
        state_dir: Path | None = None,
    ) -> list[dispatch_worktree_store.DispatchWorktree]:
        snapshot = load(state_dir)
        if not new.exists():
            with dispatch_worktree.dispatch_lock(repo):
                tree = _add_worktree(repo, new.name, "dispatch/d-new")
                dispatch_worktree.upsert_record(
                    _rec("d-new", repo, tree, base, ts=10_001.0), state
                )
        return snapshot

    monkeypatch.setattr(dispatch_worktree, "load_worktrees", launch_after_snapshot)
    result = _sweep(state, repo)

    assert new.is_dir()
    assert _git(repo, "rev-parse", "dispatch/d-new").strip() == base
    assert result.worktrees_reaped == ("d-stale",)
    assert not stale.exists()
    assert {rec.dispatch_id: rec.status for rec in load(state)} == {
        "d-new": "active",
        "d-stale": "reaped",
    }


def test_cleanup_skips_dispatch_worktree_while_launch_holds_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    base = _init_repo(repo)
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))

    with dispatch_worktree.dispatch_lock(repo):
        new = _add_worktree(repo, "dispatch-d-new", "dispatch/d-new")
        result = _sweep(state, repo)

        assert new.is_dir()
        assert _git(repo, "rev-parse", "dispatch/d-new").strip() == base
        assert result.worktrees_reaped == ()
        assert result.worktrees_refused == ("demo: dispatch lock busy",)


def test_empty_repo_skips_integration_lookups_and_detects_new_ref(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _ = _init_repo(repo)
    calls: list[tuple[str, ...]] = []
    git = make_runner("git")

    def count(args: Sequence[str]) -> CommandResult:
        calls.append(tuple(args))
        return git(args)

    assert not cleanup_worktrees.reap_worktrees((repo,), count).branches_pruned
    assert [args[2] for args in calls] == ["worktree", "for-each-ref"]
    _ = _git(repo, "branch", "dispatch/d-found")
    result = cleanup_worktrees.reap_worktrees((repo,), count)
    assert result.branches_pruned == ("repo:dispatch/d-found",)


def test_reaper_reuses_only_identical_dispatch_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import cleanup_protection, cleanup_state

    path = tmp_path / "dispatch-worktrees.json"
    cache = cleanup_state.DispatchSnapshot()
    calls = 0
    parse = cleanup_protection.protected_ids

    def count(raw: object) -> frozenset[str] | None:
        nonlocal calls
        calls += 1
        return parse(raw)

    monkeypatch.setattr(cleanup_protection, "protected_ids", count)
    _ = path.write_text('[{"dispatch_id":"d-1","status":"active"}]')
    for _ in range(10):
        assert cleanup_state.protected_dispatch_ids(tmp_path, cache) == {"d-1"}
    assert calls == 1
    _ = path.write_text('[{"dispatch_id":"d-2","status":"active"}]')
    assert cleanup_state.protected_dispatch_ids(tmp_path, cache) == {"d-2"}
    assert calls == 2
    _ = path.write_text("broken")
    assert cleanup_state.protected_dispatch_ids(tmp_path, cache) is None


@pytest.mark.parametrize(
    ("late", "reason"),
    [
        ("pane", "live pane or agent"),
        ("brief", "open brief"),
        ("damaged", "briefs unreadable"),
        ("herdr", "herdr unavailable"),
        ("agent", "live pane or agent"),
        ("store", "store unreadable"),
    ],
)
def test_sweep_rechecks_panes_and_briefs_before_deleting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late: str, reason: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    base = _init_repo(repo)
    tree = _dw(repo, "d-late", "late.txt")
    _ = _git(repo, "merge", "--ff-only", "dispatch/d-late")
    dispatch_worktree_store.upsert_record(_rec("d-late", repo, tree, base), state)
    panes: list[dict[str, str]] = []
    agents: list[dict[str, str]] = []
    down: list[bool] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        if down:
            return CommandResult(1, "", "down")
        key = f"{args[0]}s"
        rows = panes if key == "panes" else agents
        return CommandResult(0, json.dumps({"result": {key: rows}}))

    def change() -> None:
        if late == "pane":
            panes.append({"pane_id": "p1", "cwd": str(tree)})
        elif late == "brief":
            item = briefs.BriefInput(
                "ap", "needs the tree", "keep", "blocker", run_id="d-late"
            )
            _ = briefs.add_brief(replace(item, notify=False), state_dir=state)
        elif late == "damaged":
            (state / "briefs").mkdir(parents=True, exist_ok=True)
            _ = (state / "briefs" / "bad.json").write_text("{", encoding="utf-8")
        elif late == "agent":
            # Bound to the dispatch by name, working in another folder.
            agents.append({"name": "ao-d-late", "cwd": str(tmp_path)})
        elif late == "store":
            _ = (state / "dispatch-worktrees.json").write_text("{", encoding="utf-8")
        else:
            down.append(True)

    # The first tip check follows every earlier live read.
    git = _racing_git_runner([("late", ("symbolic-ref",), change)], [])
    result = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,), tmp_root=tmp_path / "tmp"),
            git=git,
            herdr=herdr,
        )
    )

    assert tree.is_dir()
    assert result.worktrees_reaped == ()
    assert any(reason in item for item in result.worktrees_refused), result
