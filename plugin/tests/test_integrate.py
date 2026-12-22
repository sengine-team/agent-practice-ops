"""Test the integrator merge queue, collision checks and rollback."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import cast

import pytest
from _prebrief_helpers import receipt_verifier
from _unit_integration_helpers import (
    GIT,
    GROWTH,
    NOW,
    PLAN,
    Setup,
    entries,
    finish,
    git,
    make_run,
    status_of,
    subjects,
    tree_of,
    work,
)
from _unit_integration_helpers import state as state
from agent_ops import (
    briefs,
    claims,
    cli,
    collide,
    dispatch,
    dispatch_worktree,
    gitrun,
    hook,
    ledger,
    merge_holds,
    paths,
    sprawl_api,
    units,
)
from agent_ops import integrate as integrate_module
from agent_ops.integrate import (
    IntegrateError,
    default_checks,
    integrate,
    integrator_worktree,
    merge_order,
)
from agent_ops.integration import ensure_integration
from agent_ops.runs import load_run, locked_run, resolve_session

# ------------------------------------------------------------- merge order


def test_producer_merged_before_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _ = work(setup, "c", {"src/reports/r.py": "reports v2\n"})
    _ = work(setup, "d", {"src/reports/d.py": "dee\n"})
    for unit in ("c", "a", "d"):
        finish(setup, unit)
    approval = units.load_approval(setup.run)
    assert approval is not None
    rows = approval.units.units
    assert merge_order(rows, done={"a", "c", "d"}, merged=set()) == ["a", "c"]
    assert merge_order(rows, done={"a", "c"}, merged={"a"}) == ["c"]
    assert merge_order(rows, done={"c"}, merged=set()) == []  # a not done: waits

    results = integrate(setup.repo, setup.run, [], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [
        ("a", "merged"),
        ("c", "merged"),
        ("d", "waiting"),
    ]
    assert results[2].reason == "needs b"
    assert subjects(setup) == [
        "agent-ops: merge unit a",
        "agent-ops: merge unit c",
    ]
    merged = entries(setup, "merged")
    assert [e.fields["unit"] for e in merged] == ["a", "c"]
    tip = git(setup.repo, "rev-parse", setup.integration)
    assert merged[-1].fields["commit"] == tip
    assert status_of(setup, "a") == status_of(setup, "c") == "done"  # R10
    # Merged units are not merged again.
    again = integrate(setup.repo, setup.run, [], now=NOW + 1)
    assert [(r.unit, r.outcome) for r in again] == [("d", "waiting")]
    assert git(setup.repo, "rev-parse", setup.integration) == tip


def test_merge_hold_keeps_unit_and_dependents_waiting_until_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    branch = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _ = work(setup, "c", {"src/reports/r.py": "reports v2\n"})
    for unit in ("a", "c"):
        finish(setup, unit)
    hold = merge_holds.add_hold(merge_holds.new_hold(branch, "owner-review", "owner"))
    held = integrate(setup.repo, setup.run, [], now=NOW)
    assert [(r.unit, r.outcome) for r in held] == [("a", "waiting"), ("c", "waiting")]
    assert (hold.id in held[0].reason, status_of(setup, "a")) == (True, "done")
    assert not isinstance(merge_holds.release_hold(hold.id, {}), str)
    merged = integrate(setup.repo, setup.run, [], now=NOW + 1)
    assert [r.outcome for r in merged] == ["merged", "merged"]


@pytest.mark.parametrize(
    "unit_id",
    ["review-pipeline-responsibility", "review-" + "pipeline-" * 6 + "responsibility"],
)
def test_unit_merge_subject_fits_gitlint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit_id: str
) -> None:
    setup = make_run(
        tmp_path,
        monkeypatch,
        plan=PLAN.replace("| b | Proofs", f"| {unit_id} | Proofs").replace(
            "| b | no", f"| {unit_id} | no"
        ),
    )
    _ = work(setup, unit_id, {"src/proofs/p.py": "proofs v2\n"})
    finish(setup, unit_id)

    results = integrate(setup.repo, setup.run, [], now=NOW)

    assert [(r.unit, r.outcome) for r in results if r.outcome == "merged"] == [
        (unit_id, "merged")
    ]
    (subject,) = subjects(setup)
    assert len(subject) <= 72
    body = git(setup.repo, "show", "-s", "--format=%b", setup.integration)
    assert body.splitlines() == [f"Unit: {unit_id}", f"Run: {setup.run}"]


def test_clean_merge_failing_check_reverted_and_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    # b's own check passes on its branch, but not once a is merged.
    _ = work(setup, "b", {"src/proofs/p.py": "proofs v2\n"})
    _ = work(setup, "c", {"src/reports/r.py": "reports v2\n"})
    for unit in ("a", "b", "c"):
        finish(setup, unit)
    results = integrate(setup.repo, setup.run, [], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [
        ("a", "merged"),
        ("b", "blocked"),
        ("c", "waiting"),
    ]
    assert "check failed" in results[1].reason
    assert "stopped" in results[2].reason
    after_a = entries(setup, "merged")[0].fields["commit"]
    assert git(setup.repo, "rev-parse", setup.integration) == after_a
    assert status_of(setup, "b") == "blocked"
    blocked = entries(setup, "blocked")
    assert len(blocked) == 1
    assert blocked[0].fields["unit"] == "b"
    assert blocked[0].fields["reason"] == "check"
    output = blocked[0].fields["output"]
    assert isinstance(output, str)
    assert "core is core v2" in output
    tree = integrator_worktree(setup.repo, setup.run)
    assert git(tree, "status", "--porcelain") == ""
    assert (tree / "src/proofs/p.py").read_text() == "proofs\n"


def test_continue_goes_on_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _ = work(setup, "b", {"src/proofs/p.py": "proofs v2\n"})
    _ = work(setup, "c", {"src/reports/r.py": "reports v2\n"})
    for unit in ("a", "b", "c"):
        finish(setup, unit)
    results = integrate(setup.repo, setup.run, [], keep_going=True, now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [
        ("a", "merged"),
        ("b", "blocked"),
        ("c", "merged"),
    ]


def test_repo_check_failure_and_merge_conflict_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _ = work(setup, "b", {"src/proofs/p.py": "proofs v2\n"})
    finish(setup, "a")
    failing = ["python3", "-c", "print('repo check says no'); raise SystemExit(3)"]
    results = integrate(setup.repo, setup.run, [failing], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("a", "blocked")]
    assert "repo check says no" in str(entries(setup, "blocked")[0].fields["output"])
    base = ensure_integration(setup.repo, setup.run, GIT).base
    assert git(setup.repo, "rev-parse", setup.integration) == base

    # b conflicts with a commit already on the integration branch.
    tree = integrator_worktree(setup.repo, setup.run)
    _ = (tree / "src/proofs/p.py").write_text("integrator's proofs\n")
    _ = git(tree, "commit", "-q", "-am", "integrator edit")
    tip = git(tree, "rev-parse", "HEAD")
    finish(setup, "b")
    results = integrate(setup.repo, setup.run, [], now=NOW + 1)
    assert [(r.unit, r.outcome) for r in results] == [("b", "blocked")]
    assert results[0].reason == "the merge failed (conflict in src/proofs/p.py)"
    assert results[0].paths == ("src/proofs/p.py",)
    assert git(tree, "rev-parse", "HEAD") == tip
    assert git(tree, "status", "--porcelain") == ""
    assert entries(setup, "blocked")[-1].fields["reason"] == "conflict"


@pytest.mark.parametrize("scheduled", [False, True], ids=["integrate", "tick"])
def test_merge_hook_failure_records_hook_and_rewritten_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scheduled: bool
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n", "src/core/extra.py": "extra\n"})
    finish(setup, "a")
    state = ensure_integration(setup.repo, setup.run, GIT)
    tree = integrator_worktree(setup.repo, setup.run)
    hooks = setup.repo / ".git/hooks"
    hook = hooks / "pre-merge-commit"
    _ = hook.write_text(
        "#!/bin/sh\nprintf 'rewritten\\n' > src/core/a.py\n"
        "git add src/core/a.py\nexit 1\n"
    )
    hook.chmod(0o755)

    if scheduled:
        _ = units.set_status(setup.repo, setup.run, "b", "blocked")
        assert dispatch.tick(setup.repo, setup.run, NOW).integrated == ()
    else:
        [result] = integrate(setup.repo, setup.run, [], now=NOW)
        assert result.outcome == "blocked"
        assert result.paths == ("src/core/a.py",)
    assert entries(setup, "merge-failed")[-1].fields["reason"] == "hook"
    blocked = entries(setup, "blocked")[-1].fields
    assert blocked["reason"] == "hook"
    assert "pre-merge-commit" in str(blocked["text"])
    assert blocked["paths"] == ["src/core/a.py"]
    assert git(tree, "rev-parse", "HEAD") == state.tip
    assert git(tree, "status", "--porcelain") == ""


def test_dispatch_merge_hook_failure_reports_rewrites_and_restores_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_run(tmp_path, monkeypatch).repo
    rec = dispatch_worktree.prepare_build_worktree(
        repo, "d-hook", "agent-practice", "ao-hook"
    )
    assert rec is not None
    wt = Path(rec.worktree)
    (wt / "notes-worker.txt").write_text("worker\n")
    (wt / "feature.txt").write_text("feature\n")
    _ = git(wt, "add", ".")
    _ = git(wt, "commit", "-m", "worker edit")
    tip = git(wt, "rev-parse", "HEAD")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "gate: pass",
            f"Passed\ncommit: {tip}",
            "info",
            repo.name,
            rec.dispatch_id,
        )
    )
    notes = repo / "notes.txt"
    _ = notes.write_text("keep\n")
    hook = repo / ".git/hooks/pre-merge-commit"
    _ = hook.write_text(
        "#!/bin/sh\nprintf 'rewritten\\n' > notes-worker.txt\n"
        "echo 'Update pins...................Failed'\n"
        "echo '- hook id: pre-commit-update'\n"
        "echo '- files were modified by this hook'\nexit 1\n"
    )
    hook.chmod(0o755)
    tip = git(repo, "rev-parse", "HEAD")

    result = dispatch_worktree.integrate_dispatch(rec, agent_statuses={})

    assert result.outcome == "failed", result.detail
    [blocker] = [b for b in briefs.list_briefs() if b.severity == "blocker"]
    assert "pre-commit-update" in blocker.summary
    assert "rewritten by hooks: notes-worker.txt" in blocker.summary
    assert "feature.txt" not in blocker.summary
    assert result.conflict_files == ()
    assert git(repo, "status", "--porcelain") == "?? notes.txt"
    assert notes.read_text() == "keep\n"
    assert not (repo / ".git/MERGE_HEAD").exists()
    assert git(repo, "rev-parse", "HEAD") == tip
    assert wt.is_dir()
    assert rec.branch in git(repo, "branch", "--list")
    assert [row.status for row in dispatch_worktree.load_worktrees()] == ["failed"]
    assert dispatch_worktree.scan_conflicts() == []


# ---------------------------------------------------------------- safety


def test_integrator_worktree_is_excluded_from_the_main_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    (setup.repo / ".gitignore").unlink()
    _ = git(setup.repo, "commit", "-q", "-am", "no gitignore")
    exclude = setup.repo / ".git" / "info" / "exclude"
    exclude.unlink(missing_ok=True)
    _ = integrate(setup.repo, setup.run, [], now=NOW)
    assert integrator_worktree(setup.repo, setup.run).is_dir()
    assert ".worktrees/" in exclude.read_text().splitlines()
    assert git(setup.repo, "status", "--porcelain") == ""


def test_never_touches_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = make_run(tmp_path, monkeypatch)
    main_sha = git(setup.repo, "rev-parse", "refs/heads/main")
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _ = work(setup, "c", {"src/reports/r.py": "reports v2\n"})
    finish(setup, "a")
    finish(setup, "c")
    dirty = {
        "src/core/a.py": b"the owner's unsaved core\n",
        "src/reports/r.py": b"the owner's reports \x00 binary\n",
        "notes/untracked.txt": b"scratch the owner keeps\n",
    }
    for name, data in dirty.items():
        (setup.repo / name).parent.mkdir(parents=True, exist_ok=True)
        _ = (setup.repo / name).write_bytes(data)
    status = git(setup.repo, "status", "--porcelain")
    results = integrate(setup.repo, setup.run, [], now=NOW)
    assert [r.outcome for r in results] == ["merged", "merged"]
    for name, data in dirty.items():
        assert (setup.repo / name).read_bytes() == data
    assert git(setup.repo, "status", "--porcelain") == status
    assert git(setup.repo, "rev-parse", "refs/heads/main") == main_sha
    assert git(setup.repo, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert git(setup.repo, "rev-parse", "HEAD") == main_sha
    assert git(setup.repo, "remote") == ""  # nothing to push to, and no push made


def test_refuses_when_head_not_integration_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    assert integrate(setup.repo, setup.run, [], now=NOW) == []  # makes the worktree
    tree = integrator_worktree(setup.repo, setup.run)
    assert git(tree, "symbolic-ref", "HEAD") == f"refs/heads/{setup.integration}"
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    tip = git(setup.repo, "rev-parse", setup.integration)
    _ = git(tree, "checkout", "-q", "-b", "elsewhere")
    with pytest.raises(IntegrateError, match="HEAD"):
        _ = integrate(setup.repo, setup.run, [], now=NOW)
    _ = git(tree, "checkout", "-q", setup.integration)
    _ = (tree / "src/core/a.py").write_text("tracked change, not committed\n")
    with pytest.raises(IntegrateError, match="clean"):
        _ = integrate(setup.repo, setup.run, [], now=NOW)
    assert git(setup.repo, "rev-parse", setup.integration) == tip
    assert git(setup.repo, "rev-parse", "elsewhere") == tip
    assert entries(setup, "merged") == []
    assert status_of(setup, "a") == "done"


def test_refuses_when_sprawl_toml_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    # Broken after units init checked the module names, before the
    # integration branch starts from HEAD.
    _ = (setup.repo / "agent-practice-sprawl.toml").write_text(
        "[[module]]\nname = 'x'\n"
    )
    _ = git(setup.repo, "commit", "-q", "-am", "break agent-practice-sprawl.toml")
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    tip = git(setup.repo, "rev-parse", setup.integration)
    with pytest.raises(IntegrateError, match=r"sprawl\.toml"):
        _ = integrate(setup.repo, setup.run, [], now=NOW)
    assert git(setup.repo, "rev-parse", setup.integration) == tip


def test_refuses_when_plan_or_units_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    # A widened unit in units.json holds the plan: nothing merges.
    path = units.units_path(setup.repo, setup.run)
    assert path is not None
    original = path.read_text()
    _ = path.write_text(original.replace('"core"', '"core", "proofs"', 1))
    with pytest.raises(IntegrateError, match="changed after approval"):
        _ = integrate(setup.repo, setup.run, [], now=NOW)
    _ = path.write_text(original)
    # An edited plan file clears the approval: nothing merges either.
    plan = setup.repo / "docs/plans/x.md"
    _ = plan.write_text(
        PLAN.replace("| a | Producer | core |", "| a | Producer | core, proofs |")
    )
    with pytest.raises(IntegrateError):
        _ = integrate(setup.repo, setup.run, [], now=NOW)
    assert entries(setup, "merged") == []


def test_default_checks_follow_sprawl_toml(tmp_path: Path) -> None:
    """R11: sprawl runs after each merge when the tree has agent-practice-sprawl.toml."""
    assert default_checks(tmp_path) == []
    _ = (tmp_path / "agent-practice-sprawl.toml").write_text(GROWTH)
    [found] = default_checks(tmp_path)
    assert Path(found[0]).name == sprawl_api.SPRAWL_COMMAND
    assert found[1:] == ["check", "--no-update"]


# ---------------------------------------------------------------------- cli


def test_cli_integrate_records_session_and_prints_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _ = work(setup, "b", {"src/proofs/p.py": "proofs v2\n"})
    _ = work(setup, "d", {"src/reports/d.py": "dee\n"})
    for unit in ("a", "b", "d"):
        finish(setup, unit)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "integrator-1")
    code = cli.main(
        ["integrate", "--continue", "--check", "python3 -c 'pass'"],
        now=NOW,
        cwd=str(setup.repo),
    )
    out = capsys.readouterr().out
    assert code == 1  # a unit was blocked
    assert "a: merged" in out
    assert "b: blocked (" in out
    assert "d: waiting (needs b)" in out
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session == "integrator-1"


def test_cli_integrate_without_session_notes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    code = cli.main(["integrate", "--check", "true"], now=NOW, cwd=str(setup.repo))
    out = capsys.readouterr().out
    assert code == 0
    assert "Nothing to merge" in out
    assert f"Integrator for run {setup.run}: the session that ran this command." in out
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session is None


# --------------------------------------------------------------- collisions


def _claim(setup: Setup, unit: str, holder: str) -> None:
    tree = tree_of(setup, unit)
    got = claims.claim(
        setup.repo,
        setup.run,
        unit,
        holder,
        str(tree),
        f"run/{setup.run}/{unit}",
        NOW,
        base=git(tree, "merge-base", "HEAD", setup.integration),
    )
    assert isinstance(got, claims.Claim)


def test_collision_between_two_claimed_branches_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    branch_a = work(setup, "a", {"src/core/a.py": "core from a\n"})
    branch_b = work(setup, "b", {"src/core/a.py": "core from b\n"})
    _claim(setup, "a", "w1")
    _claim(setup, "b", "w2")
    assert collide.collisions(setup.repo, setup.run, branch_a, now=NOW) == [
        "src/core/a.py"
    ]
    found = entries(setup, "collision")
    assert len(found) == 1
    assert dict(found[0].fields) == {
        "branch": branch_a,
        "other": branch_b,
        "paths": ["src/core/a.py"],
    }
    # The same conflict again writes nothing new.
    assert collide.collisions(setup.repo, setup.run, branch_a, now=NOW + 1) == [
        "src/core/a.py"
    ]
    assert len(entries(setup, "collision")) == 1
    # The worker's Stop checks its own branch, outside the hook's locks.
    locks = [
        paths.run_dir(setup.run) / "run.json.lock",
        paths.session_file("w2").with_name("w2.json.lock"),
    ]
    held: list[str] = []
    real = collide.collisions

    def probe(
        repo: Path, run_id: str, branch: str, *, now: float | None = None
    ) -> list[str]:
        for lock in locks:
            fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(lock.name)
            finally:
                os.close(fd)
        return real(repo, run_id, branch, now=now)

    monkeypatch.setattr(collide, "collisions", probe)
    reply = hook.handle(
        "claude",
        "Stop",
        {
            "session_id": "w2",
            "cwd": str(tree_of(setup, "b")),
            "hook_event_name": "Stop",
            "prompt_id": "p1",
        },
        environ={"AGENT_RUNS_RUN_ID": setup.run},
        now=NOW + 2,
        runner=lambda _command: None,
    )
    assert reply == ""  # a collision never denies
    assert held == []
    found = entries(setup, "collision")
    assert len(found) == 2
    assert dict(found[1].fields) == {
        "branch": branch_b,
        "other": branch_a,
        "paths": ["src/core/a.py"],
    }
    assert collide.latest(ledger.read(setup.folder)) == {
        (branch_a, branch_b): ("src/core/a.py",),
        (branch_b, branch_a): ("src/core/a.py",),
    }


def test_collision_skipped_when_out_of_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    branch_a = work(setup, "a", {"src/core/a.py": "core from a\n"})
    _ = work(setup, "b", {"src/core/a.py": "core from b\n"})
    _claim(setup, "a", "w1")
    _claim(setup, "b", "w2")
    with gitrun.budget(0.0):
        assert collide.collisions(setup.repo, setup.run, branch_a, now=NOW) == []
    assert entries(setup, "collision") == []
    log = paths.events_file().read_text()
    assert "collision-skipped" in log


# ------------------------------------------------------- fix round 1 (review)


def _tip(setup: Setup) -> str:
    return git(setup.repo, "rev-parse", setup.integration)


def test_branch_moved_after_scope_check_merges_the_checked_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker committing between the scope check and the merge changes
    nothing that is merged: both use the one commit resolved first."""
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    checked = git(setup.repo, "rev-parse", f"run/{setup.run}/a")
    real = integrate_module._outside

    def then_sneak(
        ctx: integrate_module._Context, unit: units.Unit, commit: str
    ) -> list[str]:
        found = real(ctx, unit, commit)
        tree = tree_of(setup, "a")
        _ = (tree / "src/proofs/p.py").write_text("sneaked past the scope check\n")
        _ = git(tree, "commit", "-q", "-am", "out of scope")
        return found

    monkeypatch.setattr(integrate_module, "_outside", then_sneak)
    results = integrate(setup.repo, setup.run, [], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("a", "merged")]
    assert git(setup.repo, "rev-parse", f"run/{setup.run}/a") != checked
    tree = integrator_worktree(setup.repo, setup.run)
    assert (tree / "src/proofs/p.py").read_text() == "proofs\n"
    assert (tree / "src/core/a.py").read_text() == "core v2\n"
    merged = entries(setup, "merged")[0].fields
    assert merged["branch_commit"] == checked
    assert git(setup.repo, "rev-parse", f"{_tip(setup)}^2") == checked
    merging = entries(setup, "merging")[0].fields
    assert merging["branch_commit"] == checked


@pytest.mark.parametrize(
    ("script", "why"),
    [
        (
            "import subprocess; open('extra.txt', 'w').write('x'); "
            "subprocess.run(['git', 'add', 'extra.txt'], check=True); "
            "subprocess.run(['git', 'commit', '-qm', 'sneak'], check=True)",
            "HEAD moved past the merge commit",
        ),
        (
            "open('src/core/a.py', 'a').write('x'); open('junk.txt', 'w').write('x')",
            "the worktree is not clean",
        ),
    ],
)
def test_check_that_changes_the_worktree_is_backed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, why: str
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    base = _tip(setup)
    results = integrate(setup.repo, setup.run, [["python3", "-c", script]], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("a", "blocked")]
    assert why in results[0].reason
    assert _tip(setup) == base
    tree = integrator_worktree(setup.repo, setup.run)
    assert git(tree, "status", "--porcelain") == ""
    assert not (tree / "extra.txt").exists()
    assert not (tree / "junk.txt").exists()
    assert status_of(setup, "a") == "blocked"
    assert entries(setup, "merged") == []


def test_check_that_stages_a_tracked_change_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    base = _tip(setup)
    script = (
        "import subprocess; open('src/core/a.py', 'a').write('x'); "
        "subprocess.run(['git', 'add', 'src/core/a.py'], check=True)"
    )
    results = integrate(setup.repo, setup.run, [["python3", "-c", script]], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("a", "blocked")]
    assert "the worktree is not clean" in results[0].reason
    assert _tip(setup) == base


def test_check_leaving_untracked_build_output_merges_and_is_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    script = (
        "import os; os.makedirs('src/__pycache__'); "
        "open('src/__pycache__/x.pyc', 'w').write('x'); open('junk.txt', 'w').write('x')"
    )
    results = integrate(setup.repo, setup.run, [["python3", "-c", script]], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("a", "merged")]
    tree = integrator_worktree(setup.repo, setup.run)
    assert not (tree / "src/__pycache__").exists()
    assert not (tree / "junk.txt").exists()
    assert git(tree, "status", "--porcelain") == ""


def test_untracked_files_do_not_stop_the_next_merge_or_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")

    def stop(_command: object, _cwd: object, _repo: object) -> tuple[int, str]:
        raise _Interrupted

    with monkeypatch.context() as patched:
        patched.setattr(integrate_module, "_run_check", stop)
        with pytest.raises(_Interrupted):
            _ = integrate(setup.repo, setup.run, [], now=NOW)
    tree = integrator_worktree(setup.repo, setup.run)
    _ = (tree / "stray.txt").write_text("untracked\n")
    results = integrate(setup.repo, setup.run, [], now=NOW + 1)
    assert [(r.unit, r.outcome) for r in results] == [("a", "merged")]


def test_failing_check_leaving_untracked_files_is_reset_and_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _ = work(setup, "b", {"src/proofs/p.py": "proofs v2\n"})
    finish(setup, "a")
    base = _tip(setup)
    leaves = ["python3", "-c", "open('junk.txt', 'w').write('x'); raise SystemExit(1)"]
    results = integrate(setup.repo, setup.run, [leaves], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("a", "blocked")]
    assert _tip(setup) == base
    tree = integrator_worktree(setup.repo, setup.run)
    assert git(tree, "status", "--porcelain") == ""
    assert status_of(setup, "a") == "blocked"
    # The next run is not refused: the worktree is clean again.
    finish(setup, "b")
    again = integrate(setup.repo, setup.run, [], now=NOW + 1)
    assert [(r.unit, r.outcome) for r in again] == [("b", "merged")]


class _Interrupted(Exception):
    pass


def test_interrupted_merge_is_backed_out_by_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    base = _tip(setup)

    def stop(_command: object, _cwd: object, _repo: object) -> tuple[int, str]:
        raise _Interrupted

    with monkeypatch.context() as patched:
        patched.setattr(integrate_module, "_run_check", stop)
        with pytest.raises(_Interrupted):
            _ = integrate(setup.repo, setup.run, [], now=NOW)
    assert _tip(setup) != base  # the merge was made and never checked
    assert len(entries(setup, "merging")) == 1
    # A killed integrate is no fault of the unit: the next run backs the
    # unchecked merge out, keeps the unit done and merges it again.
    results = integrate(setup.repo, setup.run, [], now=NOW + 1)
    assert [(r.unit, r.outcome) for r in results] == [("a", "merged")]
    interrupted = entries(setup, "interrupted")
    assert [e.fields["unit"] for e in interrupted] == ["a"]
    assert interrupted[0].fields["reset_to"] == base
    assert entries(setup, "blocked") == []
    assert status_of(setup, "a") == "done"
    # Merged again and checked this time; the same second may give the
    # same commit id as the unchecked merge.
    assert entries(setup, "merged")[-1].fields["commit"] == _tip(setup)
    assert git(setup.repo, "rev-parse", f"{setup.integration}^1") == base
    assert "merge-interrupted" in paths.events_file().read_text()
    # Resolved: a third run does not back anything out again.
    assert integrate(setup.repo, setup.run, [], now=NOW + 2) == []


# ------------------------------------------------- who may be the integrator


def test_second_integrator_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "i1")
    assert cli.main(["integrate", "--check", "true"], now=NOW) == 0
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "i2")
    _ = capsys.readouterr()
    assert cli.main(["integrate", "--check", "true"], now=NOW + 1) == 1
    assert "already has integrator session i1" in capsys.readouterr().err
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session == "i1"
    assert entries(setup, "merged") == []  # a refused session merges nothing


def test_former_claim_holder_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    _claim(setup, "a", "w1")
    assert claims.release(setup.repo, setup.run, "a", "w1", NOW + 1)
    finish(setup, "a")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "w1")
    _ = capsys.readouterr()
    assert cli.main(["integrate", "--check", "true"], now=NOW + 2) == 1
    assert "held a claim on unit a" in capsys.readouterr().err
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session is None
    assert entries(setup, "merged") == []


def test_integrator_reset_only_from_a_plain_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "i1")
    assert cli.main(["integrate", "--check", "true"], now=NOW) == 0
    assert cli.main(["integrator", "reset", setup.run]) == 1
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert cli.main(["integrator", "reset", setup.run]) == 1  # AGENT_RUNS_RUN_ID
    monkeypatch.delenv("AGENT_RUNS_RUN_ID")
    for key in ("CODEX_THREAD_ID", "AGENT_RUNS_UNIT"):
        monkeypatch.setenv(key, "x")
        assert cli.main(["integrator", "reset", setup.run]) == 1
        monkeypatch.delenv(key)
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session == "i1"
    assert cli.main(["integrator", "reset", setup.run]) == 0
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session is None


# --------------------------------------------- R12 through the hook (Grok)

FIXTURES = Path(__file__).parent / "fixtures"


def _grok(name: str, setup: Setup, command: str, output: str, at: float) -> str:
    data = json.loads((FIXTURES / name).read_text())
    payload: dict[str, object] = data["payload"]
    payload["cwd"] = str(setup.repo)
    for key in ("tool_input", "toolInput"):
        payload[key] = {"command": command}
    for key in ("tool_response", "toolResult"):
        if key in payload:
            response = cast("dict[str, object]", payload[key])
            response["output_for_prompt"] = output
            response["exit_code"] = 0
    return hook.handle(
        "grok",
        str(data["event"]),
        payload,
        environ={"AGENT_RUNS_RUN_ID": setup.run},
        now=at,
        runner=lambda _command: None,
    )


def _grok_integrates(setup: Setup, at: float) -> str:
    data = json.loads((FIXTURES / "grok-pre-shell.json").read_text())
    session = resolve_session(str(data["payload"]["sessionId"]))
    command = "agent-ops integrate --check true"
    _ = _grok("grok-pre-shell.json", setup, command, "", at)
    printed = (
        f"exit: 0\nRun {setup.run}: Nothing to merge.\n"
        f"{integrate_module.integrator_line(setup.run, None)}\n"
    )
    _ = _grok("grok-post-shell-failed.json", setup, command, printed, at + 1)
    return session


def test_grok_integrator_recorded_by_the_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    session = _grok_integrates(setup, NOW + 10)
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session == session


def test_grok_former_claim_holder_not_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    data = json.loads((FIXTURES / "grok-pre-shell.json").read_text())
    session = resolve_session(str(data["payload"]["sessionId"]))
    ledger.append(setup.folder, "claim", NOW, unit="a", holder=session)
    _ = _grok_integrates(setup, NOW + 10)
    run = load_run(setup.run)
    assert run is not None
    assert run.integrator_session is None
    assert "integrator-refused" in paths.events_file().read_text()


def test_check_that_switches_branch_is_recovered_only_on_the_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check leaves the worktree on another branch: that run stops, the
    next refuses and keeps the merge unresolved, and once the owner checks
    the integration branch back out, the next run backs the merge out."""
    setup = make_run(tmp_path, monkeypatch)
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    base = _tip(setup)
    # Onto a commit that is neither the merge nor the previous tip.
    switch = ["git", "checkout", "-q", "-b", "elsewhere", "HEAD^2"]
    with pytest.raises(IntegrateError, match="HEAD"):
        _ = integrate(setup.repo, setup.run, [switch], now=NOW)
    merge = _tip(setup)
    assert merge != base  # the unchecked merge is still on the branch
    with pytest.raises(IntegrateError, match="HEAD"):
        _ = integrate(setup.repo, setup.run, [], now=NOW + 1)
    assert integrate_module.unresolved_merges(ledger.read(setup.folder))
    assert entries(setup, "blocked") == []
    assert _tip(setup) == merge
    assert status_of(setup, "a") == "done"
    tree = integrator_worktree(setup.repo, setup.run)
    _ = git(tree, "checkout", "-q", setup.integration)  # the owner's fix
    results = integrate(setup.repo, setup.run, [], now=NOW + 2)
    assert [(r.unit, r.outcome) for r in results] == [("a", "blocked")]
    assert "reset to" in results[0].reason
    assert _tip(setup) == base
    assert integrate_module.unresolved_merges(ledger.read(setup.folder)) == []
    assert status_of(setup, "a") == "blocked"


def test_integration_bases_on_checked_out_master(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, branch="master")
    master_sha = git(setup.repo, "rev-parse", "refs/heads/master")
    assert ensure_integration(setup.repo, setup.run, GIT).base == master_sha
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    finish(setup, "a")
    results = integrate(setup.repo, setup.run, [], now=NOW)
    assert [r.outcome for r in results] == ["merged"]
    assert git(setup.repo, "rev-parse", "refs/heads/master") == master_sha
    assert git(setup.repo, "branch", "--list", "main") == ""


@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_integrate_verifies_unit_tip_receipt_without_storing_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    branch = work(setup, "a", {"src/core/a.py": "core v2\n"})
    base, tip = (
        git(setup.repo, "rev-parse", setup.integration),
        git(setup.repo, "rev-parse", branch),
    )
    _ = work(setup, "c", {"src/reports/r.py": "reports v2\n"})
    for unit in ("a", "c"):
        finish(setup, unit)
    cfg = tmp_path / "xdg-cfg/agent-ops/config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text(f'[receipts]\nmode = "{mode}"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.parent.parent))
    verifier = receipt_verifier(tmp_path, monkeypatch)
    log = verifier(1, "echo missing: core receipt")
    first = integrate(setup.repo, setup.run, [], now=NOW)
    assert f"verify --repo {setup.repo} --sha {tip} --base {base}" in log.read_text(
        "utf-8"
    )
    assert merge_holds.load_holds() == []
    if mode == "observe":
        assert [r.outcome for r in first] == ["merged", "merged"]
        assert (
            "warning: receipt-missing: missing: core receipt" in capsys.readouterr().err
        )
        return
    assert [(r.unit, r.outcome) for r in first] == [("a", "waiting"), ("c", "waiting")]
    assert (first[0].reason, status_of(setup, "a")) == (
        "receipt-missing: missing: core receipt",
        "done",
    )
    _ = verifier(0, "")
    assert [r.outcome for r in integrate(setup.repo, setup.run, [], now=NOW + 1)] == [
        "merged",
        "merged",
    ]
    assert merge_holds.load_holds() == []


def test_scope_publication_recovers_after_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from argparse import Namespace

    from agent_ops import (
        decision_records,
        divisions,
        divisions_match,
        handoff_identity,
        scope_admission,
        unit_scope,
    )
    from agent_ops import (
        scope_publish as publisher,
    )
    from agent_ops.jsontypes import JsonObject

    setup = make_run(tmp_path, monkeypatch)
    with locked_run(setup.run) as run:
        assert run
        run.status = "paused"
    approval = units.load_approval(setup.run)
    assert approval
    files = {
        "a": ["src/core/a.py"],
        "b": ["src/proofs/p.py"],
        "c": ["src/reports/r.py"],
        "d": ["tests/test_dee.py"],
    }
    request = tmp_path / "map.json"
    binding = {
        "repo": str(setup.repo),
        "run": setup.run,
        "plan_sha": approval.plan_sha,
        "units": files,
    }
    _ = request.write_text(
        json.dumps({"binding": binding, "configs": {}, "create": files["d"]})
    )
    args = Namespace(run=setup.run, request=request, stage="preview")
    revision = publisher.execute(args)["revision"]
    args.expected = revision
    monkeypatch.setattr(divisions, "load_divisions", dict)
    monkeypatch.setattr(
        divisions_match, "resolve_division", lambda *_: divisions.Division("homelab")
    )
    monkeypatch.setattr(handoff_identity, "is_live_leader", lambda _: True)
    monkeypatch.setattr(divisions, "require_orchestrator", lambda _: None)
    stamp = JsonObject(
        {
            "class": "dependency-or-check-change",
            "by": publisher.OPS,
            "tier": "lead",
            "evidence": f"unit-scope ops {revision}",
            "evidence_source": "internal",
        }
    )
    monkeypatch.setattr(
        decision_records,
        "list_decisions",
        lambda: [
            JsonObject(id="ops", division=publisher.OPS, cleared=1, approval=stamp)
        ],
    )
    monkeypatch.setattr(
        briefs,
        "find_info_brief",
        lambda key, actor: briefs.Brief(
            key, actor, "approval", f"unit-scope {key} {revision}", "info", NOW
        ),
    )
    for stage in ("ops", "staff", "owner"):
        args.evidence = args.stage = stage
        _ = publisher.execute(args)
        assert not unit_scope.ready(setup.repo, setup.run)
    args.stage = "publish"
    root = paths.run_dir(setup.run)
    original = scope_admission.save

    def crash(path: Path, data: bytes) -> None:
        original(path, data)
        if path.name == claims.UNIT_FILE_SCOPE:
            raise InterruptedError

    with monkeypatch.context() as fail:
        fail.setattr(scope_admission, "save", crash)
        with pytest.raises(InterruptedError):
            _ = publisher.execute(args)
    assert not unit_scope.ready(setup.repo, setup.run)
    pending = unit_scope.record(root / unit_scope.ADMISSION)
    assert pending
    receipt = publisher.execute(args)
    assert receipt["transaction"] == pending["transaction"]
    assert publisher.execute(args) == receipt
    assert unit_scope.ready(setup.repo, setup.run)
    (root / claims.UNIT_FILE_SCOPE).unlink()
    assert not unit_scope.ready(setup.repo, setup.run)
