"""Tests for frequent guarded worktree reaping and oversee dirty reporting."""

from __future__ import annotations

import json
import os
import shutil
import time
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
    host_config,
    merge_holds,
)
from agent_ops.commands import CommandResult, Runner, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _git(repo: Path, *args: str) -> str:
    res = make_runner("git")(["-C", str(repo), *args])
    assert res.returncode == 0, res.stderr
    return res.stdout


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "base")
    return _git(repo, "rev-parse", "HEAD").strip()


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


def _write_run(state: Path, run_id: str, status: str) -> None:
    (state / "runs" / run_id).mkdir(parents=True, exist_ok=True)
    (state / "runs" / run_id / "run.json").write_text(
        json.dumps({"id": run_id, "status": status}), encoding="utf-8"
    )


def _sweep(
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
            herdr=herdr or _fake_herdr(),
            now=now,
        )
    )


def _open_dirty(state: Path) -> list[briefs.Brief]:
    return [
        b
        for b in briefs.list_briefs(state_dir=state)
        if b.title == dirty_report.HANDOFF_TITLE
    ]


def test_stale_active_dispatch_reaped_while_live_pane_agent_and_grace_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    base = _init_repo(repo)
    stale_zero = repo / ".worktrees" / "dispatch-d-stale0"
    _git(repo, "branch", "dispatch/d-stale0")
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
    res = _sweep(state, repo, herdr=herdr, now=now)
    assert res.worktrees_reaped == ("d-stale1",)
    assert [p.exists() for p in (stale_merged, live_pane, live_agent, fresh)] == [
        False,
        True,
        True,
        True,
    ]
    by_id = {r.dispatch_id: r.status for r in dispatch_worktree.load_worktrees(state)}
    assert (by_id["d-stale0"], by_id["d-stale1"], by_id["d-pane"]) == (
        "reaped",
        "reaped",
        "active",
    )

    # When Herdr is unreachable, fail safe and keep active dispatch records.
    safe = _sweep(state, repo, herdr=_fake_herdr(fail=True), now=now + 1000.0)
    assert (safe.worktrees_reaped, live_pane.exists(), fresh.exists()) == (
        (),
        True,
        True,
    )


def test_run_worktrees_reaped_when_ended_and_kept_when_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    _write_run(state, "r-ended", "ended")
    _write_run(state, "r-live", "running")
    _init_repo(repo)
    ended_ok = _add_worktree(
        repo, "run-r-ended-alpha", "run/r-ended/alpha", commit_file="a.txt", merge=True
    )
    live_ok = _add_worktree(
        repo, "run-r-live-beta", "run/r-live/beta", commit_file="b.txt", merge=True
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    res = _sweep(state, repo)
    assert (res.worktrees_reaped, ended_ok.exists(), live_ok.exists()) == (
        ("run-r-ended-alpha",),
        False,
        True,
    )
    assert _git(repo, "branch", "--list", "run/r-ended/alpha") == ""
    assert "run/r-live/beta" in _git(repo, "branch", "--list", "run/r-live/beta")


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

    res = cleanup_worktrees.reap_worktrees(
        (repo,), make_runner("git"), cleanup_worktrees.ReapScope(apply=True)
    )
    assert {"d-lock: locked", "d-det: detached HEAD"} <= set(res.refused)
    assert (locked.exists(), detached.exists()) == (True, True)
    assert {"demo:dispatch/d-left", "demo:dispatch/d-orphan-merged"} <= set(
        res.branches_pruned
    )
    assert _git(repo, "branch", "--list", "dispatch/d-orphan-merged") == ""
    assert "dispatch/d-unmerged-br" in _git(
        repo, "branch", "--list", "dispatch/d-unmerged-br"
    )


def test_dirty_and_unmerged_worktrees_route_to_owning_division_and_oversee_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, cfg_dir = tmp_path / "state", tmp_path / "cfg" / "agent-ops"
    state.mkdir()
    cfg_dir.mkdir(parents=True)
    owned_repo, unowned_repo = tmp_path / "owned-demo", tmp_path / "orphan-demo"
    pending_base = _init_repo(owned_repo)
    _init_repo(unowned_repo)
    (cfg_dir / "config.toml").write_text(
        f'[divisions.alpha]\ncwd = "{tmp_path}"\nrepos = ["{owned_repo}"]\n',
        encoding="utf-8",
    )
    dirty_wt = _add_worktree(owned_repo, "dispatch-d-dirty", "dispatch/d-dirty")
    (dirty_wt / "README.md").write_text("edited\n", encoding="utf-8")
    (dirty_wt / "notes.txt").write_text("untracked\n", encoding="utf-8")
    unmerged_wt = _add_worktree(
        owned_repo, "dispatch-d-ahead", "dispatch/d-ahead", commit_file="feat.txt"
    )
    orphan_wt = _add_worktree(unowned_repo, "dispatch-d-orphan", "dispatch/d-orphan")
    (orphan_wt / "README.md").write_text("orphan edit\n", encoding="utf-8")
    pending_wt = _add_worktree(
        owned_repo, "dispatch-d-pending", "dispatch/d-pending", commit_file="ready.txt"
    )
    dispatch_worktree.upsert_record(
        _rec("d-pending", owned_repo, pending_wt, pending_base, division="alpha"), state
    )

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-root"))
    # Dry-run writes neither handoffs nor briefs.
    dry = _sweep(state, owned_repo, unowned_repo, now=5000.0, dry_run=True)
    assert (
        dry.dirty_brief_ids,
        dry.dirty_handoff_ids,
        briefs.list_briefs(state_dir=state),
        (state / "handoffs").exists(),
    ) == ((), (), [], False)

    first = _sweep(state, owned_repo, unowned_repo, now=5000.0)
    second = _sweep(state, owned_repo, unowned_repo, now=5000.0)
    assert all(p.exists() for p in (dirty_wt, unmerged_wt, orphan_wt, pending_wt))
    assert (len(first.dirty_brief_ids), first.dirty_handoff_ids) == (2, ())
    assert (second.dirty_brief_ids, second.dirty_handoff_ids) == (
        first.dirty_brief_ids,
        (),
    )
    assert not (state / "handoffs").exists()

    [alpha_b] = briefs.list_briefs("alpha", state_dir=state)
    [oversee_b] = briefs.list_briefs("oversee", state_dir=state)
    assert (alpha_b.title, alpha_b.severity) == ("Garden: dirty checkouts", "blocker")
    for needle in (
        str(dirty_wt),
        str(unmerged_wt),
        "branch=dispatch/d-dirty",
        "branch=dispatch/d-ahead",
        "1 tracked, 1 untracked",
        "1 file changed",
        "unmerged=1",
    ):
        assert needle in alpha_b.summary
    assert (str(orphan_wt) in alpha_b.summary, str(pending_wt) in alpha_b.summary) == (
        False,
        False,
    )
    assert "d-pending: unmerged" in first.worktrees_refused
    assert (
        str(orphan_wt) in oversee_b.summary,
        str(dirty_wt) in oversee_b.summary,
    ) == (
        True,
        False,
    )

    assert "--mode garden" in alpha_b.summary

    # Cleaning alpha's worktrees resolves alpha's blocker brief while keeping oversee's.
    _git(dirty_wt, "checkout", "--", "README.md")
    (dirty_wt / "notes.txt").unlink()
    _git(owned_repo, "merge", "--ff-only", "dispatch/d-ahead")
    third = _sweep(state, owned_repo, unowned_repo, now=5000.0)
    assert set(third.worktrees_reaped) == {"d-dirty", "d-ahead"}
    assert briefs.list_briefs("alpha", state_dir=state) == []
    assert len(briefs.list_briefs("oversee", state_dir=state)) == 1


@pytest.mark.parametrize(
    ("hold_key", "dirty"), [("dispatch/d-held", False), ("d-held", True)]
)
def test_open_merge_hold_skips_worktree_reports_until_released(
    tmp_path: Path, hold_key: str, *, dirty: bool
) -> None:
    repo, state = tmp_path / "repo", tmp_path / "state"
    _init_repo(repo)
    worktree = _add_worktree(
        repo, "dispatch-d-held", "dispatch/d-held", commit_file="held.txt"
    )
    if dirty:
        (worktree / "README.md").write_text("edited\n", encoding="utf-8")
    assert _sweep(state, repo).dirty_brief_ids
    peer = _add_worktree(repo, "dispatch-d-peer", "dispatch/d-peer", commit_file="p")
    hold = merge_holds.new_hold(hold_key, "lead review", "lead")
    merge_holds.add_hold(hold, state_dir=state)
    assert _sweep(state, repo).dirty_brief_ids
    [held_brief] = briefs.list_briefs(state_dir=state)
    assert (str(peer) in held_brief.summary, str(worktree) in held_brief.summary) == (
        True,
        False,
    )

    merge_holds.release_hold(hold.id, {}, state_dir=state)
    assert _sweep(state, repo).dirty_brief_ids
    [open_brief] = briefs.list_briefs(state_dir=state)
    assert str(worktree) in open_brief.summary


def test_clean_pass_reaps_worktrees_without_apply_and_keeps_state_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    prompt = state / "prompts" / "old.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("old\n", encoding="utf-8")
    base = _init_repo(repo)
    merged = _add_worktree(
        repo, "dispatch-d-reap", "dispatch/d-reap", commit_file="ok.txt", merge=True
    )
    dispatch_worktree.upsert_record(
        _rec("d-reap", repo, merged, base, status="merged"), state
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    calls: list[tuple[str, ...]] = []
    base_herdr = _fake_herdr(
        panes=[
            {
                "pane_id": "w:p1",
                "workspace_id": "w",
                "agent_status": "done",
                "cwd": str(merged),
            }
        ],
        workspaces=[{"workspace_id": "w", "label": "ap:ao"}],
    )

    def counted_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(tuple(args))
        if args[:2] == ["pane", "close"]:
            assert merged.exists()
        return base_herdr(args)

    res = clean.run_clean(
        clean.CleanOptions(dry_run=False, apply=False),
        now=10_000.0,
        runner=counted_herdr,
        state_dir=state,
    )
    assert res.cleanup is not None
    assert res.closed_panes == ("w:p1",)
    assert (res.cleanup.worktrees_applied, res.cleanup.worktrees_reaped) == (
        True,
        ("d-reap",),
    )
    assert (calls.count(("pane", "list")), calls.count(("agent", "list"))) == (1, 1)
    assert (merged.exists(), prompt.exists()) == (False, True)


def test_shared_dirty_report_supports_pane_scope_on_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    _init_repo(repo)
    (repo / "README.md").write_text("main edit\n", encoding="utf-8")
    item = dirty_report.inspect_dirty_path(make_runner("git"), repo)
    assert (item.division, item.repo, item.branch) == ("oversee", "demo", "master")
    assert ("1 tracked" in item.status_summary, "1 file changed" in item.diffstat) == (
        True,
        True,
    )
    [rep] = dirty_report.report_dirty_items([item], scope="panes", state_dir=state)
    [stored] = briefs.list_briefs("oversee", state_dir=state)
    assert (rep.division, rep.brief_id, not (state / "handoffs").exists()) == (
        "oversee",
        stored.id,
        True,
    )
    assert (stored.run_id, "demo" in stored.summary) == ("clean:dirty-panes", True)


def test_nested_run_branch_pruning_unregistered_dir_and_herdr_agent_fail_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    base = _init_repo(repo)
    _git(repo, "branch", "run/r-old/unit-a")
    (repo / ".worktrees" / "dispatch-d-bogus").mkdir(parents=True)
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
    outage = _sweep(state, repo, herdr=agent_list_fails)
    assert (
        outage.dirty_brief_ids,
        outage.dirty_handoff_ids,
        outage.worktrees_reaped,
        outage.branches_pruned,
        outage.worktrees_refused,
    ) == ((), (), (), (), ("herdr unavailable",))
    assert (active_wt.exists(), merged_conflict.exists()) == (True, True)
    assert [b.id for b in briefs.list_briefs("oversee", state_dir=state)] == [
        existing.id
    ]

    ok = _sweep(state, repo)
    assert "d-bogus: not a git worktree" in ok.worktrees_refused
    assert set(ok.worktrees_reaped) == {"d-act", "d-conf"}
    assert "demo:run/r-old/unit-a" in ok.branches_pruned
    assert (active_wt.exists(), merged_conflict.exists()) == (False, False)
    assert _git(repo, "branch", "--list", "run/r-old/unit-a") == ""
    by_id = {r.dispatch_id: r.status for r in dispatch_worktree.load_worktrees(state)}
    assert (by_id["d-conf"], by_id["d-act"]) == ("reaped", "reaped")
    assert briefs.list_briefs("oversee", state_dir=state) == []


def test_worktree_on_live_run_branch_is_kept_and_not_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    _write_run(state, "r-live", "running")
    _init_repo(repo)
    unmerged = _add_worktree(
        repo, "run-sidecar-u2", "run/r-live/u2", commit_file="u2.txt"
    )
    merged = _add_worktree(
        repo, "run-sidecar-u3", "run/r-live/u3", commit_file="u3.txt", merge=True
    )

    res = _sweep(state, repo)
    assert (res.worktrees_reaped, res.dirty_brief_ids) == ((), ())
    assert {"run-sidecar-u2: active", "run-sidecar-u3: active"} <= set(
        res.worktrees_refused
    )
    assert (unmerged.exists(), merged.exists()) == (True, True)

    _write_run(state, "r-live", "ended")
    res = _sweep(state, repo)
    assert res.worktrees_reaped == ("run-sidecar-u3",)
    [report] = _open_dirty(state)
    assert str(unmerged) in report.summary


def test_dirty_report_closed_with_evidence_is_not_refiled_until_state_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    _write_run(state, "r-ended", "ended")
    _init_repo(repo)
    tree = _add_worktree(repo, "run-r-ended-u1", "run/r-ended/u1", commit_file="a")

    [bare] = _sweep(state, repo).dirty_brief_ids
    _ = briefs.resolve_brief(bare, state_dir=state)
    [refiled] = _sweep(state, repo).dirty_brief_ids
    assert refiled != bare

    evidence = f"Checked {refiled}: the commit is expected; leave the worktree."
    note = briefs.BriefInput("oversee", "Dirty report closed", evidence, "info")
    _ = briefs.add_brief(note, state_dir=state)
    _ = briefs.resolve_brief(refiled, state_dir=state)
    assert (
        _sweep(state, repo).dirty_brief_ids,
        _sweep(state, repo).dirty_brief_ids,
    ) == (
        (),
        (),
    )
    assert _open_dirty(state) == []

    (tree / "b").write_text("more\n", encoding="utf-8")
    _git(tree, "add", "b")
    _git(tree, "commit", "-qm", "add b")
    [changed] = _sweep(state, repo).dirty_brief_ids
    [report] = _open_dirty(state)
    assert (report.id, "unmerged=2" in report.summary) == (changed, True)


def _dw(repo: Path, did: str, commit: str = "") -> Path:
    return _add_worktree(repo, f"dispatch-{did}", f"dispatch/{did}", commit_file=commit)


def _touch_dirty(wt: Path, name: str, ts: float, tree_ts: float | None = None) -> None:
    (wt / name).write_text("dirty\n", encoding="utf-8")
    os.utime(wt / name, (ts, ts))
    t = ts if tree_ts is None else tree_ts
    os.utime(wt, (t, t))


def test_auto_reaps_superseded_by_merged_dispatch_and_keeps_unmerged_or_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    (state / "dispatches").mkdir(parents=True)
    base = _init_repo(repo)
    sup_wt = _dw(repo, "d-sup", "old.txt")
    (sup_wt / "README.md").write_text("dirty\n", encoding="utf-8")
    c1_wt, pend_wt, held_wt, own_sup, cyc_wt, early_wt = (
        _dw(repo, "d-c1", "c1.txt"),
        _dw(repo, "d-pend", "p.txt"),
        _dw(repo, "d-oheld", "h.txt"),
        _dw(repo, "d-osup", "os.txt"),
        _dw(repo, "d-cyc1", "cy.txt"),
        _dw(repo, "d-late", "lt.txt"),
    )
    rows: tuple[
        tuple[str, Path, float, dispatch_worktree_store.WorktreeStatus], ...
    ] = (
        ("d-sup", sup_wt, 100.0, "active"),
        ("d-c1", c1_wt, 100.0, "active"),
        ("d-pend", pend_wt, 100.0, "active"),
        ("d-oheld", held_wt, 100.0, "active"),
        ("d-osup", own_sup, 100.0, "active"),
        ("d-cyc1", cyc_wt, 100.0, "active"),
        ("d-late", early_wt, 300.0, "active"),
        ("d-new", repo / ".worktrees/dispatch-d-new", 200.0, "merged"),
        ("d-act", repo / ".worktrees/dispatch-d-act", 200.0, "active"),
    )
    for did, wt, ts, st in rows:
        dispatch_worktree.upsert_record(
            _rec(did, repo, wt, base, ts=ts, status=st), state
        )
    for did, rep in (
        ("d-c1", "d-c2"),
        ("d-c2", "d-new"),
        ("d-cyc1", "d-cyc2"),
        ("d-cyc2", "d-cyc1"),
        ("d-late", "d-new"),
    ):
        (state / "dispatches" / f"{did}.json").write_text(
            json.dumps({"dispatch_id": did, "superseded_by": rep}), encoding="utf-8"
        )
    for key, reason, auth, src in (
        ("d-sup", "superseded by d-new", "lead", "d-new"),
        ("d-pend", "superseded by d-act", "lead", "d-act"),
        ("d-oheld", "superseded by d-new", "lead", "d-new"),
        ("d-oheld", "owner audit", "owner", "cli"),
        ("d-osup", "superseded by d-new", "owner", "d-new"),
    ):
        merge_holds.add_hold(
            merge_holds.new_hold(key, reason, auth, source=src), state_dir=state
        )
    briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "old blocker", "blocked", "blocker", "demo", "d-sup"
        ),
        state_dir=state,
    )
    res = _sweep(state, repo, now=10_000.0)
    assert set(res.worktrees_reaped) == {"d-sup", "d-c1"}
    assert {
        "d-pend: merge hold",
        "d-oheld: merge hold",
        "d-osup: merge hold",
        "d-cyc1: unmerged",
        "d-late: unmerged",
    } <= set(res.worktrees_refused)
    assert [
        p.exists() for p in (sup_wt, c1_wt, pend_wt, held_wt, own_sup, cyc_wt, early_wt)
    ] == [False, False, True, True, True, True, True]
    assert _git(repo, "branch", "--list", "dispatch/d-sup", "dispatch/d-c1") == ""
    by_id = {r.dispatch_id: r.status for r in dispatch_worktree.load_worktrees(state)}
    assert (by_id["d-sup"], by_id["d-c1"], by_id["d-pend"]) == (
        "reaped",
        "reaped",
        "active",
    )


def test_auto_reaps_patch_id_landed_and_preserves_unique_or_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    _init_repo(repo)
    landed, partial = _dw(repo, "d-land", "land.txt"), _dw(repo, "d-part", "p1.txt")
    p1_sha = _git(partial, "rev-parse", "HEAD").strip()
    (partial / "p2.txt").write_text("unique\n", encoding="utf-8")
    _git(partial, "add", "p2.txt")
    _git(partial, "commit", "-qm", "unique second")
    dirty_land, held_land, leftover, merge_wt = (
        _dw(repo, "d-dland", "dl.txt"),
        _dw(repo, "d-hland", "hl.txt"),
        _dw(repo, "d-leftland", "ll.txt"),
        _dw(repo, "d-mcommit", "m1.txt"),
    )
    shas = [
        _git(wt, "rev-parse", "HEAD").strip()
        for wt in (landed, dirty_land, held_land, leftover, merge_wt)
    ]
    shutil.rmtree(leftover)
    (repo / "master-move.txt").write_text("move\n", encoding="utf-8")
    _git(repo, "add", "master-move.txt")
    _git(repo, "commit", "-qm", "diverge master")
    _git(merge_wt, "merge", "--no-ff", "-m", "merge master", "master")
    sw_wt = _dw(repo, "d-sw", "sw.txt")
    _git(repo, "branch", "dispatch/d-other")
    _git(sw_wt, "checkout", "-q", "dispatch/d-other")
    for sha in (*shas, p1_sha):
        _git(repo, "cherry-pick", sha)
    (dirty_land / "scratch.txt").write_text("wip\n", encoding="utf-8")
    merge_holds.add_hold(
        merge_holds.new_hold("d-hland", "lead review", "lead"), state_dir=state
    )
    # Default ReapScope (allow_force_prune=False, e.g. host-clean) keeps unmerged branches.
    no_force = cleanup_worktrees.reap_worktrees(
        (repo,), make_runner("git"), cleanup_worktrees.ReapScope(apply=False)
    )
    assert "demo:dispatch/d-leftland" not in no_force.branches_pruned
    res = _sweep(state, repo, now=time.time())
    assert res.worktrees_reaped == ("d-land",)
    assert "demo:dispatch/d-leftland" in res.branches_pruned
    assert {
        "d-part: unmerged",
        "d-dland: dirty",
        "d-hland: merge hold",
        "d-mcommit: unmerged",
        "d-sw: not a dispatch branch",
    } <= set(res.worktrees_refused)
    assert [
        p.exists() for p in (landed, partial, dirty_land, held_land, merge_wt, sw_wt)
    ] == [False, True, True, True, True, True]
    assert (
        _git(repo, "branch", "--list", "dispatch/d-land", "dispatch/d-leftland") == ""
    )


def test_auto_reaps_stale_48h_dirty_zero_ahead_and_preserves_recent_or_unmerged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    base = _init_repo(repo)
    created = time.time()
    future_now = created + 50 * 3600
    recent = future_now - 12 * 3600
    stale, young, touched = (
        _dw(repo, "d-stale"),
        _dw(repo, "d-young"),
        _dw(repo, "d-touch"),
    )
    ahead_old, live_old = _dw(repo, "d-ahead-old", "u.txt"), _dw(repo, "d-live-old")
    (stale / "scratch.tmp").write_text("old\n", encoding="utf-8")
    _touch_dirty(young, "wip.tmp", recent)
    _touch_dirty(touched, "notes.tmp", recent, tree_ts=created)
    (ahead_old / "tmp.txt").write_text("dirty\n", encoding="utf-8")
    (live_old / "tmp.txt").write_text("live\n", encoding="utf-8")
    for did, wt, ts in (
        ("d-stale", stale, created),
        ("d-young", young, recent),
        ("d-touch", touched, created),
        ("d-ahead-old", ahead_old, created),
        ("d-live-old", live_old, created),
    ):
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=ts), state)
    res = _sweep(
        state,
        repo,
        herdr=_fake_herdr(panes=[{"pane_id": "w1:p9", "cwd": str(live_old)}]),
        now=future_now,
    )
    assert res.worktrees_reaped == ("d-stale",)
    assert {
        "d-young: dirty",
        "d-touch: dirty",
        "d-ahead-old: dirty",
        "d-live-old: active",
    } <= set(res.worktrees_refused)
    assert [p.exists() for p in (stale, young, touched, ahead_old, live_old)] == [
        False,
        True,
        True,
        True,
        True,
    ]


def test_clean_sweep_releases_missing_receipt_panes_when_superseded_or_landed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    base = _init_repo(repo)
    sup_wt, cp_wt, uniq_wt = (
        _dw(repo, "d-psup", "s.txt"),
        _dw(repo, "d-pcp", "cp.txt"),
        _dw(repo, "d-puniq", "u.txt"),
    )
    (sup_wt / "dirty.txt").write_text("scratch\n", encoding="utf-8")
    cp_sha = _git(cp_wt, "rev-parse", "HEAD").strip()
    (repo / "m.txt").write_text("m\n", encoding="utf-8")
    _git(repo, "add", "m.txt")
    _git(repo, "commit", "-qm", "move master")
    _git(repo, "cherry-pick", cp_sha)
    rows: tuple[
        tuple[str, Path, float, dispatch_worktree_store.WorktreeStatus], ...
    ] = (
        ("d-psup", sup_wt, 100.0, "active"),
        ("d-pcp", cp_wt, 100.0, "active"),
        ("d-puniq", uniq_wt, 100.0, "active"),
        ("d-merged", repo / ".worktrees/dispatch-d-merged", 200.0, "merged"),
    )
    for did, wt, ts, st in rows:
        dispatch_worktree.upsert_record(
            _rec(did, repo, wt, base, ts=ts, status=st), state
        )
    merge_holds.add_hold(
        merge_holds.new_hold(
            "d-psup", "superseded by d-merged", "lead", source="d-merged"
        ),
        state_dir=state,
    )
    panes = [
        {
            "pane_id": f"w:p{i}",
            "workspace_id": "w",
            "agent_status": "done",
            "cwd": str(wt),
        }
        for i, wt in enumerate((sup_wt, cp_wt, uniq_wt), start=1)
    ]
    herdr = _fake_herdr(
        panes=panes, workspaces=[{"workspace_id": "w", "label": "ap:ao"}]
    )
    res = clean.run_clean(
        clean.CleanOptions(dry_run=False, apply=False),
        now=10_000.0,
        runner=herdr,
        state_dir=state,
    )
    assert res.cleanup is not None
    assert (set(res.closed_panes), res.held_panes, res.dirty_lines) == (
        {"w:p1", "w:p2"},
        ("w:p3",),
        (),
    )
    assert set(res.cleanup.worktrees_reaped) == {"d-psup", "d-pcp"}
    assert [p.exists() for p in (sup_wt, cp_wt, uniq_wt)] == [False, False, True]
