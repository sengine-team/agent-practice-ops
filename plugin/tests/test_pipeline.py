"""Unit and real-Git integration tests for ``agent-ops pipeline``."""

from __future__ import annotations

import json
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    dispatch_offload,
    dispatch_worker,
    dispatch_worktree,
    dispatch_worktree_store,
    dispatch_worktree_target,
    herdr_launch,
    local_publication,
    merge_holds,
    pipeline,
    pipeline_cli,
    pipeline_git,
    verification_cli,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-c",
            "user.name=tester",
            "-c",
            "user.email=tester@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            str(cwd),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _init_repo_with_remote(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "origin.git"
    remote.mkdir(parents=True)
    _ = _git(remote, "init", "--bare", "-q")
    repo = tmp_path / "repo"
    repo.mkdir()
    _ = _git(repo, "init", "-q", "-b", "master")
    _ = (repo / "README.md").write_text("base\n", "utf-8")
    _ = _git(repo, "add", "README.md")
    _ = _git(repo, "commit", "-q", "-m", "initial")
    _ = _git(repo, "remote", "add", "origin", str(remote))
    _ = _git(repo, "push", "-q", "-u", "origin", "master")
    return repo, remote


def _make_build_worktree(
    repo: Path, state_dir: Path, dispatch_id: str, division: str = "agent-practice"
) -> dispatch_worktree.DispatchWorktree:
    base = _git(repo, "rev-parse", "HEAD")
    wt = repo / ".worktrees" / f"dispatch-{dispatch_id}"
    branch = f"dispatch/{dispatch_id}"
    _ = _git(repo, "worktree", "add", "-q", "-b", branch, str(wt), "HEAD")
    rec = dispatch_worktree.DispatchWorktree(
        dispatch_id=dispatch_id,
        division=division,
        repo=str(repo),
        worktree=str(wt),
        branch=branch,
        base_commit=base,
        agent=f"ao-{dispatch_id}",
        created_at=1000.0,
    )
    dispatch_worktree_store.upsert_record(rec, state_dir)
    return rec


def _brief(
    state_dir: Path,
    run_id: str,
    title: str,
    summary: str,
    sev: briefs.Severity = "info",
) -> briefs.Brief:
    return briefs.add_brief(
        briefs.BriefInput("agent-practice", title, summary, sev, run_id=run_id),
        state_dir=state_dir,
    )


def _rev_result(
    repo: Path,
    opts: dispatch_worker.DispatchOptions,
    review_id: str,
    agent: str = "ao-rev",
) -> dispatch_worker.DispatchResult:
    return dispatch_worker.DispatchResult(
        agent,
        repo,
        "agent-practice",
        "wAO",
        "wAO:p2",
        opts.mode,
        opts.kind or "codex",
        model=opts.model,
        dispatch_id=review_id,
    )


@dataclass
class _FakeClock:
    now: float = 0.0
    slept: list[float] = field(default_factory=list)

    def clock(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.slept.append(secs)
        self.now += secs


def test_pipeline_end_to_end_build_review_fast_forward_without_push(
    tmp_path: Path,
) -> None:
    repo, remote = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    base_sha = _git(repo, "rev-parse", "HEAD")
    dispatched: list[dispatch_worker.DispatchOptions] = []
    build_id = "d-20261211-2100-aaaa"
    review_id = "d-20261211-2101-bbbb"
    build_wt: list[dispatch_worktree.DispatchWorktree] = []

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        dispatched.append(opts)
        if opts.mode == "build":
            rec = _make_build_worktree(repo, state_dir, build_id)
            build_wt.append(rec)
            return dispatch_worker.DispatchResult(
                agent=rec.agent,
                repo=repo,
                division="agent-practice",
                workspace="wAO",
                pane="wAO:p1",
                mode="build",
                kind=opts.kind or "agy",
                dispatch_id=build_id,
            )
        return _rev_result(repo, opts, review_id, "ao-review-1")

    clock = _FakeClock()

    def on_sleep(secs: float) -> None:
        clock.sleep(secs)
        step = len(clock.slept)
        if step == 1:
            wt = build_wt[0].worktree
            _ = (
                repo / ".worktrees" / f"dispatch-{build_id}" / "feature.txt"
            ).write_text("implemented\n", "utf-8")
            _ = _git(repo / ".worktrees" / f"dispatch-{build_id}", "add", "feature.txt")
            _ = _git(
                repo / ".worktrees" / f"dispatch-{build_id}",
                "commit",
                "-q",
                "-m",
                "Add feature",
            )
            assert wt
            _ = _brief(state_dir, build_id, "Charter note", "Decision", "decision")
        elif step == 2:
            tip = _git(
                repo / ".worktrees" / f"dispatch-{build_id}", "rev-parse", "HEAD"
            )
            _ = _brief(state_dir, build_id, "gate: pass", f"CI exit 0\ncommit: {tip}")
            for b in briefs.list_briefs("agent-practice", state_dir=state_dir):
                if b.severity == "decision":
                    _ = briefs.resolve_brief(b.id, state_dir=state_dir)
            race = dispatch_worktree.integrate_dispatch(
                build_wt[0],
                agent_statuses={build_wt[0].agent: "done"},
                state_dir=state_dir,
            )
            assert (race.outcome, _git(repo, "rev-parse", "refs/heads/master")) == (
                "pending",
                base_sha,
            )
            assert "pipeline:repo:review" in race.detail
        elif step == 3:
            _ = _brief(state_dir, review_id, "Review clean", "PASS: looks good")

    res = pipeline.run_pipeline(
        pipeline.PipelineOptions(
            repo=str(repo),
            task="Add feature.txt",
            design="README.md",
            poll_interval=1.0,
            timeout_seconds=30.0,
            push=False,
        ),
        pipeline.PipelineDeps(
            dispatch_fn=fake_dispatch,
            state_dir=state_dir,
            sleep=on_sleep,
            clock=clock.clock,
        ),
    )

    assert res.stage == "landed"
    assert res.pushed is True
    assert res.build_dispatch_id == build_id
    assert res.review_dispatch_id == review_id
    assert len(dispatched) == 2
    assert dispatched[0].design == "README.md"
    assert not dispatched[1].design
    assert (dispatched[0].mode, dispatched[0].kind, dispatched[0].model) == (
        "build",
        "",
        None,
    )
    assert dispatched[0].hold_reason == "pipeline:repo:review"
    [pipe_hold] = merge_holds.load_holds(state_dir)
    assert (pipe_hold.reason, pipe_hold.released is not None) == (
        "pipeline:repo:review",
        True,
    )
    assert (dispatched[1].mode, dispatched[1].kind, dispatched[1].model) == (
        "review",
        "claude",
        None,
    )
    prompt = dispatched[1].task
    assert prompt.index("Original task:") < prompt.index("Derive the behavior")
    assert prompt.index("Derive the behavior") < prompt.index("Only after that")
    assert "The diff must implement the original task." in prompt
    assert "gate: pass" not in prompt
    assert f"{base_sha}..{res.commit}" in prompt
    assert _git(repo, "rev-parse", "refs/heads/master") == res.commit
    assert _git(remote, "rev-parse", "refs/heads/master") == res.commit
    assert not (repo / ".worktrees" / f"dispatch-{build_id}").exists()


def test_review_family_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    got = [pipeline.default_review_kind(k) for k in ("grok", "claude", "codex")]
    assert got == ["claude", "codex", "grok"]
    _ = (tmp_path / "dispatches").mkdir()
    row = '{"task":"Ship retry","agent_kind":"grok"}'
    _ = (tmp_path / "dispatches" / "d1.json").write_text(row, encoding="utf-8")
    monkeypatch.setattr("agent_ops.divisions.state_path", lambda: tmp_path)
    assert pipeline.recorded_build("d1", tmp_path / "absent") == ("Ship retry", "grok")


def test_pipeline_attach_dispatch_and_explicit_push(tmp_path: Path) -> None:
    repo, remote = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    build_id = "d-20261211-2105-cccc"
    review_id = "d-20261211-2106-dddd"
    _ = _make_build_worktree(repo, state_dir, build_id)
    wt = repo / ".worktrees" / f"dispatch-{build_id}"
    _ = (wt / "README.md").write_text("updated\n", "utf-8")
    _ = _git(wt, "commit", "-q", "-am", "Update README")
    commit_sha = _git(wt, "rev-parse", "HEAD")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Build done", "CI ok", "info", run_id=build_id
        ),
        state_dir=state_dir,
    )

    review_opts: list[dispatch_worker.DispatchOptions] = []

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        review_opts.append(opts)
        _ = _brief(state_dir, review_id, "Clean", "PASS: ready")
        return _rev_result(repo, opts, review_id, "ao-review-2")

    clock = _FakeClock()
    res = pipeline.run_pipeline(
        pipeline.PipelineOptions(
            dispatch_id=build_id,
            review_kind="codex",
            review_model="custom-review-model",
            push=True,
        ),
        pipeline.PipelineDeps(
            dispatch_fn=fake_dispatch,
            state_dir=state_dir,
            sleep=clock.sleep,
            clock=clock.clock,
        ),
    )

    assert res.pushed is True
    assert (review_opts[0].mode, review_opts[0].kind, review_opts[0].model) == (
        "review",
        "codex",
        "custom-review-model",
    )
    assert _git(repo, "rev-parse", "refs/heads/master") == commit_sha
    assert _git(remote, "rev-parse", "refs/heads/master") == commit_sha


def test_pipeline_stops_on_build_blocker_or_dirty_worktree(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    called: list[str] = []

    def never_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        called.append(opts.mode)
        raise AssertionError("reviewer must not be dispatched")

    clock = _FakeClock()
    deps = pipeline.PipelineDeps(
        dispatch_fn=never_dispatch,
        state_dir=state_dir,
        sleep=clock.sleep,
        clock=clock.clock,
    )

    _ = _make_build_worktree(repo, state_dir, "d-blocked")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "CI failed", "Lint error", "blocker", run_id="d-blocked"
        ),
        state_dir=state_dir,
    )
    blocked = pipeline.run_pipeline(
        pipeline.PipelineOptions(dispatch_id="d-blocked"), deps
    )
    assert (blocked.ok, blocked.stage) == (False, "build")

    _ = _make_build_worktree(repo, state_dir, "d-dirty")
    _ = (repo / ".worktrees/dispatch-d-dirty/README.md").write_text(
        "uncommitted\n", "utf-8"
    )
    _ = briefs.add_brief(
        briefs.BriefInput("agent-practice", "Done", "Ready", "info", run_id="d-dirty"),
        state_dir=state_dir,
    )
    dirty = pipeline.run_pipeline(pipeline.PipelineOptions(dispatch_id="d-dirty"), deps)
    assert (dirty.ok, dirty.stage) == (False, "verify")
    assert "uncommitted" in dirty.detail

    _ = _make_build_worktree(repo, state_dir, "d-empty")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Done", "No changes", "info", run_id="d-empty"
        ),
        state_dir=state_dir,
    )
    empty = pipeline.run_pipeline(pipeline.PipelineOptions(dispatch_id="d-empty"), deps)
    assert (empty.ok, empty.stage) == (False, "verify")
    assert "no commits ahead" in empty.detail


@pytest.mark.parametrize(
    ("sev", "title", "summary"),
    [
        ("blocker", "Bug found", "Fix race condition before landing"),
        ("info", "Changes requested", "Missing regression test"),
        ("info", "Review complete", "Verdict: FAIL - unsafe merge"),
    ],
)
def test_pipeline_stops_on_unclean_review_brief(
    tmp_path: Path, sev: briefs.Severity, title: str, summary: str
) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    base_sha = _git(repo, "rev-parse", "HEAD")
    build_id, review_id = "d-build-rev", "d-rev-fail"
    _ = _make_build_worktree(repo, state_dir, build_id)
    wt = repo / ".worktrees" / f"dispatch-{build_id}"
    _ = (wt / "README.md").write_text("candidate\n", "utf-8")
    _ = _git(wt, "commit", "-q", "-am", "Candidate commit")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Gate passed", "CI ok", "info", run_id=build_id
        ),
        state_dir=state_dir,
    )

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        _ = _brief(state_dir, review_id, title, summary, sev)
        return _rev_result(repo, opts, review_id)

    clock = _FakeClock()
    res = pipeline.run_pipeline(
        pipeline.PipelineOptions(dispatch_id=build_id),
        pipeline.PipelineDeps(
            dispatch_fn=fake_dispatch,
            state_dir=state_dir,
            sleep=clock.sleep,
            clock=clock.clock,
        ),
    )

    assert (res.ok, res.stage, res.review_dispatch_id) == (False, "review", review_id)
    assert _git(repo, "rev-parse", "refs/heads/master") == base_sha
    assert wt.is_dir()
    [held] = merge_holds.load_holds(state_dir)
    assert (held.reason, held.released) == ("pipeline:repo:review", None)


def test_pipeline_refuses_non_fast_forward_and_unreviewed_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    build_id, review_id = "d-diverge", "d-rev-div"
    _ = _make_build_worktree(repo, state_dir, build_id)
    wt = repo / ".worktrees" / f"dispatch-{build_id}"
    _ = (wt / "a.txt").write_text("from worker\n", "utf-8")
    _ = _git(wt, "add", "a.txt")
    _ = _git(wt, "commit", "-q", "-m", "Worker change")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Build done", "CI ok", "info", run_id=build_id
        ),
        state_dir=state_dir,
    )

    _ = (repo / "b.txt").write_text("from master\n", "utf-8")
    _ = _git(repo, "add", "b.txt")
    _ = _git(repo, "commit", "-q", "-m", "Master diverged")

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        _ = briefs.add_brief(
            briefs.BriefInput(
                "agent-practice", "Clean", "PASS: ok", "info", run_id=review_id
            ),
            state_dir=state_dir,
        )
        return dispatch_worker.DispatchResult(
            agent="ao-rev",
            repo=repo,
            division="agent-practice",
            workspace="wAO",
            pane="wAO:p4",
            mode=opts.mode,
            kind="codex",
            dispatch_id=review_id,
        )

    clock = _FakeClock()
    deps = pipeline.PipelineDeps(
        dispatch_fn=fake_dispatch,
        state_dir=state_dir,
        sleep=clock.sleep,
        clock=clock.clock,
    )
    opts = pipeline.PipelineOptions(dispatch_id=build_id, push=True)
    res = pipeline.run_pipeline(opts, deps)

    assert (res.ok, res.stage, res.pushed) == (False, "land", False)
    assert "fast-forward" in res.detail
    assert wt.is_dir()
    original_lock = dispatch_worktree.dispatch_lock

    @contextmanager
    def hold_on_entry(
        repo_path: Path, local_state: Path | None = None
    ) -> Iterator[None]:
        _ = merge_holds.add_hold(
            merge_holds.new_hold(build_id, "superseded", "lead"), state_dir=state_dir
        )
        with original_lock(repo_path, local_state):
            yield

    monkeypatch.setattr(dispatch_worktree, "dispatch_lock", hold_on_entry)
    held = pipeline.run_pipeline(opts, deps)
    assert (held.ok, held.stage) == (False, "land")
    assert "merge hold" in held.detail

    repo2, _ = _init_repo_with_remote(tmp_path / "unreviewed")
    build2, rev2 = "d-moved", "d-rev-moved"
    _ = _make_build_worktree(repo2, state_dir, build2)
    wt2 = repo2 / ".worktrees" / f"dispatch-{build2}"
    _ = (wt2 / "a.txt").write_text("reviewed\n", "utf-8")
    _ = _git(wt2, "add", "a.txt")
    _ = _git(wt2, "commit", "-q", "-m", "Reviewed commit")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Build done", "CI ok", "info", run_id=build2
        ),
        state_dir=state_dir,
    )

    def moving_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        _ = (wt2 / "sneaky.txt").write_text("unreviewed\n", "utf-8")
        _ = _git(wt2, "add", "sneaky.txt")
        _ = _git(wt2, "commit", "-q", "-m", "Sneaky unreviewed commit")
        _ = briefs.add_brief(
            briefs.BriefInput(
                "agent-practice", "Clean", "PASS: ok", "info", run_id=rev2
            ),
            state_dir=state_dir,
        )
        return dispatch_worker.DispatchResult(
            agent="ao-rev-2",
            repo=repo2,
            division="agent-practice",
            workspace="wAO",
            pane="wAO:p5",
            mode=opts.mode,
            kind="codex",
            dispatch_id=rev2,
        )

    moved = pipeline.run_pipeline(
        pipeline.PipelineOptions(dispatch_id=build2),
        pipeline.PipelineDeps(
            dispatch_fn=moving_dispatch,
            state_dir=state_dir,
            sleep=clock.sleep,
            clock=clock.clock,
        ),
    )
    assert (moved.ok, moved.stage) == (False, "land")
    assert "moved from reviewed commit" in moved.detail


def test_pipeline_timeout_and_cli_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    _ = _make_build_worktree(repo, state_dir, "d-timeout")
    clock = _FakeClock()
    timed = pipeline.run_pipeline(
        pipeline.PipelineOptions(
            dispatch_id="d-timeout", poll_interval=2.0, timeout_seconds=5.0
        ),
        pipeline.PipelineDeps(
            state_dir=state_dir, sleep=clock.sleep, clock=clock.clock
        ),
    )
    assert timed.stage == "build"
    assert "Timed out" in timed.detail
    assert sum(clock.slept) == pytest.approx(5.0)

    for var in (
        "AGENT_RUNS_UNIT",
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_OPS_MODE",
        "AGENT_RUNS_MODE",
    ):
        monkeypatch.delenv(var, raising=False)
    assert cli.main(["pipeline"]) == 2
    assert cli.main(["pipeline", "repo", "task", "--dispatch", "d-1"]) == 2
    assert cli.main(["pipeline", "--dispatch", "d-1", "--timeout", "bogus"]) == 2
    assert cli.main(["pipeline", "--dispatch", "d-1", "--scope", "docs-only"]) == 2
    _ = capsys.readouterr()

    def unexpected_placement(*_a: object, **_kw: object) -> None:
        pytest.fail("metadata must be checked before selecting a launch machine")

    monkeypatch.setattr(dispatch_offload, "launch_machine", unexpected_placement)
    assert cli.main(["pipeline", str(repo), "Fix parser", "--json"]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["stage"] == "dispatch"
    assert "--design" in refused["detail"]
    assert "--scope" in refused["detail"]

    monkeypatch.setattr(
        pipeline,
        "run_pipeline",
        lambda _opts, _deps: pipeline.PipelineResult(
            True,
            "landed",
            build_dispatch_id="d-b",
            review_dispatch_id="d-r",
            repo=str(repo),
            target_branch="master",
            commit="abcdef1234567890",
            pushed=False,
        ),
    )
    assert cli.main(["pipeline", "--dispatch", "d-b", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["ok"], payload["stage"], payload["pushed"]) == (
        True,
        "landed",
        False,
    )

    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-worker")
    assert cli.main(["pipeline", "--dispatch", "d-b"]) == 1


def test_pipeline_forwards_strength_and_keeps_kind_and_model_pins(
    tmp_path: Path,
) -> None:
    argv = ["pipeline", "repo", "Ship", "--strength", "fast", "--effort", "low"]
    argv += ["--kind", "grok", "--model", "grok-4.7", "--review-kind", "claude"]
    argv += ["--review-model", "opus", "--review-strength", "frontier"]
    argv += ["--review-effort", "xhigh", "--scope", "existing-module-fix"]
    args = cli._parser().parse_args(argv)
    opts = pipeline_cli.options_from_args(args, lambda *_a: herdr_launch.PermSpec())
    assert (opts.strength, opts.effort, opts.review_strength) == (
        "fast",
        "low",
        "frontier",
    )
    assert (opts.kind, opts.model, opts.review_kind, opts.review_model) == (
        "grok",
        "grok-4.7",
        "claude",
        "opus",
    )
    seen: list[dispatch_worker.DispatchOptions] = []

    def fake(req: dispatch_worker.DispatchOptions) -> dispatch_worker.DispatchResult:
        seen.append(req)
        return dispatch_worker.DispatchResult(
            "a",
            tmp_path,
            "agent-practice",
            "w",
            "w:p",
            req.mode,
            req.kind or "agy",
            error="stop",
        )

    stopped = pipeline.run_pipeline(opts, pipeline.PipelineDeps(dispatch_fn=fake))
    assert stopped.stage == "dispatch"
    assert seen[0].scope == "existing-module-fix"
    assert (seen[0].strength, seen[0].effort, seen[0].kind, seen[0].model) == (
        "fast",
        "low",
        "grok",
        "grok-4.7",
    )
    rec = dispatch_worktree_store.DispatchWorktree(
        "d1", "agent-practice", "repo", "wt", "dispatch/d1", "abc", "ao", 1.0
    )
    _review_id, _brief, review_stop = pipeline._run_review_stage(
        rec,
        pipeline_git.CommitCheck(True, "abc123", "master"),
        briefs.Brief("b1", "agent-practice", "done", "ok", "info", 1.0),
        opts,
        pipeline.PipelineDeps(dispatch_fn=fake),
    )
    assert review_stop is not None
    assert review_stop.stage == "review-dispatch"
    assert (seen[1].mode, seen[1].strength, seen[1].effort) == (
        "review",
        "frontier",
        "xhigh",
    )
    assert (seen[1].kind, seen[1].model) == ("claude", "opus")


def test_pipeline_stops_at_a_review_hold_the_owner_now_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "xdg" / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_dir.parent))
    build_id, review_id = "d-20261222-0005-aaaa", "d-20261222-0006-bbbb"
    base_sha = _git(repo, "rev-parse", "HEAD")
    _ = _make_build_worktree(repo, state_dir, build_id)
    wt = repo / ".worktrees" / f"dispatch-{build_id}"
    _ = (wt / "README.md").write_text("updated\n", encoding="utf-8")
    _ = _git(wt, "commit", "-q", "-am", "Update README")
    _ = _brief(state_dir, build_id, "Build done", "CI ok")

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        [hold] = merge_holds.load_holds(state_dir)
        fixed = merge_holds.retier_hold(hold.id, "owner", "mistake", {"HOME": "x"})
        assert not isinstance(fixed, str)
        _ = _brief(state_dir, review_id, "Clean", "PASS: ready")
        return _rev_result(repo, opts, review_id)

    clock = _FakeClock()
    res = pipeline.run_pipeline(
        pipeline.PipelineOptions(dispatch_id=build_id),
        pipeline.PipelineDeps(
            dispatch_fn=fake_dispatch,
            state_dir=state_dir,
            sleep=clock.sleep,
            clock=clock.clock,
        ),
    )

    assert (res.ok, res.stage) == (False, "land")
    assert _git(repo, "rev-parse", "refs/heads/master") == base_sha
    held = merge_holds.load_holds(state_dir)[-1]
    assert (held.authority, held.released) == ("owner", None)


@pytest.mark.parametrize("push", [False, True])
def test_pipeline_local_only_repo_lands_without_publishing(
    tmp_path: Path, push: bool
) -> None:
    repo, remote = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    build_id, review_id = "d-20261222-0001-aaaa", "d-20261222-0002-bbbb"
    base_sha = _git(repo, "rev-parse", "HEAD")
    _ = _git(repo, "config", "agent-ops.localOnly", "true")
    _ = _make_build_worktree(repo, state_dir, build_id)
    wt = repo / ".worktrees" / f"dispatch-{build_id}"
    _ = (wt / "README.md").write_text("updated\n", encoding="utf-8")
    _ = _git(wt, "commit", "-q", "-am", "Update README")
    commit_sha = _git(wt, "rev-parse", "HEAD")
    _ = _brief(state_dir, build_id, "Build done", "CI ok")

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        _ = _brief(state_dir, review_id, "Clean", "PASS: ready")
        return _rev_result(repo, opts, review_id)

    clock = _FakeClock()
    res = pipeline.run_pipeline(
        pipeline.PipelineOptions(dispatch_id=build_id, push=push),
        pipeline.PipelineDeps(
            dispatch_fn=fake_dispatch,
            state_dir=state_dir,
            sleep=clock.sleep,
            clock=clock.clock,
        ),
    )

    landed = _git(repo, "rev-parse", "refs/heads/master")
    assert _git(remote, "rev-parse", "refs/heads/master") == base_sha
    assert res.pushed is False
    if push:
        assert (res.ok, landed) == (False, base_sha)
        assert "agent-ops.localOnly" in res.detail
    else:
        assert (res.ok, landed) == (True, commit_sha)


def test_pipeline_land_keeps_a_worktree_holding_an_unsaved_ignored_file(
    tmp_path: Path,
) -> None:
    repo, _remote = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    build_id, review_id = "d-20261222-0005-aaaa", "d-20261222-0006-bbbb"
    _ = _git(repo, "config", "agent-ops.localOnly", "true")
    with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as handle:
        _ = handle.write("secret.env\n")
    _ = _make_build_worktree(repo, state_dir, build_id)
    wt = repo / ".worktrees" / f"dispatch-{build_id}"
    _ = (wt / "README.md").write_text("updated\n", encoding="utf-8")
    _ = _git(wt, "commit", "-q", "-am", "Update README")
    _ = (wt / "secret.env").write_text("value", encoding="utf-8")
    _ = _brief(state_dir, build_id, "Build done", "CI ok")

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        _ = _brief(state_dir, review_id, "Clean", "PASS: ready")
        return _rev_result(repo, opts, review_id)

    clock = _FakeClock()
    res = pipeline.run_pipeline(
        pipeline.PipelineOptions(dispatch_id=build_id),
        pipeline.PipelineDeps(
            dispatch_fn=fake_dispatch,
            state_dir=state_dir,
            sleep=clock.sleep,
            clock=clock.clock,
        ),
    )

    assert res.ok, res.detail
    assert (wt / "secret.env").read_text(encoding="utf-8") == "value"
    assert _git(repo, "branch", "--list", f"*{build_id}*")
    filed = briefs.list_briefs(state_dir=state_dir)
    (kept,) = [b for b in filed if b.title.startswith("Worktree kept after merge")]
    assert "secret.env" in kept.summary


@pytest.mark.parametrize("push_hold", [False, True])
def test_pipeline_local_only_option_lands_and_never_pushes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], push_hold: bool
) -> None:
    repo, remote = _init_repo_with_remote(tmp_path)
    state_dir = tmp_path / "state"
    build_id, review_id = "d-20261222-0003-aaaa", "d-20261222-0004-bbbb"
    base_sha = _git(repo, "rev-parse", "HEAD")
    if push_hold:
        _ = _git(repo, "commit", "-q", "--allow-empty", "-m", "unpublished")
        tip = _git(repo, "rev-parse", "HEAD")
        push = verification_cli.verification_push
        hold = push.PushHold(str(repo), "master", tip, "x", "b-1")
        _ = push.record_push_hold(hold, state_dir=state_dir)
    _ = _make_build_worktree(repo, state_dir, build_id)
    wt = repo / ".worktrees" / f"dispatch-{build_id}"
    _ = (wt / "README.md").write_text("updated\n", encoding="utf-8")
    _ = _git(wt, "commit", "-q", "-am", "Update README")
    commit_sha = _git(wt, "rev-parse", "HEAD")
    _ = _brief(state_dir, build_id, "Build done", "CI ok")

    def fake_dispatch(
        opts: dispatch_worker.DispatchOptions,
    ) -> dispatch_worker.DispatchResult:
        _ = _brief(state_dir, review_id, "Clean", "PASS: ready")
        return _rev_result(repo, opts, review_id)

    clock = _FakeClock()
    res = pipeline.run_pipeline(
        pipeline.PipelineOptions(dispatch_id=build_id, local_only=True),
        pipeline.PipelineDeps(
            dispatch_fn=fake_dispatch,
            state_dir=state_dir,
            sleep=clock.sleep,
            clock=clock.clock,
        ),
    )

    assert (res.ok, res.pushed, res.local_only) == (True, False, True)
    assert res.to_dict()["local_only"] is True
    assert _git(repo, "rev-parse", "refs/heads/master") == commit_sha
    assert _git(remote, "rev-parse", "refs/heads/master") == base_sha
    assert pipeline_cli.report(res, json_out=False) == 0
    assert "(not pushed: local-only)" in capsys.readouterr().out


def test_pipeline_refuses_local_only_with_push(
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = ["pipeline", "--dispatch", "d-1", "--local-only", "--push"]
    with pytest.raises(SystemExit):
        _ = cli.main(argv)
    assert "not allowed with" in capsys.readouterr().err


def test_local_only_repo_is_never_an_automatic_push_target(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    git = make_runner("git")
    assert dispatch_worktree_target.should_push_target(str(repo), "master", git)
    for value, expected in (("false", True), ("true", False), ("maybe", False)):
        _ = _git(repo, "config", "agent-ops.localOnly", value)
        got = dispatch_worktree_target.should_push_target(str(repo), "master", git)
        assert got is expected, value


def test_local_only_survives_a_translated_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")
    _ = _git(repo, "config", "agent-ops.localOnly", "maybe")
    git = make_runner("git")
    assert not dispatch_worktree_target.should_push_target(str(repo), "master", git)


@pytest.mark.parametrize(("value", "pushes"), [("true", False), ("false", True)])
def test_local_only_is_read_through_include_path(
    tmp_path: Path, value: str, pushes: bool
) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    included = tmp_path / "included.gitconfig"
    _ = included.write_text(f"[agent-ops]\n\tlocalOnly = {value}\n", encoding="utf-8")
    _ = _git(repo, "config", "include.path", str(included))
    git = make_runner("git")
    got = dispatch_worktree_target.should_push_target(str(repo), "master", git)
    assert got is pushes


@pytest.mark.parametrize("code", [124, 127, 128])
def test_failed_setting_read_is_neither_allowed_nor_local_only(code: int) -> None:
    def broken(_args: Sequence[str]) -> CommandResult:
        return CommandResult(code, "", "broken")

    assert local_publication.publication_mode("/repo", broken) == "unknown"


@pytest.mark.parametrize(
    ("target", "has_remote", "pushes"),
    [
        ("master", True, True),
        ("master", False, False),
        ("run/x", True, False),
        ("dispatch/x", True, False),
    ],
)
def test_one_failed_setting_read_never_widens_the_push_policy(
    tmp_path: Path, target: str, has_remote: bool, pushes: bool
) -> None:
    repo, _ = _init_repo_with_remote(tmp_path)
    if not has_remote:
        _ = _git(repo, "remote", "remove", "origin")
    real = make_runner("git")
    failures = [CommandResult(124, "", "timed out")]

    def flaky(args: Sequence[str]) -> CommandResult:
        return failures.pop() if "config" in args and failures else real(args)

    got = dispatch_worktree_target.should_push_target(str(repo), target, flaky)
    assert got is pushes
