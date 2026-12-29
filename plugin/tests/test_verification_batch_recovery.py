"""Isolated remote publication and rollback tests for verification batches."""

from __future__ import annotations

import errno
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _unit_integration_helpers import git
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
    commands,
    dispatch_merge_candidate,
    dispatch_worktree,
    dispatch_worktree_batch_finish,
    merge_holds,
    verification_batch,
    verification_batch_checks,
    verification_merge_checks,
    verification_push,
    verification_scratch,
)
from agent_ops.commands import make_runner
from agent_ops.verification_scratch import Scratch
from agent_ops.verification_scratch import command as real_command

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import CommandResult, Runner


def _rejecting_origin(repo: Path, tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    _ = git(tmp_path, "init", "--bare", str(origin))
    _ = git(repo, "remote", "add", "origin", str(origin))
    _ = git(repo, "push", "origin", "master")
    hook = origin / "hooks" / "pre-receive"
    _ = hook.write_text(
        "#!/bin/sh\ncat >> attempts\n"
        'if test -f reject; then echo "fixture rejection" >&2; exit 1; fi\n',
        encoding="utf-8",
    )
    hook.chmod(0o700)
    (origin / "reject").touch()
    return origin


def _interrupt_after(patches: pytest.MonkeyPatch, checkpoint: str) -> None:
    record = verification_batch.Batch.record

    def interrupt(batch: verification_batch.Batch, kind: str, **fields: object) -> None:
        if kind == checkpoint == "full-result":
            _ = fields.pop("storage_exhausted", None)
        record(batch, kind, **fields)
        if kind == checkpoint:
            raise SystemExit(1)

    patches.setattr(verification_batch.Batch, "record", interrupt)


def _interrupt_worktree_cleanup(
    patches: pytest.MonkeyPatch, removals: list[CommandResult]
) -> None:
    """Interrupt after a successful removal and keep each attempt's result."""
    finalize = dispatch_worktree_batch_finish.finalize_clean_merge

    def interrupt(
        record: dispatch_worktree.DispatchWorktree,
        oid: str,
        git_run: Runner,
        state_dir: Path | None,
        *,
        landed: str,
    ) -> dispatch_worktree.IntegrateResult:
        def git_and_interrupt(args: Sequence[str]) -> CommandResult:
            result = git_run(args)
            if args[2:4] == ["worktree", "remove"]:
                removals.append(result)
                if result.returncode == 0:
                    raise SystemExit(1)
            return result

        return finalize(record, oid, git_and_interrupt, state_dir, landed=landed)

    patches.setattr(dispatch_worktree_batch_finish, "finalize_clean_merge", interrupt)


def _assert_interrupted(state: Path, removals: list[CommandResult]) -> None:
    """Say what the pass did instead when it never reached the checkpoint."""
    try:
        outcomes = _integrate(state)
    except SystemExit:
        return
    pytest.fail(f"not interrupted: {outcomes}; worktree removals: {removals}")


@pytest.mark.parametrize(
    "checkpoint", ["push-verified", "worktree-removed", "member-published"]
)
@pytest.mark.parametrize("diverged", [False, True])
def test_batch_retries_exact_push_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkpoint: str, diverged: bool
) -> None:
    repo = tmp_path / "repo"
    dispatch_state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    base = git(repo, "rev-parse", "HEAD")
    origin = _rejecting_origin(repo, tmp_path)
    rec = _feature_worktree(repo, dispatch_state, "d-push", "push")
    _ = _file_result(repo, rec.dispatch_id)
    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        verification_merge_checks, "command", lambda *args: (0, "", 0.0)
    )

    (pending,) = _integrate(dispatch_state)
    expected = git(repo, "rev-parse", "HEAD")
    assert pending.outcome == "pending"
    assert "fixture rejection" in pending.detail
    assert git(origin, "rev-parse", "master") == base
    assert Path(rec.worktree).is_dir()

    (origin / "reject").unlink()
    decision = _file_result(repo, rec.dispatch_id, "decision", title="Hold retry")
    assert _integrate(dispatch_state)[0].brief_id == decision.id
    assert git(origin, "rev-parse", "master") == base
    assert briefs.resolve_brief(decision.id, state_dir=dispatch_state)
    hold = merge_holds.add_hold(
        merge_holds.new_hold(rec.dispatch_id, "manual member hold", "lead"),
        state_dir=dispatch_state,
    )
    assert _integrate(dispatch_state)[0].outcome == "pending"
    assert git(origin, "rev-parse", "master") == base
    assert isinstance(
        merge_holds.release_hold(hold.id, {}, state_dir=dispatch_state),
        merge_holds.Hold,
    )
    removals: list[CommandResult] = []
    with monkeypatch.context() as patches:
        if checkpoint == "worktree-removed":
            _interrupt_worktree_cleanup(patches, removals)
        else:
            _interrupt_after(patches, checkpoint)
        _assert_interrupted(dispatch_state, removals)

    assert git(origin, "rev-parse", "master") == expected
    if diverged:
        _ = git(repo, "reset", "--hard", base)
    _commit_file(repo, "external.txt", "external", "move local master")
    moved = git(repo, "rev-parse", "HEAD")
    if not diverged:
        decision = _file_result(repo, rec.dispatch_id, "decision", title="Hold replay")
        assert _integrate(dispatch_state)[0].brief_id == decision.id
        assert briefs.resolve_brief(decision.id, state_dir=dispatch_state)
    assert _integrate(dispatch_state)[0].outcome == (
        "pending" if diverged else "merged"
    )
    assert git(repo, "rev-parse", "HEAD") == moved
    if not diverged:
        assert not git(repo, "branch", "--list", rec.branch)
        assert not Path(rec.worktree).exists()
    assert git(origin, "rev-parse", "master") == expected
    attempts = (origin / "attempts").read_text(encoding="utf-8").splitlines()
    assert attempts == [f"{base} {expected} refs/heads/master"] * 2


@dataclass
class _RollbackGate:
    repo: Path
    state: Path
    base: str
    original: str
    reason: str
    original_only: bool = True
    shas: list[str] = field(default_factory=list[str])

    def run(
        self, argv: list[str], scratch: Scratch, timeout: float
    ) -> tuple[int, str, float]:
        if argv[:2] == ["git", "revert"] and (
            self.original_only or self.reason == "conflict"
        ):
            return 1, "fixture conflict", 0.0
        if argv[0] == "git":
            return real_command(argv, scratch, timeout)
        if argv != ["just", "ci"]:
            return 0, "", 0.0
        self.shas.append(git(scratch.checkout, "rev-parse", "HEAD"))
        if len(self.shas) <= 2:
            return 1, "red batch or red fix-up", 0.0
        assert git(scratch.checkout, "rev-parse", "HEAD^{tree}") == git(
            self.repo, "rev-parse", f"{self.base}^{{tree}}"
        )
        self.before_advance()
        return int(self.reason == "red-gate"), "rollback gate", 0.0

    def before_advance(self) -> None:
        if self.reason == "stale":
            _commit_file(
                self.repo, "external.txt", "external", "advance during rollback gate"
            )
        if self.reason == "dirty":
            (self.repo / "dirty.txt").touch()
        if self.reason == "hold":
            _ = merge_holds.add_hold(
                merge_holds.new_hold(self.original, "new rollback hold", "lead"),
                state_dir=self.state,
            )


@pytest.mark.parametrize(
    "reason",
    ["conflict", "red-gate", "stale", "dirty", "hold", "policy", "interrupted"],
)
def test_failed_original_fixup_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    repo = tmp_path / "repo"
    dispatch_state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    base = git(repo, "rev-parse", "HEAD")
    origin = _rejecting_origin(repo, tmp_path)
    (origin / "reject").unlink()
    original = _feature_worktree(repo, dispatch_state, "d-red", "red")
    _ = _file_result(repo, original.dispatch_id)
    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )
    gate = _RollbackGate(repo, dispatch_state, base, original.dispatch_id, reason)
    monkeypatch.setattr(verification_batch_checks, "command", gate.run)
    monkeypatch.setattr(verification_merge_checks, "command", gate.run)
    (first,) = _integrate(dispatch_state)
    assert first.recovery is not None
    dispatch_worktree.deliver_recovery(
        first.recovery, cli_parallel._submit_batch_recovery
    )
    repair = _feature_worktree(
        repo, dispatch_state, first.recovery.dispatch_id, "fix-up", "repair.txt"
    )
    if reason == "policy":
        _commit_file(
            Path(repair.worktree),
            "agent-ops-verification.toml",
            "version = 1\nenabled = false\n",
            "disable rollback policy",
        )
    dispatch_worktree.upsert_record(
        replace(repair, goal=first.recovery.goal, scope="existing-module-fix"),
        dispatch_state,
    )
    _ = _file_result(repo, repair.dispatch_id)
    gate.original_only = False
    gates = gate.shas

    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    if reason == "interrupted":
        with monkeypatch.context() as patches:
            _interrupt_after(patches, "push-pending")
            with pytest.raises(SystemExit):
                _ = _integrate(dispatch_state)
        assert git(origin, "rev-parse", "master") == base
        assert batch.tip() == gates[-1]
        hold = _file_result(
            repo, repair.dispatch_id, "decision", title="Hold rollback replay"
        )
        assert _integrate(dispatch_state)[0].brief_id == hold.id
        assert git(origin, "rev-parse", "master") == base
        assert briefs.resolve_brief(hold.id, state_dir=dispatch_state)
        outcomes = _integrate(dispatch_state)
        assert [row.outcome for row in outcomes] == ["reverted", "reverted"]
        assert git(origin, "rev-parse", "master") == gates[-1]
        assert git(repo, "rev-parse", f"{gates[-1]}^") == gates[1]
        assert len(gates) == 3
        assert not batch.pending()
        return

    (held,) = _integrate(dispatch_state)
    assert held.outcome == "pending"
    assert held.recovery is None
    assert _integrate(dispatch_state)[0].recovery is None
    (terminal,) = [row for row in batch.active_events() if row.kind == "terminal-held"]
    assert terminal.fields["dispatch"] == repair.dispatch_id
    assert terminal.fields["failed"] == gates[1]
    assert len(gates) == (2 if reason in ("conflict", "policy") else 3)
    if reason == "stale":
        assert batch.tip() != gates[1]
    else:
        assert batch.tip() == gates[1]
    assert git(origin, "rev-parse", "master") == base
    assert Path(original.worktree).is_dir()
    assert Path(repair.worktree).is_dir()


def _local_only_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, str, Path, dispatch_worktree.DispatchWorktree]:
    repo = tmp_path / "repo"
    dispatch_state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    base = git(repo, "rev-parse", "HEAD")
    origin = _rejecting_origin(repo, tmp_path)
    rec = _feature_worktree(repo, dispatch_state, "d-local", "local")
    _ = _file_result(repo, rec.dispatch_id)
    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        verification_merge_checks, "command", lambda *args: (0, "", 0.0)
    )
    return repo, dispatch_state, base, origin, rec


def test_local_only_batch_ignores_an_earlier_push_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, state, base, origin, _ = _local_only_batch(tmp_path, monkeypatch)
    _ = verification_push.record_push_hold(
        verification_push.PushHold(str(repo), "master", base, "earlier failure"),
        state_dir=state,
    )
    _ = git(repo, "config", "agent-ops.localOnly", "true")

    (landed,) = _integrate(state)

    assert landed.outcome == "merged"
    assert git(origin, "rev-parse", "master") == base
    assert not (origin / "attempts").exists()


@pytest.mark.parametrize(
    "scenario",
    ["new", "cached", "failed", "interrupted", "no-disk", "held", "changed-tree"],
)
def test_pending_master_retries_same_tip_after_quota_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    repo, state, base, origin, rec = _local_only_batch(tmp_path, monkeypatch)
    (origin / "reject").unlink()
    disk = tmp_path / "disk"
    disk.mkdir()
    monkeypatch.setenv("BUILD_SCRATCH_ROOT", str(disk))
    monkeypatch.setattr(
        verification_scratch,
        "_disk_backed",
        lambda path: path == disk and scenario != "no-disk",
    )
    quota_log = (
        "FAILED test_artifact_store.py::test_retrieve[copy]\n"
        f"E   OSError: [Errno {errno.EDQUOT}] Disk quota exceeded: '/tmp/artifact'\n"
    )
    attempts: list[tuple[str, Path]] = []

    def full(
        argv: list[str], scratch: Scratch, _timeout: float
    ) -> tuple[int, str, float]:
        if argv != ["just", "ci"]:
            return 0, "", 0.0
        assert git(origin, "rev-parse", "master") == base
        attempts.append((git(scratch.checkout, "rev-parse", "HEAD"), scratch.root))
        if len(attempts) == 1:
            return 1, quota_log, 0.0
        assert scratch.env()["TMPDIR"] == scratch.env()["BUILD_SCRATCH_ROOT"]
        match scenario:
            case "interrupted":
                raise SystemExit(1)
            case "failed":
                return 1, "AssertionError: fixture retry failed\n", 0.0
            case "held":
                _ = merge_holds.add_hold(
                    merge_holds.new_hold(rec.dispatch_id, "fixture merge hold", "lead"),
                    state_dir=state,
                )
            case "changed-tree":
                _ = (scratch.checkout / "app.txt").write_text(
                    "modified", encoding="utf-8"
                )
        return 0, "full suite passed\n", 0.0

    monkeypatch.setattr(verification_merge_checks, "command", full)
    if scenario in {"cached", "interrupted"}:
        with monkeypatch.context() as patches:
            if scenario == "cached":
                _interrupt_after(patches, "full-result")
            with pytest.raises(SystemExit):
                _ = _integrate(state)
        assert Path(rec.worktree).is_dir()

    (landed,) = _integrate(state)

    tip = git(repo, "rev-parse", "HEAD")
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    logs = [path.read_text(encoding="utf-8") for path in batch.folder.glob("*.log")]
    assert quota_log in logs
    assert sum(event.kind == "full-storage-retry" for event in batch.entries()) == 1
    assert not any(event.kind == "recovery-requested" for event in batch.entries())
    expected_attempts = 1 if scenario == "no-disk" else 2
    assert [sha for sha, _ in attempts] == [tip] * expected_attempts
    assert [root.parent for _, root in attempts[1:]] == [disk] * (expected_attempts - 1)
    if scenario in {"new", "cached"}:
        assert landed.outcome == "merged"
        assert git(origin, "rev-parse", "master") == tip
        assert "full suite passed\n" in logs
        return
    assert landed.outcome == "pending"
    assert git(origin, "rev-parse", "master") == base
    assert [member.dispatch for member in batch.pending()] == [rec.dispatch_id]
    if scenario != "held":
        assert landed.brief_id
        assert "Original log" in landed.detail
        assert (
            "No writable local disk" if scenario == "no-disk" else "Retry log"
        ) in landed.detail
    (resumed,) = _integrate(state)
    assert resumed.brief_id == landed.brief_id
    assert len(attempts) == expected_attempts


@pytest.mark.parametrize("moved", [False, True])
def test_local_only_settles_a_batch_waiting_to_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moved: bool
) -> None:
    repo, state, base, origin, rec = _local_only_batch(tmp_path, monkeypatch)
    (pending,) = _integrate(state)
    assert pending.outcome == "pending"
    attempts = (origin / "attempts").read_text(encoding="utf-8")
    _ = git(repo, "config", "agent-ops.localOnly", "true")
    if moved:
        _commit_file(repo, "external.txt", "external", "move local master")

    (landed,) = _integrate(state)

    assert landed.outcome == "merged"
    assert git(origin, "rev-parse", "master") == base
    assert (origin / "attempts").read_text(encoding="utf-8") == attempts
    assert not Path(rec.worktree).exists()
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    assert not batch.pending()


def _time_out_local_only_reads(patches: pytest.MonkeyPatch) -> None:
    run = commands._run_in_group

    def slow(
        argv: Sequence[str],
        *,
        text: bool,
        timeout: float,
        cwd: Path | None,
        env: Mapping[str, str] | None,
    ) -> CommandResult:
        if "agent-ops.localOnly" in argv:
            raise subprocess.TimeoutExpired(list(argv), timeout)
        return run(argv, text=text, timeout=timeout, cwd=cwd, env=env)

    patches.setattr(commands, "_run_in_group", slow)


def test_unreadable_setting_keeps_a_batch_waiting_to_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, state, base, origin, rec = _local_only_batch(tmp_path, monkeypatch)
    (first,) = _integrate(state)
    assert first.outcome == "pending"
    (origin / "reject").unlink()
    held = verification_push.push_hold(repo, "master", state_dir=state)
    assert held is not None

    with monkeypatch.context() as patches:
        _time_out_local_only_reads(patches)
        (unknown,) = _integrate(state)

    assert unknown.outcome == "pending"
    assert "Cannot read `agent-ops.localOnly`" in unknown.detail
    assert git(origin, "rev-parse", "master") == base
    assert verification_push.push_hold(repo, "master", state_dir=state) == held
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    assert batch.pending()
    assert "push-skipped" not in {row.kind for row in batch.entries()}
    assert Path(rec.worktree).is_dir()

    (landed,) = _integrate(state)
    assert landed.outcome == "merged"
    assert git(origin, "rev-parse", "master") == git(repo, "rev-parse", "HEAD")


def test_unreadable_setting_holds_a_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    base = git(repo, "rev-parse", "HEAD")
    origin = _rejecting_origin(repo, tmp_path)
    (origin / "reject").unlink()
    rec = _feature_worktree(repo, state, "d-merge", "merge")
    _ = _file_result(repo, rec.dispatch_id)
    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )

    with monkeypatch.context() as patches:
        _time_out_local_only_reads(patches)
        (unknown,) = _integrate(state)

    assert unknown.outcome == "pending"
    assert "Cannot read `agent-ops.localOnly`" in unknown.detail
    assert git(repo, "rev-parse", "HEAD") == base
    assert git(origin, "rev-parse", "master") == base

    (landed,) = _integrate(state)
    assert landed.outcome == "merged"
    assert git(origin, "rev-parse", "master") == git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("pushed_externally", [False, True])
def test_external_master_advance_during_verification_publishes_verified_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pushed_externally: bool
) -> None:
    repo, state, _base, origin, rec = _local_only_batch(tmp_path, monkeypatch)
    (origin / "reject").unlink()
    verified: list[str] = []

    def full(
        argv: list[str], scratch: Scratch, timeout: float
    ) -> tuple[int, str, float]:
        if argv == ["just", "ci"]:
            verified.append(git(scratch.checkout, "rev-parse", "HEAD"))
            _commit_file(repo, "external.txt", "outside", "external advance")
            if pushed_externally:
                _ = git(repo, "push", "origin", "master")
            return 0, "ok", 0.0
        return (
            real_command(argv, scratch, timeout) if argv[0] == "git" else (0, "", 0.0)
        )

    monkeypatch.setattr(verification_merge_checks, "command", full)
    (landed,) = _integrate(state)

    assert landed.outcome == "merged"
    assert len(verified) == 1
    head = git(repo, "rev-parse", "HEAD")
    assert head != verified[0]
    assert git(origin, "rev-parse", "master") == (
        head if pushed_externally else verified[0]
    )
    assert not Path(rec.worktree).exists()
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    assert not batch.pending()


def test_held_batch_blocker_does_not_self_block_publication_and_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, state, _base, origin, rec = _local_only_batch(tmp_path, monkeypatch)
    (pending,) = _integrate(state)
    assert pending.outcome == "pending"
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    held_brief = dispatch_worktree_batch_finish.batch_blocker(
        batch, rec, "Temporary hold during verification", state
    )
    assert held_brief.brief_id
    (origin / "reject").unlink()

    (landed,) = _integrate(state)

    assert landed.outcome == "merged"
    assert not batch.pending()
    open_ids = {b.id for b in briefs.list_briefs(rec.division, state_dir=state)}
    assert held_brief.brief_id not in open_ids


@pytest.mark.parametrize("with_global_identity", [True, False])
def test_revert_commit_succeeds_without_repo_local_git_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_global_identity: bool
) -> None:
    repo = tmp_path / "repo"
    state = _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _commit_file(
        repo, "agent-ops-verification.toml", "version = 1\nenabled = true\n", "enroll"
    )
    base = git(repo, "rev-parse", "HEAD")
    rec = _feature_worktree(repo, state, "d-no-id", "no-id", "bad.txt")
    _ = _file_result(repo, rec.dispatch_id)
    _ = git(repo, "config", "--unset", "user.name")
    _ = git(repo, "config", "--unset", "user.email")
    global_cfg = tmp_path / "global.gitconfig"
    _ = global_cfg.write_text(
        "[user]\n\tname = Global Reviewer\n\temail = global@example.invalid\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_cfg))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for env_key in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr(
        dispatch_merge_candidate, "tiered_evidence", lambda *args, **kwargs: None
    )
    runs: list[str] = []

    def full(
        argv: list[str], scratch: Scratch, timeout: float
    ) -> tuple[int, str, float]:
        if argv == ["just", "ci"]:
            runs.append(git(scratch.checkout, "rev-parse", "HEAD"))
            if not with_global_identity and len(runs) == 1:
                _ = global_cfg.write_text("", encoding="utf-8")
            return int(len(runs) == 1), "ci", 0.0
        return (
            real_command(argv, scratch, timeout) if argv[0] == "git" else (0, "", 0.0)
        )

    monkeypatch.setattr(verification_batch_checks, "command", full)
    monkeypatch.setattr(verification_merge_checks, "command", full)

    (outcome,) = _integrate(state)

    assert outcome.outcome == "reverted"
    assert git(repo, "rev-parse", "HEAD^{tree}") == git(
        repo, "rev-parse", f"{base}^{{tree}}"
    )
    author = git(repo, "log", "-1", "--format=%an <%ae>")
    assert author == (
        "Global Reviewer <global@example.invalid>"
        if with_global_identity
        else "agent-ops <agent-ops@localhost>"
    )
