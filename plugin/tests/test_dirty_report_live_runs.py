"""Regression tests: live run branches and dirty reports closed with evidence."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import briefs, cleanup, dirty_report, host_config
from test_cleanup_worktrees import _add_worktree, _fake_herdr, _git, _init_repo

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _write_run(state: Path, run_id: str, status: str) -> None:
    (state / "runs" / run_id).mkdir(parents=True, exist_ok=True)
    (state / "runs" / run_id / "run.json").write_text(
        json.dumps({"id": run_id, "status": status}), encoding="utf-8"
    )


def _sweep(state: Path, repo: Path) -> cleanup.CleanupResult:
    return cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=False,
            apply_worktrees=True,
            state_dir=state,
            host=host_config.HostConfig(projects=(repo,)),
            herdr=_fake_herdr(),
            now=10_000.0,
        )
    )


def _open_dirty(state: Path) -> list[briefs.Brief]:
    found = briefs.list_briefs(state_dir=state)
    return [b for b in found if b.title == dirty_report.HANDOFF_TITLE]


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
    assert res.worktrees_reaped == ()
    assert set(res.worktrees_refused) >= {
        "run-sidecar-u2: active",
        "run-sidecar-u3: active",
    }
    assert res.dirty_brief_ids == ()
    assert unmerged.exists()
    assert merged.exists()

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
    assert _sweep(state, repo).dirty_brief_ids == ()
    assert _sweep(state, repo).dirty_brief_ids == ()
    assert _open_dirty(state) == []

    (tree / "b").write_text("more\n", encoding="utf-8")
    _git(tree, "add", "b")
    _git(tree, "commit", "-qm", "add b")
    [changed] = _sweep(state, repo).dirty_brief_ids
    [report] = _open_dirty(state)
    assert report.id == changed
    assert "unmerged=2" in report.summary
