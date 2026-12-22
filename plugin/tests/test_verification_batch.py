"""Verification at the completed integration tip."""

from __future__ import annotations

import socket
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _unit_integration_helpers import NOW, entries, finish, git, make_run, work
from _unit_integration_helpers import state as state
from _worktree_merge_helpers import (
    _commit_file,
    _feature_worktree,
    _file_result,
    _init_repo,
    _integrate,
    _setup_env,
)
from agent_ops import (
    briefs,
    cli_parallel,
    dispatch_merge_candidate,
    dispatch_queue_store,
    dispatch_worktree,
    dispatch_worktree_batch_finish,
    merge_holds,
    run_completion,
    units,
    verification_batch,
    verification_batch_checks,
    verification_merge_checks,
)
from agent_ops import integrate as integrate_module
from agent_ops.commands import make_runner
from agent_ops.integration import merged_units
from agent_ops.runs import load_run
from agent_ops.verification_scratch import Scratch
from agent_ops.verification_scratch import command as real_command

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import RecoveryRequest


def test_run_integration_sprawl_failure_holds_landing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(key, f"@{int(NOW)} +0000")
    setup = make_run(tmp_path, monkeypatch)
    for ident, paths in (
        ("a", {"src/core/a.py": "core v2\n"}),
        ("b", {"src/proofs/p.py": "proofs v2\n"}),
        ("c", {"src/reports/r.py": "reports v2\n"}),
        ("d", {"src/reports/d.py": "new report\n"}),
    ):
        _ = work(setup, ident, paths)
        finish(setup, ident)

    checked: list[str] = []
    failing = True

    def check(command: Sequence[str], cwd: Path, _repo: Path) -> tuple[int, str]:
        if tuple(command[1:]) == ("check", "--strict", "--no-update"):
            checked.append(git(cwd, "rev-parse", "HEAD"))
            assert (cwd / "src/reports/d.py").is_file()
            if failing:
                return 1, "combined budget exceeded"
        return 0, ""

    monkeypatch.setattr(integrate_module.modules, "sprawl_command", lambda: "sprawl")
    monkeypatch.setattr(integrate_module, "_run_check", check)

    results = integrate_module.integrate(setup.repo, setup.run, [], now=NOW)

    assert [(row.unit, row.outcome) for row in results] == [
        ("a", "merged"),
        ("b", "merged"),
        ("d", "merged"),
        ("c", "waiting"),
    ]
    assert len(checked) == 1
    assert git(setup.repo, "rev-parse", setup.integration) == git(
        setup.repo, "rev-parse", f"{checked[0]}^1"
    )
    assert [row.fields["unit"] for row in entries(setup, "merged")] == ["a", "b", "d"]
    (hold,) = merge_holds.load_holds()
    assert (hold.key, hold.reason, hold.authority, hold.released) == (
        setup.run,
        "sprawl",
        "lead",
        None,
    )
    assert "combined budget exceeded" in hold.detail
    assert (
        integrate_module.integrate(setup.repo, setup.run, [], now=NOW)[0].outcome
        == "waiting"
    )
    assert len(checked) == 1

    assert isinstance(merge_holds.release_hold(hold.id, {}), merge_holds.Hold)
    (again,) = integrate_module.integrate(setup.repo, setup.run, [], now=NOW)
    assert again.outcome == "waiting"
    assert checked == [checked[0], checked[0]]
    (second,) = (row for row in merge_holds.load_holds() if row.released is None)
    assert second.id != hold.id
    assert isinstance(merge_holds.release_hold(second.id, {}), merge_holds.Hold)

    failing = False
    (retried,) = integrate_module.integrate(setup.repo, setup.run, [], now=NOW)
    assert retried.outcome == "merged"
    assert retried.commit == checked[-1]
    assert len(checked) == 3


def _interrupt_publication(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    finalized: list[str] = []
    finalize = dispatch_worktree_batch_finish.finalize_clean_merge

    def publish(
        record: dispatch_worktree.DispatchWorktree,
        oid: str,
        git_run: Runner,
        state_dir: Path | None,
        *,
        landed: str,
    ) -> dispatch_worktree.IntegrateResult:
        if len(finalized) == 1:
            finalized.append("interrupted")
            raise RuntimeError("interrupted publication")
        finalized.append(record.dispatch_id)
        return finalize(record, oid, git_run, state_dir, landed=landed)

    monkeypatch.setattr(dispatch_worktree_batch_finish, "finalize_clean_merge", publish)
    return finalized


@pytest.mark.parametrize(
    ("failure", "interrupt"), [(False, False), (True, False), (False, True)]
)
def test_dispatch_batch_checks_only_final_tip_and_preserves_worker_refs_until_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: bool, interrupt: bool
) -> None:
    repo = tmp_path / "agent-practice-ops"
    dispatch_state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    base = git(repo, "rev-parse", "HEAD")
    records = [
        _feature_worktree(
            repo, dispatch_state, f"d-{i}", f"agent-{i}", f"feature-{i}.txt"
        )
        for i in range(2)
    ]
    for rec in records:
        _ = _file_result(repo, rec.dispatch_id)
    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )
    checked: list[str] = []

    def full(
        argv: list[str], scratch: Scratch, _timeout: float
    ) -> tuple[int, str, float]:
        if argv != ["just", "ci"]:
            return (
                real_command(argv, scratch, _timeout)
                if argv[0] == "git"
                else (0, "", 0.0)
            )
        sha = git(scratch.checkout, "rev-parse", "HEAD")
        checked.append(sha)
        with dispatch_worktree.dispatch_lock(repo, dispatch_state, fail_fast=True):
            pass
        competing = _integrate(dispatch_state)
        assert competing[0].detail == "full verification already in progress"
        assert all(Path(rec.worktree).is_dir() for rec in records)
        if len(checked) == 1:
            assert all(
                (scratch.checkout / f"feature-{i}.txt").is_file() for i in range(2)
            )
            assert all(
                row.status == "active"
                for row in dispatch_worktree.load_worktrees(dispatch_state)
            )
        return int(failure and len(checked) == 1), "check output", 0.0

    monkeypatch.setattr(verification_batch_checks, "command", full)
    monkeypatch.setattr(verification_merge_checks, "command", full)
    finalized = _interrupt_publication(monkeypatch) if interrupt else []
    if interrupt:
        with pytest.raises(RuntimeError, match="interrupted publication"):
            _integrate(dispatch_state)
    outcomes = _integrate(dispatch_state)
    if interrupt:
        assert finalized == ["d-0", "interrupted", "d-1"]
    assert [row.outcome for row in outcomes] == (
        ["reverted"] * 2 if failure else ["merged"] * 2
    )
    assert len(checked) == (2 if failure else 1)
    assert git(repo, "rev-parse", "HEAD") == checked[-1]
    assert all(Path(rec.worktree).is_dir() == failure for rec in records)
    if failure:
        assert git(repo, "rev-parse", "HEAD^{tree}") == git(
            repo, "rev-parse", f"{base}^{{tree}}"
        )
        result = dispatch_worktree.integrate_dispatch(
            records[0], agent_statuses={}, state_dir=dispatch_state
        )
        assert "reverted candidate" in result.detail


def test_batch_recovers_unrecorded_merge_from_exact_parents(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, branch="master")
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    base = batch.tip()
    _ = git(repo, "switch", "-c", "candidate")
    _commit_file(repo, "file", "new", "candidate")
    candidate = git(repo, "rev-parse", "HEAD")
    _ = git(repo, "switch", "master")
    batch.record_member(
        "planned", verification_batch.Member("d-recover", base, candidate)
    )
    _ = git(repo, "merge", "--no-ff", "--no-edit", candidate)
    merged = batch.tip()
    assert batch.recover() == [
        verification_batch.Member("d-recover", base, candidate, merged)
    ]
    assert batch.recover() == batch.pending()


def _lose_recovery_queue_receipt(
    request: RecoveryRequest, monkeypatch: pytest.MonkeyPatch
) -> dispatch_queue_store.QueuedDispatch:
    record = verification_batch.Batch.record

    def interrupt(batch: verification_batch.Batch, kind: str, **fields: object) -> None:
        if kind == "recovery-queued":
            raise SystemExit(1)
        record(batch, kind, **fields)

    with monkeypatch.context() as patches:
        patches.setattr(verification_batch.Batch, "record", interrupt)
        with pytest.raises(SystemExit):
            dispatch_worktree.deliver_recovery(
                request, cli_parallel._submit_batch_recovery
            )
    (queued,) = dispatch_queue_store.entries()
    assert queued.reserved_dispatch == request.dispatch_id
    assert dispatch_queue_store.remove(queued.id) == queued
    dispatch_worktree.deliver_recovery(request, cli_parallel._submit_batch_recovery)
    assert not dispatch_queue_store.entries()
    return queued


@pytest.mark.parametrize("external_advance", [False, True])
def test_batch_unsafe_revert_queues_one_fixup_and_holds_new_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, external_advance: bool
) -> None:
    repo = tmp_path / "agent-practice-ops"
    dispatch_state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    rec = _feature_worktree(repo, dispatch_state, "d-red", "red")
    _ = _file_result(repo, rec.dispatch_id)
    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )

    recovering = False

    def full(
        argv: list[str], _scratch: Scratch, _timeout: float
    ) -> tuple[int, str, float]:
        if argv == ["just", "ci"] and not recovering:
            if external_advance:
                _commit_file(repo, "outside.txt", "keep this", "external advancement")
            return 1, "full check failed", 0.0
        if argv[:2] == ["git", "revert"]:
            return 1, "revert conflict", 0.0
        return 0, "", 0.0

    monkeypatch.setattr(verification_batch_checks, "command", full)
    monkeypatch.setattr(verification_merge_checks, "command", full)
    (first,) = _integrate(dispatch_state)
    assert first.outcome == "pending"
    assert first.recovery is not None
    hold = _lose_recovery_queue_receipt(first.recovery, monkeypatch)
    external = git(repo, "rev-parse", "HEAD")
    assert "full check failed" in Path(first.recovery.log).read_text()
    queued = _feature_worktree(
        repo, dispatch_state, "d-waiting", "waiting", "waiting.txt"
    )
    _ = _file_result(repo, queued.dispatch_id)
    assert _integrate(dispatch_state)[0].outcome == "pending"
    assert not dispatch_queue_store.entries()
    assert git(repo, "rev-parse", "HEAD") == external
    assert Path(rec.worktree).is_dir()
    assert Path(queued.worktree).is_dir()
    recovery = _feature_worktree(
        repo, dispatch_state, first.recovery.dispatch_id, "recovery", "fix.txt"
    )
    dispatch_worktree.upsert_record(
        replace(
            recovery,
            goal=hold.task.split(". ", 1)[0] + ".",
            design=hold.design,
            scope=hold.scope,
        ),
        dispatch_state,
    )
    assert _integrate(dispatch_state)[0].outcome == "pending"
    assert git(repo, "rev-parse", "HEAD") == external
    _ = _file_result(repo, recovery.dispatch_id)
    recovering = True
    assert _integrate(dispatch_state)[0].outcome == "merged"
    assert git(repo, "rev-parse", "HEAD^") == external
    assert (repo / "fix.txt").is_file()


def test_registered_run_completes_only_after_exact_batch_result(
    tmp_path: Path, monkeypatch: pytest.MonPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, branch="master")
    _commit_file(
        setup.repo,
        "agent-ops-verification.toml",
        "version = 1\nenabled = true\n",
        "enroll",
    )
    for ident, paths in (
        ("a", {"src/core/a.py": "core v2\n"}),
        ("b", {"src/proofs/p.py": "proofs v2\n"}),
        ("c", {"src/reports/r.py": "reports v2\n"}),
        ("d", {"src/reports/d.py": "new report\n"}),
    ):
        _ = work(setup, ident, paths)
        finish(setup, ident)
    monkeypatch.setattr(integrate_module, "_check_merge_evidence", lambda *args: None)
    monkeypatch.setattr(integrate_module, "_run_check", lambda *args: (0, ""))
    monkeypatch.setattr(integrate_module.modules, "sprawl_command", lambda: "sprawl")
    results = integrate_module.integrate(setup.repo, setup.run, [], now=NOW)
    assert [row.outcome for row in results] == ["merged"] * 4
    candidate = git(setup.repo, "rev-parse", setup.integration)
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "gate: pass run landing",
            f"commit: {candidate}",
            "info",
            str(setup.repo),
            setup.run,
        )
    )
    run_completion.offer_completed_run(setup.repo, setup.run, setup.folder, NOW)
    dispatch_worktree.register_completed_run(setup.repo, setup.run, NOW)
    run = load_run(setup.run)
    assert run is not None
    plan = units.plan_state(setup.repo, setup.run)
    merged = merged_units(setup.repo, setup.run)
    assert plan.finite_work_finished(merged)

    def full(
        argv: list[str], scratch: Scratch, _timeout: float
    ) -> tuple[int, str, float]:
        if argv == ["just", "ci"]:
            assert git(scratch.checkout, "rev-parse", "HEAD") == git(
                setup.repo, "rev-parse", "HEAD"
            )
            assert (
                run_completion.completion_status(run, plan, merged, NOW)[0]
                == "complete, awaiting landing"
            )
        return 0, "", 0.0

    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(verification_batch_checks, "command", full)
    monkeypatch.setattr(verification_merge_checks, "command", full)
    dispatch_state = tmp_path / "state" / "agent-ops"
    record = verification_batch.Batch.record

    def interrupt(batch: verification_batch.Batch, kind: str, **fields: object) -> None:
        if kind == "published":
            raise SystemExit(1)
        record(batch, kind, **fields)

    with monkeypatch.context() as patches:
        patches.setattr(verification_batch.Batch, "record", interrupt)
        with pytest.raises(SystemExit):
            _ = _integrate(dispatch_state)
    batch = verification_batch.tracked_batch(setup.repo, "master", make_runner("git"))
    assert batch is not None
    assert "member-published" in {row.kind for row in batch.active_events()}
    assert (
        run_completion.completion_status(run, plan, merged, NOW)[0]
        == "complete, awaiting landing"
    )

    (result,) = _integrate(dispatch_state)
    assert result.outcome == "merged"
    assert run_completion.completion_status(run, plan, merged, NOW)[0] == "complete"
    assert git(setup.repo, "rev-parse", setup.integration) == candidate
    _ = git(setup.repo, "reset", "--hard", candidate)
    assert (
        run_completion.completion_status(run, plan, merged, NOW)[0]
        == "complete, awaiting landing"
    )


def test_full_receipt_refuses_a_check_that_changes_the_tracked_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, branch="master")
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    commit = batch.tip()

    def check(
        argv: list[str], scratch: Scratch, _timeout: float
    ) -> tuple[int, str, float]:
        if argv == ["just", "ci"]:
            _ = (scratch.checkout / "app.txt").write_text("unexpected edit\n")
        return 0, "", 0.0

    monkeypatch.setattr(verification_batch_checks, "command", check)
    monkeypatch.setattr(verification_merge_checks, "command", check)
    result = verification_batch_checks.verify(batch, commit)
    assert not result.passed
    assert batch.result(commit) == result
    assert batch.tip() == commit
    assert not (repo / "app.txt").read_text().startswith("unexpected")


def test_batch_policy_limits_are_pinned_and_unsupported_profiles_fail(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, branch="master")
    policy = "agent-ops-verification.toml"
    enrollment = "version = 1\nenabled = true\n[batch]\n"
    _commit_file(
        repo, policy, enrollment + 'full_profile = "ci"\nmax_merges = 2\n', "enroll"
    )
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    base = batch.tip()
    assert verification_batch_checks.merge_limit(batch) == 2
    _commit_file(
        repo, policy, enrollment + 'full_profile = "other"\n', "change profile"
    )
    with pytest.raises(ValueError, match="unsupported batch full profile"):
        verification_batch_checks.merge_limit(batch)
    batch.record_member(
        "planned", verification_batch.Member("d-pinned", base, batch.tip())
    )
    assert verification_batch_checks.merge_limit(batch) == 2


def test_interrupted_later_check_invalidates_old_pass(tmp_path: Path) -> None:
    batch = verification_batch.Batch(
        tmp_path, tmp_path / "events", "master", make_runner("git")
    )
    fields = {"commit": "fixed", "profile": "ci", "host": socket.gethostname()}
    batch.record("full-result", passed=True, exit_code=0, log="first", **fields)
    assert batch.result("fixed") is not None
    batch.record("full-started", log="second", **fields)
    assert batch.result("fixed") is None
