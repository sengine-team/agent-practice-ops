"""Tests for frequent guarded worktree reaping and oversee dirty reporting."""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean,
    cleanup,
    cleanup_worktrees,
    dirty_report,
    dispatch_worktree,
    dispatch_worktree_store,
    handoffs,
    host_config,
    merge_holds,
)
from agent_ops.commands import CommandResult, Runner, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _git(repo: Path, *args: str) -> None:
    res = make_runner("git")(["-C", str(repo), *args])
    assert res.returncode == 0, res.stderr


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "base")
    return make_runner("git")(["-C", str(repo), "rev-parse", "HEAD"]).stdout.strip()


def _add_worktree(
    repo: Path, folder: str, branch: str, *, commit_file: str = "", merge: bool = False
) -> Path:
    tree = repo / ".worktrees" / folder
    _git(repo, "worktree", "add", "-b", branch, str(tree))
    if commit_file:
        (tree / commit_file).write_text(f"{branch}\n", encoding="utf-8")
        _git(tree, "add", commit_file)
        _git(tree, "commit", "-qm", f"add {commit_file}")
    if merge:
        _git(repo, "merge", "--ff-only", branch)
    return tree


def _rec(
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


def _fake_herdr(
    *,
    panes: Sequence[dict[str, object]] = (),
    agents: Sequence[dict[str, object]] = (),
    fail: bool = False,
) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        if fail:
            return CommandResult(1, "", "herdr unavailable")
        if list(args[:2]) == ["pane", "list"]:
            return CommandResult(0, json.dumps({"result": {"panes": list(panes)}}), "")
        if list(args[:2]) == ["agent", "list"]:
            return CommandResult(
                0, json.dumps({"result": {"agents": list(agents)}}), ""
            )
        if list(args[:2]) == ["workspace", "list"]:
            return CommandResult(0, json.dumps({"result": {"workspaces": []}}), "")
        if list(args[:2]) == ["tab", "list"]:
            return CommandResult(0, json.dumps({"result": {"tabs": []}}), "")
        return CommandResult(0, "{}", "")

    return run


def test_stale_active_dispatch_reaped_while_live_pane_agent_and_grace_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    repo = tmp_path / "demo"
    base = _init_repo(repo)
    stale_zero = _add_worktree(repo, "dispatch-d-stale0", "dispatch/d-stale0")
    stale_merged = _add_worktree(
        repo,
        "dispatch-d-stale1",
        "dispatch/d-stale1",
        commit_file="done.txt",
        merge=True,
    )
    live_pane = _add_worktree(repo, "dispatch-d-pane", "dispatch/d-pane")
    live_agent = _add_worktree(repo, "dispatch-d-agent", "dispatch/d-agent")
    fresh = _add_worktree(repo, "dispatch-d-fresh", "dispatch/d-fresh")

    now = 10_000.0
    for did, wt, ts in (
        ("d-stale0", stale_zero, 100.0),
        ("d-stale1", stale_merged, 100.0),
        ("d-pane", live_pane, 100.0),
        ("d-agent", live_agent, 100.0),
        ("d-fresh", fresh, now - 30.0),
    ):
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=ts), state)

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    herdr = _fake_herdr(
        panes=[{"pane_id": "w1:p1", "cwd": str(live_pane)}],
        agents=[{"pane_id": "w1:p2", "name": "ao-d-agent"}],
    )
    res = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            herdr=herdr,
            now=now,
        )
    )
    assert set(res.worktrees_reaped) == {"d-stale0", "d-stale1"}
    assert not stale_zero.exists()
    assert not stale_merged.exists()
    assert live_pane.exists()
    assert live_agent.exists()
    assert fresh.exists()
    by_id = {r.dispatch_id: r for r in dispatch_worktree.load_worktrees(state)}
    assert by_id["d-stale0"].status == "merged"
    assert by_id["d-stale1"].status == "merged"
    assert by_id["d-pane"].status == "active"

    # When Herdr is unreachable, fail safe and keep active dispatch records.
    safe = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            herdr=_fake_herdr(fail=True),
            now=now + 1000.0,
        )
    )
    assert safe.worktrees_reaped == ()
    assert live_pane.exists()
    assert fresh.exists()


def test_run_worktrees_reaped_when_ended_and_kept_when_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    (state / "runs" / "r-ended").mkdir(parents=True)
    (state / "runs" / "r-ended" / "run.json").write_text(
        '{"id":"r-ended","status":"ended"}', encoding="utf-8"
    )
    (state / "runs" / "r-live").mkdir(parents=True)
    (state / "runs" / "r-live" / "run.json").write_text(
        '{"id":"r-live","status":"running"}', encoding="utf-8"
    )
    repo = tmp_path / "demo"
    _init_repo(repo)
    ended_ok = _add_worktree(
        repo, "run-r-ended-alpha", "run/r-ended/alpha", commit_file="a.txt", merge=True
    )
    live_ok = _add_worktree(
        repo, "run-r-live-beta", "run/r-live/beta", commit_file="b.txt", merge=True
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    res = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            herdr=_fake_herdr(),
            now=10_000.0,
        )
    )
    assert res.worktrees_reaped == ("run-r-ended-alpha",)
    assert not ended_ok.exists()
    assert live_ok.exists()
    git = make_runner("git")
    assert git(["-C", str(repo), "branch", "--list", "run/r-ended/alpha"]).stdout == ""
    assert (
        "run/r-live/beta"
        in git(["-C", str(repo), "branch", "--list", "run/r-live/beta"]).stdout
    )


def test_git_cleanup_guards_locked_detached_and_leftover_branches(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    _init_repo(repo)
    locked = _add_worktree(repo, "dispatch-d-lock", "dispatch/d-lock")
    _git(repo, "worktree", "lock", str(locked))
    detached = _add_worktree(repo, "dispatch-d-det", "dispatch/d-det")
    _git(detached, "checkout", "--detach", "-q")
    leftover_merged = _add_worktree(repo, "dispatch-d-left", "dispatch/d-left")
    shutil.rmtree(leftover_merged)
    _git(repo, "branch", "dispatch/d-orphan-merged")
    _git(repo, "checkout", "-q", "-b", "dispatch/d-unmerged-br")
    (repo / "u.txt").write_text("unmerged\n", encoding="utf-8")
    _git(repo, "add", "u.txt")
    _git(repo, "commit", "-qm", "unmerged")
    _git(repo, "checkout", "-q", "master")

    git = make_runner("git")
    res = cleanup_worktrees.reap_worktrees(
        (repo,), git, cleanup_worktrees.ReapScope(apply=True)
    )
    assert "d-lock: locked" in res.refused
    assert "d-det: detached HEAD" in res.refused
    assert locked.exists()
    assert detached.exists()
    assert "demo:dispatch/d-left" in res.branches_pruned
    assert "demo:dispatch/d-orphan-merged" in res.branches_pruned
    assert (
        git(["-C", str(repo), "branch", "--list", "dispatch/d-orphan-merged"]).stdout
        == ""
    )
    assert (
        "dispatch/d-unmerged-br"
        in git(["-C", str(repo), "branch", "--list", "dispatch/d-unmerged-br"]).stdout
    )


def test_dirty_and_unmerged_worktrees_route_to_owning_division_and_oversee_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    cfg_dir = tmp_path / "cfg" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    owned_repo = tmp_path / "owned-demo"
    unowned_repo = tmp_path / "orphan-demo"
    _init_repo(owned_repo)
    _init_repo(unowned_repo)
    (cfg_dir / "config.toml").write_text(
        f'[divisions.alpha]\ncwd = "{tmp_path}"\nrepos = ["{owned_repo}"]\n',
        encoding="utf-8",
    )
    dirty_wt = _add_worktree(owned_repo, "dispatch-d-dirty", "dispatch/d-dirty")
    (dirty_wt / "README.md").write_text("edited\n", encoding="utf-8")
    (dirty_wt / "notes.txt").write_text("untracked\n", encoding="utf-8")
    unmerged_wt = _add_worktree(
        owned_repo,
        "dispatch-d-ahead",
        "dispatch/d-ahead",
        commit_file="feat.txt",
        merge=False,
    )
    orphan_wt = _add_worktree(unowned_repo, "dispatch-d-orphan", "dispatch/d-orphan")
    (orphan_wt / "README.md").write_text("orphan edit\n", encoding="utf-8")
    pending_wt = _add_worktree(
        owned_repo,
        "dispatch-d-pending",
        "dispatch/d-pending",
        commit_file="ready.txt",
        merge=False,
    )
    pending_base = make_runner("git")(
        ["-C", str(owned_repo), "rev-parse", "master"]
    ).stdout.strip()
    dispatch_worktree.upsert_record(
        _rec("d-pending", owned_repo, pending_wt, pending_base, division="alpha"),
        state,
    )

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-root"))
    opts = cleanup.CleanupOptions(
        dry_run=False,
        apply=False,
        apply_worktrees=True,
        state_dir=state,
        host=host_config.HostConfig(projects=(owned_repo, unowned_repo)),
        herdr=_fake_herdr(),
        now=5000.0,
    )
    # Dry-run writes neither handoffs nor briefs.
    dry = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=True,
            apply=False,
            state_dir=state,
            host=host_config.HostConfig(projects=(owned_repo, unowned_repo)),
            herdr=_fake_herdr(),
            now=5000.0,
        )
    )
    assert dry.dirty_brief_ids == ()
    assert dry.dirty_handoff_ids == ()
    assert briefs.list_briefs(state_dir=state) == []
    assert not (state / "handoffs").exists()

    first = cleanup.run_cleanup(opts)
    second = cleanup.run_cleanup(opts)
    assert dirty_wt.exists()
    assert unmerged_wt.exists()
    assert orphan_wt.exists()
    assert len(first.dirty_brief_ids) == 2
    assert len(first.dirty_handoff_ids) == 2
    assert second.dirty_brief_ids == first.dirty_brief_ids
    assert second.dirty_handoff_ids == first.dirty_handoff_ids

    alpha_briefs = briefs.list_briefs("alpha", state_dir=state)
    oversee_briefs = briefs.list_briefs("oversee", state_dir=state)
    assert len(alpha_briefs) == 1
    assert len(oversee_briefs) == 1
    assert alpha_briefs[0].title == "Garden: dirty checkouts"
    assert alpha_briefs[0].severity == "blocker"
    assert str(dirty_wt) in alpha_briefs[0].summary
    assert str(unmerged_wt) in alpha_briefs[0].summary
    assert str(orphan_wt) not in alpha_briefs[0].summary
    assert str(pending_wt) not in alpha_briefs[0].summary
    assert "d-pending: unmerged" in first.worktrees_refused
    assert pending_wt.exists()
    assert "branch=dispatch/d-dirty" in alpha_briefs[0].summary
    assert "branch=dispatch/d-ahead" in alpha_briefs[0].summary
    assert "1 tracked, 1 untracked" in alpha_briefs[0].summary
    assert "1 file changed" in alpha_briefs[0].summary
    assert "unmerged=1" in alpha_briefs[0].summary
    assert str(orphan_wt) in oversee_briefs[0].summary
    assert str(dirty_wt) not in oversee_briefs[0].summary

    alpha_queue = handoffs.read_handoffs(
        handoffs.division_file("alpha", state_dir=state)
    )
    oversee_queue = handoffs.read_handoffs(
        handoffs.division_file("oversee", state_dir=state)
    )
    expected_alpha = dirty_report.dirty_receipt(
        "alpha", [str(dirty_wt), str(unmerged_wt)]
    )
    expected_oversee = dirty_report.dirty_receipt("oversee", [str(orphan_wt)])
    assert [h.id for h in alpha_queue] == [expected_alpha]
    assert alpha_queue[0].title == "Garden: dirty checkouts"
    assert "--mode garden" in alpha_queue[0].message
    assert [h.id for h in oversee_queue] == [expected_oversee]
    assert oversee_queue[0].title == "Garden: dirty checkouts"

    # Cleaning alpha's worktrees resolves alpha's blocker brief while keeping oversee's.
    _git(dirty_wt, "checkout", "--", "README.md")
    (dirty_wt / "notes.txt").unlink()
    _git(owned_repo, "merge", "--ff-only", "dispatch/d-ahead")
    third = cleanup.run_cleanup(opts)
    assert set(third.worktrees_reaped) == {"d-dirty", "d-ahead"}
    assert briefs.list_briefs("alpha", state_dir=state) == []
    assert len(briefs.list_briefs("oversee", state_dir=state)) == 1


@pytest.mark.parametrize(
    ("hold_key", "dirty"), [("dispatch/d-held", False), ("d-held", True)]
)
def test_open_merge_hold_skips_worktree_reports_until_released(
    tmp_path: Path, hold_key: str, *, dirty: bool
) -> None:
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    _init_repo(repo)
    worktree = _add_worktree(
        repo, "dispatch-d-held", "dispatch/d-held", commit_file="held.txt"
    )
    if dirty:
        (worktree / "README.md").write_text("edited\n", encoding="utf-8")
    opts = cleanup.CleanupOptions(
        dry_run=False,
        apply_worktrees=True,
        state_dir=state,
        host=host_config.HostConfig(projects=(repo,)),
        herdr=_fake_herdr(),
    )
    assert cleanup.run_cleanup(opts).dirty_brief_ids
    peer = _add_worktree(repo, "dispatch-d-peer", "dispatch/d-peer", commit_file="p")
    hold = merge_holds.new_hold(hold_key, "lead review", "lead")
    merge_holds.add_hold(hold, state_dir=state)
    assert cleanup.run_cleanup(opts).dirty_brief_ids
    [held_brief] = briefs.list_briefs(state_dir=state)
    assert str(peer) in held_brief.summary
    assert str(worktree) not in held_brief.summary

    merge_holds.release_hold(hold.id, {}, state_dir=state)
    assert cleanup.run_cleanup(opts).dirty_brief_ids
    [open_brief] = briefs.list_briefs(state_dir=state)
    assert str(worktree) in open_brief.summary


def test_clean_pass_reaps_worktrees_without_apply_and_keeps_state_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    prompt = state / "prompts" / "old.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("old\n", encoding="utf-8")
    repo = tmp_path / "demo"
    base = _init_repo(repo)
    merged = _add_worktree(
        repo, "dispatch-d-reap", "dispatch/d-reap", commit_file="ok.txt", merge=True
    )
    dispatch_worktree.upsert_record(_rec("d-reap", repo, merged, base), state)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    calls: list[tuple[str, ...]] = []
    base_herdr = _fake_herdr()

    def counted_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(tuple(args))
        return base_herdr(args)

    res = clean.run_clean(
        clean.CleanOptions(dry_run=False, apply=False),
        now=10_000.0,
        runner=counted_herdr,
        state_dir=state,
    )
    assert res.cleanup is not None
    assert res.cleanup.worktrees_applied is True
    assert res.cleanup.worktrees_reaped == ("d-reap",)
    assert calls.count(("pane", "list")) == 2
    assert calls.count(("agent", "list")) == 1
    assert not merged.exists()
    assert prompt.exists()


def test_shared_dirty_report_supports_pane_scope_on_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    repo = tmp_path / "demo"
    _init_repo(repo)
    (repo / "README.md").write_text("main edit\n", encoding="utf-8")
    git = make_runner("git")
    item = dirty_report.inspect_dirty_path(git, repo)
    assert item.division == "oversee"
    assert item.repo == "demo"
    assert item.branch == "master"
    assert "1 tracked" in item.status_summary
    assert "1 file changed" in item.diffstat
    reports = dirty_report.report_dirty_items([item], scope="panes", state_dir=state)
    assert len(reports) == 1
    assert reports[0].division == "oversee"
    assert reports[0].handoff_id.startswith("clean-dirty-oversee-")
    stored = briefs.list_briefs("oversee", state_dir=state)
    assert len(stored) == 1
    assert stored[0].run_id == "clean:dirty-panes"
    assert "demo" in stored[0].summary


def test_nested_run_branch_pruning_unregistered_dir_and_herdr_agent_fail_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    repo = tmp_path / "demo"
    base = _init_repo(repo)
    _git(repo, "branch", "run/r-old/unit-a")
    bogus = repo / ".worktrees" / "dispatch-d-bogus"
    bogus.mkdir(parents=True)
    (repo / "README.md").write_text("main dirty\n", encoding="utf-8")
    merged_conflict = _add_worktree(
        repo, "dispatch-d-conf", "dispatch/d-conf", commit_file="c.txt", merge=True
    )
    active_wt = _add_worktree(
        repo, "dispatch-d-act", "dispatch/d-act", commit_file="a.txt", merge=True
    )
    dispatch_worktree.upsert_record(
        _rec("d-conf", repo, merged_conflict, base, status="conflict"), state
    )
    dispatch_worktree.upsert_record(_rec("d-act", repo, active_wt, base), state)

    existing = briefs.add_brief(
        briefs.BriefInput(
            "oversee",
            "Dirty or unmerged worktrees need cleanup",
            "keep open on herdr outage",
            severity="blocker",
            run_id="clean:dirty-worktrees",
        ),
        state_dir=state,
    )

    def agent_list_fails(args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["pane", "list"]:
            return CommandResult(0, json.dumps({"result": {"panes": []}}), "")
        return CommandResult(1, "", "agent list failed")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    outage = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            herdr=agent_list_fails,
            now=10_000.0,
        )
    )
    assert outage.dirty_brief_ids == ()
    assert outage.dirty_handoff_ids == ()
    assert outage.worktrees_reaped == ()
    assert outage.branches_pruned == ()
    assert outage.worktrees_refused == ("herdr unavailable",)
    assert active_wt.exists()
    assert merged_conflict.exists()
    assert [b.id for b in briefs.list_briefs("oversee", state_dir=state)] == [
        existing.id
    ]

    ok = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            herdr=_fake_herdr(),
            now=10_000.0,
        )
    )
    assert "d-bogus: not a git worktree" in ok.worktrees_refused
    assert set(ok.worktrees_reaped) == {"d-act", "d-conf"}
    assert "demo:run/r-old/unit-a" in ok.branches_pruned
    assert not active_wt.exists()
    assert not merged_conflict.exists()
    assert (
        make_runner("git")(
            ["-C", str(repo), "branch", "--list", "run/r-old/unit-a"]
        ).stdout
        == ""
    )
    by_id = {r.dispatch_id: r for r in dispatch_worktree.load_worktrees(state)}
    assert by_id["d-conf"].status == "merged"
    assert by_id["d-act"].status == "merged"
    assert briefs.list_briefs("oversee", state_dir=state) == []
