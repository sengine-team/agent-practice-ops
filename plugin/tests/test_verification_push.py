"""Tests for land-and-push protection (G1) against a bare-repo origin."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from agent_ops import (
    briefs,
    dispatch_worktree,
    dispatch_worktree_merge,
    dispatch_worktree_store,
    dispatch_worktree_target,
    merge_holds,
    pipeline_git,
    verification_push,
)
from agent_ops.commands import make_runner


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_repo_with_origin(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=master", str(origin)],
        capture_output=True,
        text=True,
        check=True,
    )
    repo = tmp_path / "repo"
    subprocess.run(
        ["git", "clone", str(origin), str(repo)],
        capture_output=True,
        text=True,
        check=True,
    )
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    _git(repo, "push", "-u", "origin", "master")
    return repo, origin


def _make_dispatch(
    repo: Path,
    state_dir: Path,
    dispatch_id: str,
    filename: str,
    content: str,
) -> tuple[dispatch_worktree_store.DispatchWorktree, str]:
    rec = dispatch_worktree.prepare_build_worktree(
        repo,
        dispatch_id,
        "practice",
        f"pane-{dispatch_id}",
        state_dir=state_dir,
    )
    assert rec is not None
    wt = Path(rec.worktree)
    (wt / filename).write_text(content, encoding="utf-8")
    _git(wt, "add", filename)
    _git(wt, "commit", "-m", f"add {filename}")
    commit = _git(wt, "rev-parse", "HEAD")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "practice",
            f"gate: pass {dispatch_id}",
            f"commit: {commit}\n",
            "info",
            repo.name,
            dispatch_id,
        ),
        state_dir=state_dir,
    )
    return rec, commit


def _advance_origin(tmp_path: Path, origin: Path, filename: str = "other.txt") -> str:
    peer = tmp_path / f"peer-{filename}"
    subprocess.run(
        ["git", "clone", str(origin), str(peer)],
        capture_output=True,
        text=True,
        check=True,
    )
    _git(peer, "config", "user.name", "Peer User")
    _git(peer, "config", "user.email", "peer@example.com")
    (peer / filename).write_text("from peer\n", encoding="utf-8")
    _git(peer, "add", filename)
    _git(peer, "commit", "-m", f"peer {filename}")
    _git(peer, "push", "origin", "master")
    return _git(peer, "rev-parse", "HEAD")


def test_integrator_merge_pushes_to_origin(tmp_path: Path) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    state_dir = tmp_path / "state"
    rec, _ = _make_dispatch(repo, state_dir, "d-20261220-0001-aaaa", "a.txt", "a\n")

    res = dispatch_worktree_merge.integrate_dispatch(
        rec, state_dir=state_dir, agent_statuses={rec.agent: "idle"}
    )

    assert res.outcome == "merged"
    local_head = _git(repo, "rev-parse", "refs/heads/master")
    origin_head = _git(origin, "rev-parse", "refs/heads/master")
    assert local_head == origin_head
    assert verification_push.push_hold(repo, "master", state_dir=state_dir) is None


def test_pipeline_land_pushes_to_origin_without_opt_in_flag(tmp_path: Path) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    state_dir = tmp_path / "state"
    rec, commit = _make_dispatch(
        repo, state_dir, "d-20261220-0002-bbbb", "b.txt", "b\n"
    )

    landed = pipeline_git.fast_forward_land(
        rec,
        pipeline_git.LandOptions(
            commit=commit, target_branch="master", push=False, state_dir=state_dir
        ),
    )

    assert landed.ok
    assert landed.pushed
    assert _git(origin, "rev-parse", "refs/heads/master") == commit
    assert verification_push.push_hold(repo, "master", state_dir=state_dir) is None
    [row] = json.loads(
        (state_dir / "dispatch-worktrees.json").read_text(encoding="utf-8")
    )
    assert row["landed_commit"] == commit


def test_moved_origin_not_forced_files_blocker_and_holds_next_merge(
    tmp_path: Path,
) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    state_dir = tmp_path / "state"
    rec1, _ = _make_dispatch(repo, state_dir, "d-20261220-0003-cccc", "c.txt", "c\n")
    peer_sha = _advance_origin(tmp_path, origin, "remote.txt")

    res1 = dispatch_worktree_merge.integrate_dispatch(
        rec1, state_dir=state_dir, agent_statuses={rec1.agent: "idle"}
    )

    assert res1.outcome == "merged"
    assert res1.brief_id
    # Origin was not force-overwritten.
    assert _git(origin, "rev-parse", "refs/heads/master") == peer_sha
    open_blockers = [
        b
        for b in briefs.list_briefs("practice", state_dir=state_dir)
        if b.severity == "blocker" and b.status == "open"
    ]
    assert len(open_blockers) == 1
    assert open_blockers[0].id == res1.brief_id
    assert verification_push.push_hold(repo, "master", state_dir=state_dir) is not None

    # A second merge is held until a push succeeds.
    rec2, commit2 = _make_dispatch(
        repo, state_dir, "d-20261220-0004-dddd", "d.txt", "d\n"
    )
    res2 = dispatch_worktree_merge.integrate_dispatch(
        rec2, state_dir=state_dir, agent_statuses={rec2.agent: "idle"}
    )
    assert res2.outcome == "pending"
    assert "Push hold" in res2.detail

    land2 = pipeline_git.fast_forward_land(
        rec2,
        pipeline_git.LandOptions(
            commit=commit2, target_branch="master", push=False, state_dir=state_dir
        ),
    )
    assert not land2.ok
    assert "Push hold" in land2.detail

    # Once master is reconciled and pushed, the hold clears and the next merge lands & pushes.
    _git(repo, "pull", "--no-rebase", "--no-edit", "origin", "master")
    _git(repo, "push", "origin", "master")

    res2_after = dispatch_worktree_merge.integrate_dispatch(
        rec2, state_dir=state_dir, agent_statuses={rec2.agent: "idle"}
    )
    assert res2_after.outcome == "merged"
    local_head = _git(repo, "rev-parse", "refs/heads/master")
    origin_head = _git(origin, "rev-parse", "refs/heads/master")
    assert local_head == origin_head
    assert verification_push.push_hold(repo, "master", state_dir=state_dir) is None


def test_remote_failures_reuse_only_their_own_blocker(tmp_path: Path) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    state = tmp_path / "state"
    mirror = tmp_path / "mirror.git"
    _git(tmp_path, "clone", "--bare", str(origin), str(mirror))
    _git(repo, "remote", "add", "mirror", str(mirror))
    initial = _git(repo, "rev-parse", "master")
    rec, tip = _make_dispatch(repo, state, "d-20261220-1111-a111", "change", "new")
    _git(repo, "merge", "--ff-only", tip)
    _advance_origin(tmp_path, origin, "primary")
    _advance_origin(tmp_path, mirror, "secondary")
    run = make_runner("git")

    def publish(remote: str) -> tuple[bool, str, str]:
        return dispatch_worktree_target.push_landed_target(
            rec, ("master", tip), run, remote=remote, state_dir=state
        )

    origin_failure = publish("origin")
    mirror_failure = publish("mirror")
    assert not origin_failure[0]
    assert not mirror_failure[0]
    assert publish("mirror")[2] == mirror_failure[2] != origin_failure[2]
    blockers = [
        b
        for b in briefs.list_briefs("practice", state_dir=state)
        if b.severity == "blocker"
    ]
    assert len(blockers) == 2
    assert {b.repo for b in blockers} == {str(repo.resolve())}
    _git(mirror, "update-ref", "refs/heads/master", initial)
    assert publish("mirror")[0]
    assert [
        b.id
        for b in briefs.list_briefs("practice", state_dir=state)
        if b.severity == "blocker"
    ] == [origin_failure[2]]
    assert (
        verification_push.push_hold(repo, "master", remote="mirror", state_dir=state)
        is None
    )
    held = verification_push.push_hold(repo, "master", state_dir=state)
    assert held is not None
    assert held.brief_id == origin_failure[2]
    next_rec, commit = _make_dispatch(
        repo, state, "d-20261220-1112-a222", "more", "data"
    )
    result = pipeline_git.fast_forward_land(
        next_rec,
        pipeline_git.LandOptions(
            commit, "master", push=True, remote="mirror", state_dir=state
        ),
    )
    assert not result.ok
    assert "Push hold" in result.detail
    assert _git(mirror, "rev-parse", "master") == tip


def test_legacy_push_hold_is_origin_only(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_origin(tmp_path)
    path = tmp_path / "verification/push-holds.json"
    path.parent.mkdir()
    row = {
        "repo": str(repo),
        "target": "master",
        "commit": _git(repo, "rev-parse", "HEAD"),
        "detail": "old",
    }
    path.write_text(json.dumps([row]))
    assert (
        verification_push.push_hold(repo, "master", remote="mirror", state_dir=tmp_path)
        is None
    )
    assert not verification_push.clear_push_hold(
        repo, "master", remote="mirror", state_dir=tmp_path
    )
    held = verification_push.push_hold(repo, "master", state_dir=tmp_path)
    assert held
    assert held.remote == "origin"


@pytest.mark.parametrize("pipeline", [False, True])
def test_retry_needs_matching_tip_and_clear_landing_holds(
    tmp_path: Path, *, pipeline: bool
) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    state = tmp_path / "state"
    published = _git(origin, "rev-parse", "master")
    _git(repo, "commit", "--allow-empty", "-m", "retry")
    retry = _git(repo, "rev-parse", "master")
    hold = verification_push.record_push_hold(
        verification_push.PushHold(str(repo), "master", retry, "retry"), state_dir=state
    )
    rec, tip = _make_dispatch(repo, state, "d-20261220-1113-a333", "next", "more")
    other = merge_holds.add_hold(
        merge_holds.new_hold(rec.dispatch_id, "review", "lead"), state_dir=state
    )

    def land() -> bool:
        if pipeline:
            return pipeline_git.fast_forward_land(
                rec, pipeline_git.LandOptions(tip, "master", state_dir=state)
            ).ok
        return (
            dispatch_worktree_merge.integrate_dispatch(
                rec, state_dir=state, agent_statuses={rec.agent: "idle"}
            ).outcome
            == "merged"
        )

    assert not land()
    assert _git(origin, "rev-parse", "master") == published
    _ = merge_holds.release_hold(other.id, {}, state_dir=state)
    assert verification_push.push_hold(repo, "master", state_dir=state) == hold
    assert land()
    assert _git(origin, "rev-parse", "master") == _git(repo, "rev-parse", "master")
    assert verification_push.push_hold(repo, "master", state_dir=state) is None


def test_already_landed_pipeline_does_not_publish_unrelated_work(
    tmp_path: Path,
) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    published = _git(origin, "rev-parse", "master")
    rec, tip = _make_dispatch(repo, tmp_path, "d-20261220-1114-a444", "prior", "prior")
    _git(repo, "merge", "--ff-only", tip)
    _git(repo, "commit", "--allow-empty", "-m", "unpublished")
    result = pipeline_git.fast_forward_land(
        rec, pipeline_git.LandOptions(tip, "master", state_dir=tmp_path)
    )
    assert result.ok
    assert not result.pushed
    assert _git(origin, "rev-parse", "master") == published


@pytest.mark.parametrize("legacy", [False, True])
def test_retry_never_publishes_unverified_work(tmp_path: Path, *, legacy: bool) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    initial = _git(origin, "rev-parse", "master")
    _git(repo, "commit", "--allow-empty", "-m", "held")
    tip = _git(repo, "rev-parse", "master")
    state = tmp_path / "state"
    if legacy:
        file = state / "verification/push-holds.json"
        file.parent.mkdir(parents=True)
        file.write_text(
            json.dumps(
                [
                    {
                        "repo": str(repo),
                        "target": "master",
                        "commit": tip,
                        "detail": "unknown destination",
                    }
                ]
            )
        )
    else:
        verification_push.record_push_hold(
            verification_push.PushHold(str(repo), "master", tip, "failed"),
            state_dir=state,
        )
        _git(repo, "commit", "--allow-empty", "-m", "unreviewed")
    assert dispatch_worktree_target.push_hold_detail(
        str(repo), "master", make_runner("git"), state_dir=state
    )
    assert _git(origin, "rev-parse", "master") == initial
    assert verification_push.push_hold(repo, "master", state_dir=state) is not None


def test_repository_and_replacement_holds_are_isolated(tmp_path: Path) -> None:
    def record(name: str, commit: str) -> verification_push.PushHold:
        return verification_push.record_push_hold(
            verification_push.PushHold(
                str(tmp_path / name / "repo"), "master", commit, "failed"
            ),
            state_dir=tmp_path,
        )

    original = record("one", "a")
    other = record("two", "b")
    replacement = record("one", "c")
    assert not verification_push.clear_push_hold(
        original.repo, "master", state_dir=tmp_path, expected=original
    )
    assert (
        verification_push.push_hold(
            tmp_path / "one/../one/repo", "master", state_dir=tmp_path
        )
        == replacement
    )
    assert (
        verification_push.push_hold(other.repo, "master", state_dir=tmp_path) == other
    )


def test_direct_batch_publication_respects_nonretryable_hold(tmp_path: Path) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    initial = _git(origin, "rev-parse", "master")
    rec, tip = _make_dispatch(repo, tmp_path, "d-20261220-1115-a555", "held", "held")
    _git(repo, "merge", "--ff-only", tip)
    held = verification_push.record_push_hold(
        verification_push.PushHold(str(repo), "master", tip, "unknown", retry=False),
        state_dir=tmp_path,
    )
    assert dispatch_worktree_target.push_landed_target(
        rec, ("master", tip), make_runner("git"), state_dir=tmp_path
    ) == (False, held.detail, held.brief_id)
    assert _git(origin, "rev-parse", "master") == initial
    assert verification_push.push_hold(repo, "master", state_dir=tmp_path) == held


def test_explicit_push_checks_already_landed_commit_on_destination(
    tmp_path: Path,
) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    mirror = tmp_path / "mirror.git"
    _git(tmp_path, "clone", "--bare", str(origin), str(mirror))
    _git(repo, "remote", "add", "mirror", str(mirror))
    rec, tip = _make_dispatch(repo, tmp_path, "d-20261220-1116-a666", "prior", "prior")
    _git(repo, "merge", "--ff-only", tip)
    _git(repo, "push", "origin", "master")
    _git(repo, "commit", "--allow-empty", "-m", "unpublished")
    opts = pipeline_git.LandOptions(
        tip, "master", push=True, remote="mirror", state_dir=tmp_path
    )
    result = pipeline_git.fast_forward_land(rec, opts)
    assert not result.ok
    assert Path(rec.worktree).exists()
    assert _git(mirror, "rev-parse", "master") != tip
    _git(repo, "push", "mirror", f"{tip}:refs/heads/master")
    assert pipeline_git.fast_forward_land(rec, opts).ok
    assert not Path(rec.worktree).exists()
    assert _git(mirror, "rev-parse", "master") == tip


def test_restricted_fetch_cannot_confirm_stale_tracking_ref(tmp_path: Path) -> None:
    repo, origin = _init_repo_with_origin(tmp_path)
    published = _git(origin, "rev-parse", "master")
    _git(repo, "commit", "--allow-empty", "-m", "unpublished")
    local = _git(repo, "rev-parse", "master")
    _git(repo, "update-ref", "refs/remotes/origin/master", local)
    _git(repo, "config", "remote.origin.fetch", "+refs/heads/x:refs/remotes/origin/x")
    result = verification_push.verify_on_origin(repo, "master", local)
    assert not result.on_origin
    assert result.origin_sha == published
    assert _git(repo, "rev-parse", "origin/master") == published


def test_active_push_hold_clears_orphaned_and_published_holds(tmp_path: Path) -> None:
    repo, _origin = _init_repo_with_origin(tmp_path)
    state = tmp_path / "state"
    base = _git(repo, "rev-parse", "master")
    _git(repo, "commit", "--allow-empty", "-m", "orphaned")
    orphaned = _git(repo, "rev-parse", "master")
    _git(repo, "reset", "--hard", base)
    _ = verification_push.record_push_hold(
        verification_push.PushHold(str(repo), "master", orphaned, "stale hold"),
        state_dir=state,
    )

    assert verification_push.active_push_hold(repo, "master", state_dir=state) is None
    assert verification_push.push_hold(repo, "master", state_dir=state) is None

    _git(repo, "commit", "--allow-empty", "-m", "published")
    pushed = _git(repo, "rev-parse", "master")
    _git(repo, "push", "origin", "master")
    _git(repo, "commit", "--allow-empty", "-m", "local ahead")
    _ = verification_push.record_push_hold(
        verification_push.PushHold(str(repo), "master", pushed, "already pushed"),
        state_dir=state,
    )

    assert verification_push.active_push_hold(repo, "master", state_dir=state) is None
    assert verification_push.push_hold(repo, "master", state_dir=state) is None
