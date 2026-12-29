"""Tests for frequent guarded worktree reaping and oversee dirty reporting."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean,
    cleanup_abandon,
    cleanup_git,
    cleanup_gone_checks,
    cleanup_proofs,
    cleanup_worktrees,
    dirty_report,
    dispatch_worktree,
    dispatch_worktree_store,
    merge_holds,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence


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


def _write_run(state: Path, run_id: str, status: str) -> None:
    (state / "runs" / run_id).mkdir(parents=True, exist_ok=True)
    (state / "runs" / run_id / "run.json").write_text(
        json.dumps({"id": run_id, "status": status}), encoding="utf-8"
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
        if args[:2] == ["pane", "process-info"]:
            proc = {"shell_pid": 1, "foreground_processes": []}
            return CommandResult(0, json.dumps({"result": {"process_info": proc}}), "")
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
    # One read for the pass and one just before the single removal.
    assert (calls.count(("pane", "list")), calls.count(("agent", "list"))) == (2, 2)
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

    base_now = 10_000.0
    [bare] = _sweep(state, repo, now=base_now).dirty_brief_ids
    _ = briefs.resolve_brief(bare, now=base_now, state_dir=state)
    # Bare resolve cools down instead of ping-ponging 2 minutes later.
    assert _sweep(state, repo, now=base_now + 120.0).dirty_brief_ids == ()
    # After the bounded cooldown expires, an unchanged bare-resolved state refiles.
    after_cooldown = base_now + dirty_report.RESOLVED_COOLDOWN_SECONDS + 1.0
    [refiled] = _sweep(state, repo, now=after_cooldown).dirty_brief_ids
    assert refiled != bare

    evidence = f"Checked {refiled}: the commit is expected; leave the worktree."
    note = briefs.BriefInput("oversee", "Dirty report closed", evidence, "info")
    _ = briefs.add_brief(note, now=after_cooldown, state_dir=state)
    _ = briefs.resolve_brief(refiled, now=after_cooldown, state_dir=state)
    far_future = after_cooldown + dirty_report.RESOLVED_COOLDOWN_SECONDS * 10
    assert (
        _sweep(state, repo, now=after_cooldown + 120.0).dirty_brief_ids,
        _sweep(state, repo, now=far_future).dirty_brief_ids,
    ) == (
        (),
        (),
    )
    assert _open_dirty(state) == []

    (tree / "b").write_text("more\n", encoding="utf-8")
    _git(tree, "add", "b")
    _git(tree, "commit", "-qm", "add b")
    [changed] = _sweep(state, repo, now=far_future + 10.0).dirty_brief_ids
    [report] = _open_dirty(state)
    assert (report.id, "unmerged=2" in report.summary) == (changed, True)


def _write_dispatch(state: Path, did: str, payload: dict[str, object]) -> None:
    (state / "dispatches").mkdir(parents=True, exist_ok=True)
    (state / "dispatches" / f"{did}.json").write_text(
        json.dumps({"dispatch_id": did, **payload}), encoding="utf-8"
    )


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
    sup_tip, c1_tip = _head_oid(sup_wt), _head_oid(c1_wt)
    sup_ts = time.time() + 10.0
    now = sup_ts + 200.0
    rows: tuple[
        tuple[str, Path, float, dispatch_worktree_store.WorktreeStatus], ...
    ] = (
        ("d-sup", sup_wt, 100.0, "active"),
        ("d-c1", c1_wt, 100.0, "active"),
        ("d-pend", pend_wt, 100.0, "active"),
        ("d-oheld", held_wt, 100.0, "active"),
        ("d-osup", own_sup, 100.0, "active"),
        ("d-cyc1", cyc_wt, 100.0, "active"),
        ("d-late", early_wt, sup_ts + 5.0, "active"),
        ("d-new", repo / ".worktrees/dispatch-d-new", sup_ts, "merged"),
        ("d-act", repo / ".worktrees/dispatch-d-act", sup_ts, "active"),
    )
    for did, wt, ts, st in rows:
        dispatch_worktree.upsert_record(
            _rec(did, repo, wt, base, ts=ts, status=st), state
        )
    for did, rep, tip, ts in (
        ("d-c1", "d-c2", c1_tip, sup_ts - 2.0),
        ("d-c2", "d-new", "", sup_ts - 1.0),
        ("d-cyc1", "d-cyc2", _head_oid(cyc_wt), sup_ts - 2.0),
        ("d-cyc2", "d-cyc1", "", sup_ts - 1.0),
        ("d-late", "d-new", _head_oid(early_wt), sup_ts + 6.0),
    ):
        _write_dispatch(
            state,
            did,
            {
                "repo": str(repo),
                "superseded_by": rep,
                "superseded_at": ts,
                "superseded_tip": tip,
            },
        )
    _sup_hold(state, "d-sup", "d-new", sup_tip, sup_ts)
    _sup_hold(state, "d-pend", "d-act", _head_oid(pend_wt), sup_ts)
    _sup_hold(state, "d-oheld", "d-new", _head_oid(held_wt), sup_ts)
    merge_holds.add_hold(
        merge_holds.new_hold("d-oheld", "owner audit", "owner", source="cli"),
        state_dir=state,
    )
    _sup_hold(state, "d-osup", "d-new", _head_oid(own_sup), sup_ts, auth="owner")
    briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "old blocker", "blocked", "blocker", "demo", "d-sup"
        ),
        state_dir=state,
    )
    res = _sweep(state, repo, now=now)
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
    for did, tip in (("d-sup", sup_tip), ("d-c1", c1_tip)):
        assert (
            _git(
                repo, "rev-parse", f"refs/archive/cleanup/dispatch/{did}/{tip}"
            ).strip()
            == tip
        )
    by_id = {r.dispatch_id: r.status for r in dispatch_worktree.load_worktrees(state)}
    assert (by_id["d-sup"], by_id["d-c1"], by_id["d-pend"]) == (
        "reaped",
        "reaped",
        "active",
    )


def test_supersession_rejects_missing_scope_timestamps_cross_repo_and_new_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo, other = tmp_path / "state", tmp_path / "demo", tmp_path / "other"
    base, other_base = _init_repo(repo), _init_repo(other)
    no_rec = _dw(repo, "d-norec", "nr.txt")
    no_rep_rec = _dw(repo, "d-noreprec", "nrp.txt")
    no_ts = _dw(repo, "d-nots", "nt.txt")
    no_tip = _dw(repo, "d-notip", "ntp.txt")
    xrepo = _dw(repo, "d-xrepo", "xr.txt")
    moved = _dw(repo, "d-moved", "m1.txt")
    newer_edit = _dw(repo, "d-newedit", "ne.txt")
    left_bad = _dw(repo, "d-leftbad", "lb1.txt")
    moved_old_tip, left_old_tip = _head_oid(moved), _head_oid(left_bad)
    (moved / "m2.txt").write_text("unmatched\n", encoding="utf-8")
    _git(moved, "add", "m2.txt")
    _git(moved, "commit", "-qm", "unmatched commit")
    (left_bad / "lb2.txt").write_text("unmatched\n", encoding="utf-8")
    _git(left_bad, "add", "lb2.txt")
    _git(left_bad, "commit", "-qm", "unmatched leftover")
    shutil.rmtree(left_bad)
    sup_ts = time.time() + 5.0
    _touch_dirty(newer_edit, "recent.txt", sup_ts + 2.0)
    now = sup_ts + 20.0
    dispatch_worktree.upsert_record(
        _rec(
            "d-merged",
            repo,
            repo / ".worktrees/dispatch-d-merged",
            base,
            ts=sup_ts,
            status="merged",
        ),
        state,
    )
    dispatch_worktree.upsert_record(
        _rec(
            "d-other-merged",
            other,
            other / ".worktrees/dispatch-d-other-merged",
            other_base,
            ts=sup_ts,
            status="merged",
        ),
        state,
    )
    _write_dispatch(state, "d-json-merged", {"repo": str(repo), "status": "merged"})
    for did, wt in (
        ("d-noreprec", no_rep_rec),
        ("d-nots", no_ts),
        ("d-notip", no_tip),
        ("d-xrepo", xrepo),
        ("d-moved", moved),
        ("d-newedit", newer_edit),
        ("d-leftbad", left_bad),
    ):
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=100.0), state)
    _sup_hold(state, "d-norec", "d-merged", _head_oid(no_rec), sup_ts)
    _sup_hold(state, "d-noreprec", "d-json-merged", _head_oid(no_rep_rec), sup_ts)
    _sup_hold(state, "d-notip", "d-merged", "", sup_ts)
    _sup_hold(state, "d-xrepo", "d-other-merged", _head_oid(xrepo), sup_ts)
    _sup_hold(state, "d-moved", "d-merged", moved_old_tip, sup_ts)
    _sup_hold(state, "d-newedit", "d-merged", _head_oid(newer_edit), sup_ts)
    _sup_hold(state, "d-leftbad", "d-merged", left_old_tip, sup_ts)
    _write_dispatch(
        state,
        "d-nots",
        {
            "repo": str(repo),
            "superseded_by": "d-merged",
            "superseded_tip": _head_oid(no_ts),
        },
    )
    res = _sweep(state, repo, now=now)
    assert res.worktrees_reaped == ()
    assert "demo:dispatch/d-leftbad" not in res.branches_pruned
    assert all(
        p.exists()
        for p in (no_rec, no_rep_rec, no_ts, no_tip, xrepo, moved, newer_edit)
    )
    assert "dispatch/d-leftbad" in _git(repo, "branch", "--list", "dispatch/d-leftbad")


def test_auto_reaps_patch_id_landed_and_preserves_unique_or_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    _init_repo(repo)
    landed, partial = _dw(repo, "d-land", "land.txt"), _dw(repo, "d-part", "p1.txt")
    p1_sha = _head_oid(partial)
    (partial / "p2.txt").write_text("unique\n", encoding="utf-8")
    _git(partial, "add", "p2.txt")
    _git(partial, "commit", "-qm", "unique second")
    dirty_land, held_land, leftover, merge_wt = (
        _dw(repo, "d-dland", "dl.txt"),
        _dw(repo, "d-hland", "hl.txt"),
        _dw(repo, "d-leftland", "ll.txt"),
        _dw(repo, "d-mcommit", "m1.txt"),
    )
    shas = [_head_oid(wt) for wt in (landed, dirty_land, held_land, leftover, merge_wt)]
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


def test_auto_reaps_explicitly_abandoned_48h_dirty_and_refuses_unscoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo, other = tmp_path / "state", tmp_path / "demo", tmp_path / "other"
    _write_run(state, "r-old", "ended")
    base = _init_repo(repo)
    _init_repo(other)
    ab_ok = _dw(repo, "d-ab-ok")
    ts_only = _dw(repo, "d-ts-only")
    no_rec = _dw(repo, "d-no-rec")
    run_dirty = _add_worktree(repo, "run-r-old-u1", "run/r-old/u1")
    young = _dw(repo, "d-ab-young")
    edited = _dw(repo, "d-ab-edited")
    wrong_repo = _dw(repo, "d-ab-xrepo")
    bad_tip = _dw(repo, "d-ab-badtip")
    held = _dw(repo, "d-ab-held")
    ahead = _dw(repo, "d-ab-ahead", "u.txt")
    live = _dw(repo, "d-ab-live")
    for wt in (
        ab_ok,
        ts_only,
        no_rec,
        run_dirty,
        young,
        edited,
        wrong_repo,
        bad_tip,
        held,
        ahead,
        live,
    ):
        (wt / "scratch.tmp").write_text("old\n", encoding="utf-8")
    created = time.time() + 1.0
    abandoned_at = created + 5.0
    future_now = abandoned_at + 50 * 3600
    _touch_dirty(edited, "after.tmp", abandoned_at + 60.0)
    for did, wt in (
        ("d-ab-ok", ab_ok),
        ("d-ts-only", ts_only),
        ("d-ab-young", young),
        ("d-ab-edited", edited),
        ("d-ab-xrepo", wrong_repo),
        ("d-ab-badtip", bad_tip),
        ("d-ab-held", held),
        ("d-ab-ahead", ahead),
        ("d-ab-live", live),
    ):
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=created), state)
    ab_specs: tuple[tuple[str, Path, Path, str, float], ...] = (
        ("d-ab-ok", repo, ab_ok, base, abandoned_at),
        ("d-no-rec", repo, no_rec, base, abandoned_at),
        ("d-ab-young", repo, young, base, future_now - 12 * 3600),
        ("d-ab-edited", repo, edited, base, abandoned_at),
        ("d-ab-xrepo", other, wrong_repo, base, abandoned_at),
        ("d-ab-badtip", repo, bad_tip, "0" * 40, abandoned_at),
        ("d-ab-held", repo, held, base, abandoned_at),
        ("d-ab-ahead", repo, ahead, _head_oid(ahead), abandoned_at),
        ("d-ab-live", repo, live, base, abandoned_at),
    )
    for did, rec_repo, rec_wt, tip, ab_ts in ab_specs:
        _write_dispatch(
            state,
            did,
            {
                "repo": str(rec_repo),
                "worktree": str(rec_wt),
                "branch": f"dispatch/{did}",
                "status": "abandoned",
                "abandoned_at": ab_ts,
                "abandoned_tip": tip,
            },
        )
    merge_holds.add_hold(
        merge_holds.new_hold("d-ab-held", "keep for review", "lead"), state_dir=state
    )
    res = _sweep(
        state,
        repo,
        herdr=_fake_herdr(panes=[{"pane_id": "w1:p9", "cwd": str(live)}]),
        now=future_now,
    )
    assert res.worktrees_reaped == ("d-ab-ok",)
    assert {
        "d-ts-only: dirty",
        "d-no-rec: dirty",
        "run-r-old-u1: dirty",
        "d-ab-young: dirty",
        "d-ab-edited: dirty",
        "d-ab-xrepo: dirty",
        "d-ab-badtip: dirty",
        "d-ab-held: merge hold",
        "d-ab-ahead: dirty",
        "d-ab-live: active",
    } <= set(res.worktrees_refused)
    assert ab_ok.exists() is False
    assert all(
        p.exists()
        for p in (
            ts_only,
            no_rec,
            run_dirty,
            young,
            edited,
            wrong_repo,
            bad_tip,
            held,
            ahead,
            live,
        )
    )


def test_clean_sweep_releases_missing_receipt_panes_when_superseded_or_landed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    base = _init_repo(repo)
    sup_wt, cp_wt, uniq_wt, edited_wt = (
        _dw(repo, "d-psup", "s.txt"),
        _dw(repo, "d-pcp", "cp.txt"),
        _dw(repo, "d-puniq", "u.txt"),
        _dw(repo, "d-pedit", "e.txt"),
    )
    (sup_wt / "dirty.txt").write_text("scratch\n", encoding="utf-8")
    cp_sha = _head_oid(cp_wt)
    (repo / "m.txt").write_text("m\n", encoding="utf-8")
    _git(repo, "add", "m.txt")
    _git(repo, "commit", "-qm", "move master")
    _git(repo, "cherry-pick", cp_sha)
    sup_ts = time.time() + 10.0
    _touch_dirty(edited_wt, "newer.txt", sup_ts + 5.0)
    now = sup_ts + 20.0
    rows: tuple[
        tuple[str, Path, float, dispatch_worktree_store.WorktreeStatus], ...
    ] = (
        ("d-psup", sup_wt, 100.0, "active"),
        ("d-pcp", cp_wt, 100.0, "active"),
        ("d-puniq", uniq_wt, 100.0, "active"),
        ("d-pedit", edited_wt, 100.0, "active"),
        ("d-merged", repo / ".worktrees/dispatch-d-merged", sup_ts, "merged"),
    )
    for did, wt, ts, st in rows:
        dispatch_worktree.upsert_record(
            _rec(did, repo, wt, base, ts=ts, status=st), state
        )
    _sup_hold(state, "d-psup", "d-merged", _head_oid(sup_wt), sup_ts)
    _sup_hold(state, "d-pedit", "d-merged", _head_oid(edited_wt), sup_ts)
    panes = [
        {
            "pane_id": f"w:p{i}",
            "workspace_id": "w",
            "agent_status": "done",
            "cwd": str(wt),
        }
        for i, wt in enumerate((sup_wt, cp_wt, uniq_wt, edited_wt), start=1)
    ]
    herdr = _fake_herdr(
        panes=panes, workspaces=[{"workspace_id": "w", "label": "ap:ao"}]
    )
    res = clean.run_clean(
        clean.CleanOptions(dry_run=False, apply=False),
        now=now,
        runner=herdr,
        state_dir=state,
    )
    assert res.cleanup is not None
    assert (set(res.closed_panes), set(res.held_panes), res.dirty_lines) == (
        {"w:p2"},
        {"w:p1", "w:p3", "w:p4"},
        (),
    )
    assert set(res.cleanup.worktrees_reaped) == {"d-pcp"}
    assert (sup_wt / "dirty.txt").read_text() == "scratch\n"
    assert [p.exists() for p in (sup_wt, cp_wt, uniq_wt, edited_wt)] == [
        True,
        False,
        True,
        True,
    ]


def test_review_edge_cases_dual_holds_merged_superseded_and_force_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    _write_run(state, "r-ended", "ended")
    base = _init_repo(repo)
    dual_wt = _dw(repo, "d-dual", "dual.txt")
    msup_wt = _dw(repo, "d-msup")
    mdrift_wt = _dw(repo, "d-mdrift")
    mleft_wt = _dw(repo, "d-mleft")
    run_land = _add_worktree(
        repo, "run-r-ended-u9", "run/r-ended/u9", commit_file="r9.txt"
    )
    cp_wt = _dw(repo, "d-nogate", "ng.txt")
    run_sha, cp_sha = _head_oid(run_land), _head_oid(cp_wt)
    mleft_tip = _head_oid(mleft_wt)
    shutil.rmtree(mleft_wt)
    _commit_file(repo, "advance.txt", "advance master")
    _git(repo, "cherry-pick", run_sha)
    _git(repo, "cherry-pick", cp_sha)
    _git(mdrift_wt, "merge", "--ff-only", "master")
    sup_ts = time.time() + 10.0
    now = sup_ts + 200.0
    for did, wt, st in (
        ("d-m", repo / ".worktrees/dispatch-d-m", "merged"),
        ("d-act", repo / ".worktrees/dispatch-d-act", "active"),
        ("d-dual", dual_wt, "active"),
        ("d-msup", msup_wt, "active"),
        ("d-mdrift", mdrift_wt, "active"),
        ("d-mleft", mleft_wt, "active"),
    ):
        dispatch_worktree.upsert_record(
            _rec(
                did,
                repo,
                wt,
                base,
                ts=sup_ts if did in {"d-m", "d-act"} else 100.0,
                status=st,
            ),
            state,
        )
    _sup_hold(state, "d-dual", "d-m", _head_oid(dual_wt), sup_ts)
    _sup_hold(state, "d-dual", "d-act", _head_oid(dual_wt), sup_ts)
    _sup_hold(state, "d-msup", "d-m", _head_oid(msup_wt), sup_ts)
    _sup_hold(state, "d-mdrift", "d-m", base, sup_ts)
    _sup_hold(state, "d-mleft", "d-m", mleft_tip, sup_ts)
    no_force = cleanup_worktrees.reap_worktrees(
        (repo,), make_runner("git"), cleanup_worktrees.ReapScope(apply=False)
    )
    assert "d-nogate" not in no_force.reaped
    res = _sweep(state, repo, now=now)
    assert set(res.worktrees_reaped) == {"d-msup", "d-nogate"}
    assert "demo:dispatch/d-mleft" in res.branches_pruned
    assert {
        "d-dual: merge hold",
        "d-mdrift: merge hold",
        "run-r-ended-u9: unmerged",
    } <= set(res.worktrees_refused)
    assert [p.exists() for p in (msup_wt, cp_wt, dual_wt, mdrift_wt, run_land)] == [
        False,
        False,
        True,
        True,
        True,
    ]


def test_abandonment_rejects_omitted_empty_or_mismatched_worktree_and_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    base = _init_repo(repo)
    cases = {
        did: _dw(repo, did)
        for did in (
            "d-ab-both",
            "d-ab-nowt",
            "d-ab-emptywt",
            "d-ab-nobr",
            "d-ab-emptybr",
            "d-ab-badwt",
            "d-ab-badbr",
        )
    }
    for wt in cases.values():
        (wt / "scratch.tmp").write_text("old\n", encoding="utf-8")
    created = time.time() + 1.0
    abandoned_at = created + 5.0
    future_now = abandoned_at + 50 * 3600
    for did, wt in cases.items():
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=created), state)
    payloads: dict[str, dict[str, object]] = {
        "d-ab-both": {},
        "d-ab-nowt": {"branch": "dispatch/d-ab-nowt"},
        "d-ab-emptywt": {"worktree": "", "branch": "dispatch/d-ab-emptywt"},
        "d-ab-nobr": {"worktree": str(cases["d-ab-nobr"])},
        "d-ab-emptybr": {"worktree": str(cases["d-ab-emptybr"]), "branch": "  "},
        "d-ab-badwt": {
            "worktree": str(cases["d-ab-both"]),
            "branch": "dispatch/d-ab-badwt",
        },
        "d-ab-badbr": {
            "worktree": str(cases["d-ab-badbr"]),
            "branch": "dispatch/d-ab-both",
        },
    }
    for did, extra in payloads.items():
        _write_dispatch(
            state,
            did,
            {
                "repo": str(repo),
                "status": "abandoned",
                "abandoned_at": abandoned_at,
                "abandoned_tip": base,
                **extra,
            },
        )
    by_id = {
        "d-ab-emptybr": cleanup_proofs.BoundRecord(
            "d-ab-emptybr",
            repo.resolve(),
            cases["d-ab-emptybr"].resolve(),
            "dispatch/d-ab-emptybr",
            created,
            "active",
        )
    }
    direct = cleanup_abandon.resolve_abandoned(
        (
            cleanup_proofs.AbandonRaw(
                "d-ab-emptybr",
                repo.resolve(),
                cases["d-ab-emptybr"].resolve(),
                "",
                base,
                abandoned_at,
            ),
        ),
        by_id,
        frozenset(),
        future_now,
    )
    assert direct == {}
    res = _sweep(state, repo, now=future_now)
    assert res.worktrees_reaped == ()
    assert {f"{did}: dirty" for did in cases} <= set(res.worktrees_refused)
    assert all(wt.exists() for wt in cases.values())


def test_newer_ignored_files_block_forced_abandoned_and_superseded_reap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    state, repo = tmp_path / "state", tmp_path / "demo"
    _init_repo(repo)
    (repo / ".gitignore").write_text("*.ign\nignored_dir/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-qm", "add gitignore")
    base = _git(repo, "rev-parse", "HEAD").strip()

    ab_file = _dw(repo, "d-ab-ignfile")
    ab_dir = _dw(repo, "d-ab-igndir")
    ab_locked = _dw(repo, "d-ab-ignlocked")
    ab_old = _dw(repo, "d-ab-ignold")
    sup_dirty = _dw(repo, "d-sup-igndirty", "sd.txt")
    sup_clean = _dw(repo, "d-sup-ignclean", "sc.txt")
    sup_clean_sha = _head_oid(sup_clean)
    _commit_file(repo, "advance-ign.txt", "advance")
    _git(repo, "cherry-pick", sup_clean_sha)
    for wt in (ab_file, ab_dir, ab_locked, ab_old, sup_dirty):
        (wt / "old.tmp").write_text("old\n", encoding="utf-8")
    nested_file = ab_file / "nested" / "sub" / "cache\rentry.ign"
    nested_file.parent.mkdir(parents=True)
    nested_file.write_text("v1\n", encoding="utf-8")
    nested_file.with_name("cache\nentry.ign").touch()
    dir_file = ab_dir / "ignored_dir" / "deep" / "cache.bin"
    dir_file.parent.mkdir(parents=True)
    dir_file.write_text("v1\n", encoding="utf-8")
    locked_dir = ab_locked / "ignored_dir" / "locked"
    locked_dir.mkdir(parents=True)
    (locked_dir / "hidden.bin").write_text("v1\n", encoding="utf-8")
    (ab_old / "old.ign").touch()
    sup_dirty_ign = sup_dirty / "nested" / "sub" / "wip.ign"
    sup_dirty_ign.parent.mkdir(parents=True)
    sup_dirty_ign.write_text("v1\n", encoding="utf-8")
    sup_clean_ign = sup_clean / "nested" / "sub" / "wip.ign"
    sup_clean_ign.parent.mkdir(parents=True)
    sup_clean_ign.write_text("v1\n", encoding="utf-8")

    created = time.time() + 1.0
    cutoff = created + 5.0
    future_now = cutoff + 50 * 3600
    for newer in (nested_file, dir_file, sup_dirty_ign, sup_clean_ign):
        os.utime(newer, (cutoff + 60.0, cutoff + 60.0))
    idx = Path(_git(ab_file, "rev-parse", "--git-path", "index").strip())
    idx_path = idx if idx.is_absolute() else ab_file / idx
    assert max(ab_file.stat().st_mtime, ab_file.stat().st_ctime) < cutoff
    assert max(idx_path.stat().st_mtime, idx_path.stat().st_ctime) < cutoff

    dispatch_worktree.upsert_record(
        _rec(
            "d-merged",
            repo,
            repo / ".worktrees/dispatch-d-merged",
            base,
            ts=cutoff,
            status="merged",
        ),
        state,
    )
    for did, wt in (
        ("d-ab-ignfile", ab_file),
        ("d-ab-igndir", ab_dir),
        ("d-ab-ignlocked", ab_locked),
        ("d-ab-ignold", ab_old),
        ("d-sup-igndirty", sup_dirty),
        ("d-sup-ignclean", sup_clean),
    ):
        dispatch_worktree.upsert_record(_rec(did, repo, wt, base, ts=created), state)
    for did, wt in (
        ("d-ab-ignfile", ab_file),
        ("d-ab-igndir", ab_dir),
        ("d-ab-ignlocked", ab_locked),
        ("d-ab-ignold", ab_old),
    ):
        _write_dispatch(
            state,
            did,
            {
                "repo": str(repo),
                "worktree": str(wt),
                "branch": f"dispatch/{did}",
                "status": "abandoned",
                "abandoned_at": cutoff,
                "abandoned_tip": base,
            },
        )
    _sup_hold(state, "d-sup-igndirty", "d-merged", _head_oid(sup_dirty), cutoff)
    _sup_hold(state, "d-sup-ignclean", "d-merged", sup_clean_sha, cutoff)

    locked_dir.chmod(0o000)
    try:
        res = _sweep(state, repo, now=future_now)
    finally:
        locked_dir.chmod(0o700)
    # Age makes an ignored file no dirt, but nobody has saved it: the tree stays.
    assert res.worktrees_reaped == ()
    assert any(
        why.startswith("d-ab-ignold: ") and "'old.ign'" in why
        for why in res.worktrees_refused
    )
    assert (ab_old / "old.ign").is_file()
    (ab_old / "old.ign").unlink()
    locked_dir.chmod(0o000)
    try:
        again = _sweep(state, repo, now=future_now)
    finally:
        locked_dir.chmod(0o700)
    assert again.worktrees_reaped == ("d-ab-ignold",)
    assert {
        "d-ab-ignfile: dirty",
        "d-ab-igndir: dirty",
        "d-ab-ignlocked: dirty",
        "d-sup-igndirty: dirty",
        "d-sup-ignclean: unmerged",
    } <= set(res.worktrees_refused)
    assert ab_old.exists() is False
    assert all(wt.exists() for wt in (ab_file, ab_dir, ab_locked, sup_dirty, sup_clean))


def test_dirty_report_skips_active_dispatches_and_dedupes_unchanged_worktrees(
    tmp_path: Path,
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    base = _init_repo(repo)
    active_wt = _add_worktree(repo, "dispatch-d-active", "dispatch/d-active")
    failed_wt = _add_worktree(repo, "dispatch-d-failed", "dispatch/d-failed")
    dispatch_worktree.upsert_record(
        _rec("d-active", repo, active_wt, base, division="alpha", status="active"),
        state,
    )
    dispatch_worktree.upsert_record(
        _rec("d-failed", repo, failed_wt, base, division="alpha", status="failed"),
        state,
    )
    alias = tmp_path / "failed-link"
    alias.symlink_to(failed_wt)

    active_item = dirty_report.DirtyItem(
        "alpha", "demo", str(active_wt), "dispatch/d-active", "1 tracked", "1 file", 0
    )
    active_sub = dirty_report.DirtyItem(
        "alpha",
        "demo",
        str(active_wt / "sub"),
        "dispatch/d-active",
        "1 tracked",
        "1 file",
        0,
    )
    failed_item = dirty_report.DirtyItem(
        "alpha", "demo", str(failed_wt), "dispatch/d-failed", "1 tracked", "1 file", 0
    )
    alias_item = dirty_report.DirtyItem(
        "alpha", "demo", str(alias), "dispatch/d-failed", "1 tracked", "1 file", 0
    )

    assert (
        dirty_report.report_dirty_items(
            [active_item, active_sub], scope="worktrees", state_dir=state
        )
        == ()
    )

    [first] = dirty_report.report_dirty_items(
        [active_item, failed_item, alias_item], scope="worktrees", state_dir=state
    )
    assert first.count == 1
    assert (
        dirty_report.report_dirty_items([alias_item], scope="panes", state_dir=state)
        == ()
    )
    [repeat] = dirty_report.report_dirty_items(
        [failed_item], scope="worktrees", state_dir=state
    )
    assert repeat.brief_id == first.brief_id
    assert len(_open_dirty(state)) == 1


@pytest.mark.parametrize("scope", ["panes", "worktrees"])
def test_resolved_dirty_alert_cools_down_until_fingerprint_changes_or_expiry(
    tmp_path: Path, scope: str
) -> None:
    state, repo = tmp_path / "state", tmp_path / "demo"
    state.mkdir()
    _init_repo(repo)
    item = dirty_report.DirtyItem(
        "alpha", "demo", str(repo), "master", "1 tracked (a.py)", "1 file changed", 0
    )
    t0 = 20_000.0
    [first] = dirty_report.report_dirty_items(
        [item], scope=scope, state_dir=state, now=t0
    )
    _ = briefs.resolve_brief(first.brief_id, now=t0, state_dir=state)

    # Same fingerprint within cooldown: suppressed across both scopes.
    assert (
        dirty_report.report_dirty_items(
            [item], scope=scope, state_dir=state, now=t0 + 120.0
        )
        == ()
    )
    other_scope = "worktrees" if scope == "panes" else "panes"
    assert (
        dirty_report.report_dirty_items(
            [item], scope=other_scope, state_dir=state, now=t0 + 120.0
        )
        == ()
    )

    # Fingerprint change during cooldown: re-alerts immediately.
    changed = dirty_report.DirtyItem(
        "alpha",
        "demo",
        str(repo),
        "master",
        "2 tracked (a.py, b.py)",
        "2 files changed",
        0,
    )
    [re_alert] = dirty_report.report_dirty_items(
        [changed], scope=scope, state_dir=state, now=t0 + 180.0
    )
    assert re_alert.brief_id != first.brief_id
    _ = briefs.resolve_brief(re_alert.brief_id, now=t0 + 180.0, state_dir=state)

    # After cooldown expires with unchanged fingerprint: re-alerts again.
    t_expired = t0 + 180.0 + dirty_report.RESOLVED_COOLDOWN_SECONDS + 1.0
    [after_expiry] = dirty_report.report_dirty_items(
        [changed], scope=scope, state_dir=state, now=t_expired
    )
    assert after_expiry.brief_id != re_alert.brief_id


def test_returned_dispatch_allows_record_cleanup_with_archived_tip(
    tmp_path: Path,
) -> None:
    state, repo = tmp_path / "state", tmp_path / "repo"
    (state / "dispatches").mkdir(parents=True)
    base = _init_repo(repo)
    did = "d-archived"
    worktree = _dw(repo, did, "archived.txt")
    tip = _head_oid(worktree)
    _ = _git(repo, "worktree", "remove", str(worktree))
    _ = _git(repo, "update-ref", f"refs/archive/cleanup/dispatch/{did}/{tip}", tip)
    _ = _git(repo, "branch", "-D", f"dispatch/{did}")
    _write_dispatch(state, did, {"machine": "archive-test"})
    store = state / "offload-returns.json"
    pending = {"dispatch_id": did, "status": "active"}
    returned = pending | {"status": "returned"}
    _ = store.write_text(json.dumps([pending, returned]), encoding="utf-8")
    assert cleanup_gone_checks.offload_refusals(state, [did]) == {
        did: "remote return pending"
    }
    _ = store.write_text(json.dumps([returned]), encoding="utf-8")
    assert cleanup_gone_checks.offload_refusals(state, [did]) == {}
    record = _rec(did, repo, worktree, base)
    git = make_runner("git")
    assert cleanup_gone_checks.branch_refusals(git, [record]) == {}
    _ = _git(repo, "update-ref", f"refs/heads/keep/{did}", tip)
    assert cleanup_gone_checks.branch_refusals(git, [record]) == {
        did: "another ref has unlanded commits"
    }


def test_conflicting_archive_keeps_worktree_and_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    did = "d-conflicting-archive"
    worktree = _dw(repo, did, "work.txt")
    tip = _head_oid(worktree)
    branch = f"dispatch/{did}"
    _ = _git(repo, "update-ref", f"refs/archive/cleanup/{branch}/{tip}", base)
    git = make_runner("git")
    info = cleanup_git.repo_info(git, repo, include_runs=False)
    assert info is not None
    guard = cleanup_git.BranchDeleteGuard(force_branch=True, expected_oid=tip)
    assert not cleanup_git.remove_worktree_and_branch(
        git, info, worktree, branch, guard=guard
    )
    assert worktree.is_dir()
    assert _head_oid(worktree) == tip
