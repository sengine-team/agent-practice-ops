"""``agent-ops verify --full`` records the check the installer requires."""

from __future__ import annotations

import errno
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _unit_integration_helpers import git
from agent_ops import cli, verification_merge_checks, verification_scratch
from agent_ops.verification_release import require_full
from agent_ops.verification_scratch import Scratch
from agent_ops.verification_scratch import command as real_command

if TYPE_CHECKING:
    from collections.abc import Sequence

_POLICY = "version = 1\nenabled = true\n"


@pytest.mark.parametrize("error", [errno.ENOSPC, errno.EDQUOT])
def test_scratch_setup_reports_storage_errno(
    monkeypatch: pytest.MonkeyPatch, error: int
) -> None:
    def exhausted(**_options: object) -> str:
        raise OSError(error, "fixture scratch failure")

    monkeypatch.setattr(verification_scratch.tempfile, "mkdtemp", exhausted)
    with (
        pytest.raises(
            verification_scratch.ScratchStorageError, match="fixture scratch failure"
        ),
        verification_scratch.scratch_checkout(Path.cwd(), "HEAD"),
    ):
        pytest.fail("scratch setup should fail before handing out a checkout")


@pytest.mark.parametrize(
    ("output", "confirmed"),
    [
        (
            f"E   OSError: [Errno {errno.EDQUOT}] Disk quota exceeded: '/tmp/artifact'",
            True,
        ),
        (f"OSError: [Errno {errno.ENOSPC}] No space left on device", True),
        ("AssertionError: expected Disk quota exceeded", False),
        ("    raise OSError('[Errno 28] No space left on device')", False),
        ("OSError: [Errno 13] Permission denied", False),
    ],
)
def test_storage_diagnostic_requires_errno(output: str, confirmed: bool) -> None:
    assert verification_scratch.storage_diagnostic(output) is confirmed


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("BUILD_SCRATCH_ROOT", str(tmp_path / "scratch"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _ = git(repo, "init", "-q", "-b", "master")
    _ = (repo / "agent-ops-verification.toml").write_text(_POLICY, encoding="utf-8")
    _ = git(repo, "add", ".")
    _ = git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )

    def fake(args: Sequence[str], scratch: Scratch, limit: int) -> tuple[int, str, str]:
        if list(args) == ["just", "ci"]:
            return status, "ci output\n", ""
        if args[0] == "git":
            return real_command(list(args), scratch, limit)
        return 0, "", ""

    monkeypatch.setattr(verification_merge_checks, "command", fake)
    return repo


@pytest.mark.parametrize("status", [0, 3])
def test_verify_full_records_the_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: int,
) -> None:
    repo = _repo(tmp_path, monkeypatch, status)
    head = git(repo, "rev-parse", "HEAD")

    code = cli.main(["verify", "--full", "--repo", str(repo)])

    out = capsys.readouterr().out
    assert code == int(status != 0)
    assert ("passed" if status == 0 else "failed") in out
    assert f"{head}-ci-" in out
    if status == 0:
        assert require_full(repo, head)
    else:
        with pytest.raises(ValueError, match="failed"):
            _ = require_full(repo, head)


@pytest.mark.parametrize("name", ["agent-ops-verification.toml", "untracked.txt"])
def test_verify_full_refuses_a_dirty_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    repo = _repo(tmp_path, monkeypatch, 0)
    head = git(repo, "rev-parse", "HEAD")
    with (repo / name).open("a", encoding="utf-8") as handle:
        _ = handle.write("# edit\n")

    assert cli.main(["verify", "--full", "--repo", str(repo)]) == 2

    assert "clean" in capsys.readouterr().err
    with pytest.raises(ValueError, match="Missing full"):
        _ = require_full(repo, head)


@pytest.mark.parametrize(
    "extra",
    [
        ["--candidate", "HEAD"],
        ["--base", "HEAD~1"],
        ["--target", "HEAD"],
        ["--run"],
        ["--json"],
    ],
)
def test_verify_full_rejects_diff_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    repo = _repo(tmp_path, monkeypatch, 0)
    head = git(repo, "rev-parse", "HEAD")

    assert cli.main(["verify", "--full", "--repo", str(repo), *extra]) == 2

    assert extra[0] in capsys.readouterr().err
    with pytest.raises(ValueError, match="Missing full"):
        _ = require_full(repo, head)


def test_scratch_env_preserves_host_mise_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MISE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("MISE_DATA_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "host-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "host-data"))
    scratch = Scratch(
        tmp_path / "root", tmp_path / "root/checkout", tmp_path / "root/home"
    )

    env = scratch.env()

    assert env["HOME"] == str(scratch.home)
    assert env["XDG_CONFIG_HOME"] == str(scratch.home / ".config")
    assert env["MISE_CONFIG_DIR"] == str(tmp_path / "host-config" / "mise")
    assert env["MISE_DATA_DIR"] == str(tmp_path / "host-data" / "mise")

    monkeypatch.setenv("MISE_CONFIG_DIR", str(tmp_path / "custom-mise-config"))
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "custom-mise-data"))

    custom_env = scratch.env()

    assert custom_env["MISE_CONFIG_DIR"] == str(tmp_path / "custom-mise-config")
    assert custom_env["MISE_DATA_DIR"] == str(tmp_path / "custom-mise-data")


def _commit_file(repo: Path, name: str, content: str, message: str) -> str:
    _ = (repo / name).write_text(content, encoding="utf-8")
    _ = git(repo, "add", name)
    _ = git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        message,
    )
    return git(repo, "rev-parse", "HEAD").strip()


def test_verify_batch_clear_archives_orphaned_batch_and_unblocks_verify_full(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import verification_batch
    from agent_ops.commands import make_runner

    repo = _repo(tmp_path, monkeypatch, 0)
    base = git(repo, "rev-parse", "HEAD").strip()
    orphaned = _commit_file(repo, "orphan.txt", "stale\n", "orphaned batch merge")
    _ = git(repo, "reset", "--hard", "-q", base)

    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    member = verification_batch.Member("d-stale", base, orphaned, orphaned)
    batch.record_member("merged-unverified", member)

    assert cli.main(["verify", "--full", "--repo", str(repo)]) == 2
    assert "pending" in capsys.readouterr().err

    assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "Cleared stale verification batch" in out
    assert not batch.pending()
    archives = list((batch.folder / "archive").glob("stale-*.jsonl"))
    assert len(archives) == 1
    assert "d-stale" in archives[0].read_text(encoding="utf-8")
    assert any(entry.kind == "stale-cleared" for entry in batch.entries())

    assert cli.main(["verify", "--full", "--repo", str(repo)]) == 0


def test_verify_batch_clear_refuses_ancestor_dirty_and_locked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import verification_batch
    from agent_ops.commands import make_runner

    repo = _repo(tmp_path, monkeypatch, 0)
    base = git(repo, "rev-parse", "HEAD").strip()
    merged = _commit_file(repo, "landed.txt", "ok\n", "landed merge")

    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    batch.record_member(
        "merged-unverified",
        verification_batch.Member("d-live", base, merged, merged),
    )

    assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 2
    assert "ancestor" in capsys.readouterr().err
    assert len(batch.pending()) == 1

    _ = (repo / "dirty.txt").write_text("untracked\n", encoding="utf-8")
    assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 2
    assert "not clean" in capsys.readouterr().err
    (repo / "dirty.txt").unlink()

    with batch.lease():
        assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 2
        assert "another integration owns master" in capsys.readouterr().err


def test_batch_blocker_dedupes_and_cools_down_held_briefs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    from agent_ops import (
        briefs,
        dispatch_worktree_batch_finish,
        dispatch_worktree_store,
        verification_batch,
    )
    from agent_ops.commands import make_runner

    repo = _repo(tmp_path, monkeypatch, 0)
    base = git(repo, "rev-parse", "HEAD").strip()
    state_dir = tmp_path / "state" / "agent-ops"
    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    batch.record_member(
        "merged-unverified",
        verification_batch.Member("d-held", base, base, base),
    )
    rec = dispatch_worktree_store.DispatchWorktree(
        dispatch_id="d-held",
        division="agent-practice",
        repo=str(repo),
        worktree=str(repo),
        branch="dispatch/d-held",
        base_commit=base,
        agent="worker-1",
        created_at=0.0,
    )

    now = time.time()
    first = dispatch_worktree_batch_finish.batch_blocker(
        batch, rec, "Integration target moved.", state_dir, now=now
    )
    second = dispatch_worktree_batch_finish.batch_blocker(
        batch, rec, "Integration target moved.", state_dir, now=now + 30.0
    )
    assert first.brief_id
    assert second.brief_id == first.brief_id
    assert len(briefs.list_briefs("agent-practice", state_dir=state_dir)) == 1

    assert briefs.resolve_brief(first.brief_id, state_dir=state_dir) is not None
    third = dispatch_worktree_batch_finish.batch_blocker(
        batch, rec, "Integration target moved.", state_dir, now=now + 60.0
    )
    assert third.brief_id == first.brief_id
    assert not briefs.list_briefs("agent-practice", state_dir=state_dir)

    fourth = dispatch_worktree_batch_finish.batch_blocker(
        batch,
        rec,
        "Integration target moved.",
        state_dir,
        now=now + dispatch_worktree_batch_finish.HELD_BRIEF_COOLDOWN_S + 10.0,
    )
    assert fourth.brief_id
    assert fourth.brief_id != first.brief_id
    assert len(briefs.list_briefs("agent-practice", state_dir=state_dir)) == 1


def test_verify_full_and_clear_unwedge_external_master_advance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import (
        briefs,
        verification_batch,
        verification_batch_checks,
        verification_push,
    )
    from agent_ops.commands import make_runner

    repo = _repo(tmp_path, monkeypatch, 0)
    state_dir = tmp_path / "state" / "agent-ops"
    base = git(repo, "rev-parse", "HEAD").strip()
    merged = _commit_file(repo, "batch.txt", "batch\n", "batch merge")

    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    batch.record_member(
        "merged-unverified",
        verification_batch.Member("d-adv", base, merged, merged),
    )

    # Non-master branch ahead of pending master must not bypass pending batch refusal.
    _ = git(repo, "switch", "-c", "feature")
    _ = _commit_file(repo, "feat.txt", "feat\n", "feature commit")
    assert cli.main(["verify", "--full", "--repo", str(repo)]) == 2
    assert "pending" in capsys.readouterr().err
    _ = git(repo, "switch", "master")

    # Verified batch still at master HEAD must stay refused by verify-batch clear.
    assert verification_batch_checks.verify(batch, merged, fresh=True).passed
    assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 2
    assert "ancestor" in capsys.readouterr().err

    # External advance on master: clear refuses until HEAD is verified.
    external = _commit_file(repo, "ext.txt", "ext\n", "external advance")
    assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 2
    assert "ancestor" in capsys.readouterr().err

    # Unpushed ancestor PushHold & push-failed brief stay preserved when cleared.
    push_b = briefs.add_brief(
        briefs.BriefInput("agent-practice", "Push failed", "detail", "blocker"),
        state_dir=state_dir,
    )
    batch.record("push-failed", commit=merged, brief_id=push_b.id)
    unpushed_hold = verification_push.record_push_hold(
        verification_push.PushHold(str(repo), "master", merged, "unpushed", push_b.id),
        state_dir=state_dir,
    )

    assert cli.main(["verify", "--full", "--repo", str(repo)]) == 0
    assert external in capsys.readouterr().out
    assert require_full(repo, external)

    assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 0
    assert "Cleared stale verification batch" in capsys.readouterr().out
    assert not batch.pending()
    assert (
        verification_push.push_hold(repo, "master", state_dir=state_dir)
        == unpushed_hold
    )
    assert any(
        b.id == push_b.id
        for b in briefs.list_briefs("agent-practice", state_dir=state_dir)
    )


def test_verify_batch_clear_resolves_blocker_briefs_and_clears_push_holds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import briefs, verification_batch, verification_push
    from agent_ops.commands import make_runner

    repo = _repo(tmp_path, monkeypatch, 0)
    other = tmp_path / "other"
    other.mkdir()
    base = git(repo, "rev-parse", "HEAD").strip()
    orphaned = _commit_file(repo, "orphan.txt", "stale\n", "orphaned merge")
    _ = git(repo, "reset", "--hard", "-q", base)
    state_dir = tmp_path / "state" / "agent-ops"

    batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
    assert batch is not None
    batch.record_member(
        "merged-unverified",
        verification_batch.Member("d-leak", base, orphaned, orphaned),
    )
    held_b = briefs.add_brief(
        briefs.BriefInput("agent-practice", "Batch held", "detail", "blocker"),
        state_dir=state_dir,
    )
    push_b = briefs.add_brief(
        briefs.BriefInput("agent-practice", "Push failed", "detail", "blocker"),
        state_dir=state_dir,
    )
    batch.record("held-batch-blocker", commit=orphaned, brief_id=held_b.id)
    batch.record("push-failed", commit=orphaned, brief_id=push_b.id)
    _ = verification_push.record_push_hold(
        verification_push.PushHold(
            str(repo), "master", orphaned, "rejected", push_b.id
        ),
        state_dir=state_dir,
    )
    other_hold = verification_push.record_push_hold(
        verification_push.PushHold(str(other), "master", orphaned, "unrelated"),
        state_dir=state_dir,
    )

    assert cli.main(["verify-batch", "clear", "--repo", str(repo)]) == 0
    assert "Cleared stale verification batch" in capsys.readouterr().out
    assert not batch.pending()
    assert briefs.list_briefs("agent-practice", state_dir=state_dir) == []
    assert verification_push.push_hold(repo, "master", state_dir=state_dir) is None
    assert (
        verification_push.push_hold(other, "master", state_dir=state_dir) == other_hold
    )
