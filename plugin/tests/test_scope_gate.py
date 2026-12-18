"""Tests for PreToolUse write/shell scope gates and protected verification inputs."""

from __future__ import annotations

import fcntl
import os
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _claims_helpers import (
    GROWTH,
    NOW,
    SCOPE_B,
    Setup,
    events,
    git,
    head,
    isolate_claims_state,
    make_run,
    plan_with_config_writes,
    reason,
    send,
    shell,
    worktree,
    write,
)
from _claims_helpers import (
    shell_runner as _shell_runner,
)
from agent_ops import claims, gitrun, hook, ledger, modules, paths, scope_gate, units
from agent_ops.runs import locked_run

if TYPE_CHECKING:
    from collections.abc import Mapping


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return isolate_claims_state(tmp_path, monkeypatch)


# --------------------------------------------------------------- the scope


def test_write_outside_modules_denied_tests_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")

    def attempt(target: Path, at: float) -> str:
        return write(setup, tree, "w1", target, at=at, unit="b")

    assert attempt(tree / "src/proofs/new/x.py", NOW + 1) == ""
    assert reason(attempt(tree / "src/core/a.py", NOW + 2)) == SCOPE_B
    assert attempt(tree / "tests/test_proofs.py", NOW + 3) == ""
    assert attempt(tree / "tests/proofs/test_x.py", NOW + 4) == ""
    assert reason(attempt(tree / "tests/test_core.py", NOW + 5)) == SCOPE_B
    assert attempt(tree / ".superpowers/notes.md", NOW + 6) == ""
    assert attempt(tmp_path / "scratch" / "notes.txt", NOW + 7) == ""
    # Another worktree of the same repo is outside the unit too.
    assert reason(attempt(setup.repo / "src/proofs/p.py", NOW + 8)) == SCOPE_B
    patch = send(
        setup,
        "PreToolUse",
        tree,
        "w1",
        at=NOW + 9,
        unit="b",
        tool="Edit",
        tool_input={
            "file_path": "src/reports/r.py",
            "old_string": "",
            "new_string": "x",
        },
    )
    assert reason(patch) == SCOPE_B


def test_write_registered_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    growth = GROWTH.replace(
        '["src/proofs/**"]', '[]\ntests = ["tests/case.py", "tests/other.py"]'
    ).replace('name = "core"', 'name = "core"\ntests = ["tests/other.py"]')
    setup = make_run(tmp_path, monkeypatch, growth=growth)
    tree = worktree(setup, "b")
    assert write(setup, tree, "w1", tree / "tests/case.py", at=NOW, unit="b") == ""
    assert reason(write(setup, tree, "w1", tree / "tests/other.py", at=NOW)) == SCOPE_B


def test_integrator_paths_only_integrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(
        tmp_path, monkeypatch, plan=plan_with_config_writes(integrator="pyproject.toml")
    )
    found = modules.load_modules(setup.repo)
    approved = units.load_units(setup.repo, setup.run)
    assert approved is not None
    unit_b = next(u for u in approved.units if u.id == "b")
    shared = ["pyproject.toml"]
    assert not claims.in_scope("pyproject.toml", unit_b, found, shared, False)
    assert claims.in_scope("pyproject.toml", unit_b, found, shared, True)
    assert claims.in_scope("src/proofs/p.py", unit_b, found, shared, False)
    assert not claims.in_scope("src/core/a.py", unit_b, found, shared, True)

    tree = worktree(setup, "b")
    worker = write(setup, tree, "w1", tree / "pyproject.toml", at=NOW + 1, unit="b")
    assert "protected configuration" in reason(worker)
    main = setup.repo / "pyproject.toml"
    text = reason(write(setup, setup.repo, "integ", main, at=NOW + 2))
    assert "protected configuration" in text
    assert write(setup, setup.repo, "integ", setup.repo / "src/x.py", at=NOW + 3) == ""
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"
    assert write(setup, setup.repo, "integ", main, at=NOW + 4) == ""


@pytest.mark.parametrize(
    ("guard", "target"),
    [
        (None, "src/proofs/ruff.toml"),
        ('protected = ["src/proofs/*.txt"]', "src/proofs/guarded.txt"),
        ("protected = []", "src/proofs/ruff.toml"),
    ],
)
def test_protected_write_requires_exact_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guard: str | None, target: str
) -> None:
    setup = make_run(tmp_path, monkeypatch, guard=guard)
    tree = worktree(setup, "b")
    denied = reason(write(setup, tree, "w1", tree / target, at=NOW + 1, unit="b"))
    assert "protected configuration" in denied
    assert target in denied


def test_protected_configuration_exact_unit_grant_allows_only_that_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(
        tmp_path,
        monkeypatch,
        plan=plan_with_config_writes(unit_b="src/proofs/ruff.toml, src/core/ruff.toml"),
    )
    tree = worktree(setup, "b")

    assert (
        write(
            setup,
            tree,
            "w1",
            tree / "src/proofs/ruff.toml",
            at=NOW + 1,
            unit="b",
        )
        == ""
    )
    for target in (tree / "src/core/ruff.toml", setup.repo / "src/proofs/ruff.toml"):
        command = shlex.join(["touch", str(target)])
        assert reason(shell(setup, "PreToolUse", tree, "w1", command, at=NOW + 2))
    denied = reason(
        write(setup, tree, "w1", tree / "pyproject.toml", at=NOW + 2, unit="b")
    )
    assert "protected configuration" in denied


def test_protected_configuration_integrator_needs_its_exact_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"

    denied = reason(
        write(
            setup,
            setup.repo,
            "integ",
            setup.repo / "pyproject.toml",
            at=NOW + 1,
        )
    )

    assert "protected configuration" in denied


def test_protected_configuration_shell_path_denied_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    target = tree / "src/proofs/ruff.toml"
    command = "printf changed > src/proofs/ruff.toml"

    denied = reason(
        shell(setup, "PreToolUse", tree, "w1", command, at=NOW + 1, unit="b")
    )

    assert "protected configuration" in denied
    assert target.read_text() == "[lint]\n"


@pytest.mark.parametrize("stem", ["ruff", ".ruff"])
def test_hidden_shell_configuration_write_is_caught_by_git_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stem: str
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)

    command = f'folder=src/proofs; stem={stem}; printf changed > "$folder/$stem.toml"'
    assert run_shell(command, NOW + 2) == ""

    denied = reason(write(setup, tree, "w1", inside, at=NOW + 4))
    assert f"src/proofs/{stem}.toml" in denied
    if stem == ".ruff":
        assert run_shell("git clean -f -- src/proofs/.ruff.toml", NOW + 5) == ""
        assert write(setup, tree, "w1", inside, at=NOW + 7) == ""


def test_integrator_restores_a_hidden_protected_configuration_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"

    run_shell = _shell_runner(setup, setup.repo, session="integ")
    hidden = "printf changed > \"$(find . -name 'pyproject*')\""
    assert run_shell(hidden, NOW + 1) == ""
    denied = reason(
        write(setup, setup.repo, "integ", setup.repo / "src/x.py", at=NOW + 3)
    )
    assert "pyproject.toml" in denied
    assert run_shell("git checkout HEAD -- pyproject.toml", NOW + 4) == ""
    assert write(setup, setup.repo, "integ", setup.repo / "src/x.py", at=NOW + 6) == ""


def test_claimed_worker_restores_hook_dirtied_protected_config_to_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pre-commit rewrite of a protected file must come back to HEAD.

    The claim base is a commit id, and the hook path is often absent from
    session.out_of_scope when the worker first tries to put it back. HEAD is
    the recorded tree, so this restore cannot apply an agent edit.
    """
    setup = make_run(tmp_path, monkeypatch)
    pinned = setup.repo / ".pre-commit-config.yaml"
    pinned.write_text("repos: []\n")
    _ = git(setup.repo, "add", ".pre-commit-config.yaml")
    _ = git(setup.repo, "commit", "-q", "-m", "pins")
    tree = worktree(setup, "b")
    common = Path(git(tree, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = (tree / common).resolve()
    hook_path = common / "hooks" / "pre-commit"
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    _ = hook_path.write_text(
        "#!/bin/sh\nprintf 'repos: [hook]\\n' > .pre-commit-config.yaml\n"
    )
    hook_path.chmod(0o755)
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    inside.write_text("proof\n")
    assert run_shell("git add src/proofs/n.py && git commit -qm wip", NOW + 2) == ""
    assert (tree / ".pre-commit-config.yaml").read_text() == "repos: [hook]\n"
    edit = "printf agent > .pre-commit-config.yaml"
    assert "protected configuration" in reason(
        shell(setup, "PreToolUse", tree, "w1", edit, at=NOW + 4)
    )
    other = "git checkout other -- .pre-commit-config.yaml"
    assert "protected configuration" in reason(
        shell(setup, "PreToolUse", tree, "w1", other, at=NOW + 5)
    )
    short = "git checkout -- .pre-commit-config.yaml"
    assert "git checkout HEAD" in reason(
        shell(setup, "PreToolUse", tree, "w1", short, at=NOW + 6)
    )
    formed = "git restore --source=HEAD --staged --worktree -- .pre-commit-config.yaml"
    assert shell(setup, "PreToolUse", tree, "w1", formed, at=NOW + 6.5) == ""
    assert run_shell("git checkout HEAD -- .pre-commit-config.yaml", NOW + 7) == ""
    assert (tree / ".pre-commit-config.yaml").read_text() == "repos: []\n"
    assert write(setup, tree, "w1", inside, at=NOW + 9) == ""


def test_head_restore_denied_when_protected_blob_differs_from_claim_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    pinned = setup.repo / ".pre-commit-config.yaml"
    pinned.write_text("repos: []\n")
    _ = git(setup.repo, "add", ".pre-commit-config.yaml")
    _ = git(setup.repo, "commit", "-q", "-m", "pins")
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    base = head(tree)
    _ = (tree / ".pre-commit-config.yaml").write_text("repos: [other]\n")
    _ = git(tree, "add", ".pre-commit-config.yaml")
    _ = git(tree, "commit", "-q", "-m", "retarget")
    run_shell = _shell_runner(setup, tree)
    assert run_shell("true", NOW + 2) == ""
    denied = reason(
        shell(
            setup,
            "PreToolUse",
            tree,
            "w1",
            "git checkout HEAD -- .pre-commit-config.yaml",
            at=NOW + 4,
        )
    )
    assert "protected configuration" in denied
    assert run_shell(f"git checkout {base} -- .pre-commit-config.yaml", NOW + 5) == ""
    assert (tree / ".pre-commit-config.yaml").read_text() == "repos: []\n"
    assert write(setup, tree, "w1", inside, at=NOW + 7) == ""


def test_head_restore_rejects_directory_and_ignores_diff_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch, guard='protected = [".github/**"]')
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    workflow = tree / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    _ = workflow.write_text("name: ci\n")
    _ = git(tree, "add", ".github/workflows/ci.yml")
    _ = git(tree, "commit", "-q", "-m", "workflow")
    _ = git(tree, "config", "alias.diff", "!true")
    denied = reason(
        shell(
            setup,
            "PreToolUse",
            tree,
            "w1",
            "git checkout HEAD -- .github/workflows",
            at=NOW + 3,
        )
    )
    assert "protected configuration" in denied
    assert ".github/workflows" in denied


def test_bash_redirect_out_of_scope_denied_next_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    base = head(tree)
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""

    run_shell = _shell_runner(setup, tree)
    command = (
        "echo changed > src/core/a.py && mkdir -p src/reports .superpowers && "
        "cp src/core/a.py src/reports/r.py && git add src/reports/r.py && "
        "echo ok > src/proofs/ok.py && echo note > .superpowers/n.md"
    )
    assert run_shell(command, NOW + 2) == ""
    text = reason(write(setup, tree, "w1", inside, at=NOW + 5))
    assert "src/core/a.py" in text
    assert "src/reports/r.py" in text
    assert "src/proofs/ok.py" not in text
    assert f"git checkout {base} -- <path>" in text
    assert events("out-of-scope")
    # Reads and restoring commands still run while the deny holds.
    assert run_shell("git checkout -- src/core/a.py", NOW + 6) == ""
    assert "src/reports/r.py" in reason(write(setup, tree, "w1", inside, at=NOW + 7))
    assert run_shell("git rm --cached -q src/reports/r.py", NOW + 8) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 9) == ""

    # A committed change outside the unit is caught through the branch base.
    assert run_shell("echo again > src/core/a.py", NOW + 10) == ""
    _ = git(tree, "commit", "-qam", "wip")
    assert run_shell("git status", NOW + 11) == ""
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 12))
    assert run_shell(f"git checkout {base} -- src/core/a.py", NOW + 13) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 14) == ""


def test_untracked_out_of_scope_file_does_not_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    command = "mkdir -p .docgraph && echo sha > .docgraph/session-start-sha"
    assert run_shell(command, NOW + 2) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 4) == ""
    assert not events("out-of-scope")


def test_staging_an_out_of_scope_file_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    assert run_shell("echo x > src/other.py", NOW + 2) == ""
    assert write(setup, tree, "w1", inside, at=NOW + 3) == ""
    assert run_shell("git add src/other.py", NOW + 4) == ""
    text = reason(write(setup, tree, "w1", inside, at=NOW + 6))
    assert "src/other.py" in text
    assert "git rm --cached" in text
    assert "git restore --staged --worktree" in text
    assert "rm <path>" not in text


def test_committing_an_out_of_scope_file_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    command = "echo x > src/other.py && git add src/other.py && git commit -qm wip"
    assert run_shell(command, NOW + 2) == ""
    assert "src/other.py" in reason(write(setup, tree, "w1", inside, at=NOW + 4))


def test_scope_unavailable_allows_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    # Broken after units init checked the module names.
    _ = (setup.repo / "agent-practice-sprawl.toml").write_text(
        "[[module]]\nname = 'x'\n"
    )
    tree = worktree(setup, "b")
    assert write(setup, tree, "w1", tree / "src/core/a.py", at=NOW + 1, unit="b") == ""
    found = events("scope-unavailable")
    assert found
    assert "budget_lines" in str(found[0]["reason"])
    # Shared files still belong to the integrator.
    assert reason(write(setup, tree, "w1", tree / "pyproject.toml", at=NOW + 2))


def _leave_out_of_scope(setup: Setup, tree: Path) -> Path:
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    _ = (tree / "src/core/a.py").write_text("changed\n")
    command = "echo changed > src/core/a.py"
    assert shell(setup, "PostToolUse", tree, "w1", command, at=NOW + 2) == ""
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 3))
    return inside


def test_git_failure_does_not_lift_the_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = _leave_out_of_scope(setup, tree)
    real = claims.changed_paths
    monkeypatch.setattr(claims, "changed_paths", lambda _tree, _base: None)
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 4))
    assert shell(setup, "PostToolUse", tree, "w1", "true", at=NOW + 5) == ""
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 6))
    assert events("scope-git-failed")
    monkeypatch.setattr(claims, "changed_paths", real)
    _ = git(tree, "checkout", "--", "src/core/a.py")
    assert write(setup, tree, "w1", inside, at=NOW + 7) == ""


def test_git_runs_outside_the_session_and_run_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    _ = _leave_out_of_scope(setup, tree)
    locks = [
        paths.run_dir(setup.run) / "run.json.lock",
        paths.session_file("w1").with_name("w1.json.lock"),
    ]
    held: list[str] = []
    calls: list[str] = []
    real = claims.changed_paths

    def probe(worktree_path: str, base: str) -> list[str] | None:
        calls.append(worktree_path)
        for lock in locks:
            fd = os.open(lock, os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(lock.name)
            finally:
                os.close(fd)
        return real(worktree_path, base)

    monkeypatch.setattr(claims, "changed_paths", probe)
    assert reason(write(setup, tree, "w1", tree / "src/proofs/n.py", at=NOW + 4))
    assert shell(setup, "PostToolUse", tree, "w1", "true", at=NOW + 5) == ""
    assert len(calls) == 2
    assert held == []


def test_git_budget_is_shared_and_bounded(tmp_path: Path) -> None:
    assert gitrun.run_git(str(tmp_path), "--version") is not None
    with gitrun.budget(0.0):
        assert gitrun.run_git(str(tmp_path), "--version") is None
    assert gitrun.run_git(str(tmp_path), "--version") is not None


# ------------------------------------------------------- fix round 2 (review)


def test_stale_prefetch_keeps_a_newer_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Call A prefetches a clean tree; before A takes the session lock,
    another call of the same session leaves a path out of scope. A's stale
    answer must not wipe that deny."""
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    real = scope_gate.prefetch
    nested: list[str] = []

    def stale(
        call: hook.HookInput, session_id: str, environ: Mapping[str, str], now: float
    ) -> object:
        fetched = real(call, session_id, environ, now)
        if not nested and call.name == "PostToolUse":
            nested.append(session_id)
            _ = (tree / "src/core/a.py").write_text("changed\n")
            command = "echo changed > src/core/a.py"
            assert shell(setup, "PostToolUse", tree, "w1", command, at=NOW + 3) == ""
        return fetched

    monkeypatch.setattr(scope_gate, "prefetch", stale)
    assert shell(setup, "PostToolUse", tree, "w1", "true", at=NOW + 2) == ""
    assert nested == ["w1"]
    assert "src/core/a.py" in reason(write(setup, tree, "w1", inside, at=NOW + 4))


def test_integrator_may_write_in_a_held_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    target = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", target, at=NOW + 1, unit="b") == ""
    assert "worktree of unit b" in reason(
        write(setup, setup.repo, "integ", target, at=NOW + 2)
    )
    with locked_run(setup.run) as run:
        assert run is not None
        run.integrator_session = "integ"
    assert write(setup, setup.repo, "integ", target, at=NOW + 3) == ""
    assert "worktree of unit b" in reason(
        write(setup, setup.repo, "w3", target, at=NOW + 4)
    )


# --------------------------------------------------- blocked units come back


def test_holder_told_once_that_its_unit_was_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    assert units.set_status(setup.repo, setup.run, "b", "blocked")
    failed = "check failed with exit 1: pytest"
    ledger.append(
        setup.folder, ledger.BLOCKED, NOW + 2, unit="b", reason="check", text=failed
    )
    text = reason(write(setup, tree, "w1", inside, at=NOW + 3))
    assert "blocked" in text
    assert failed in text
    assert "agent-ops units unblock b" in text
    assert write(setup, tree, "w1", inside, at=NOW + 4) == ""  # told once
    conflict = "the merge failed (conflict in src/proofs/n.py)"
    ledger.append(
        setup.folder,
        ledger.BLOCKED,
        NOW + 5,
        unit="b",
        reason="conflict",
        text=conflict,
    )
    assert conflict in reason(write(setup, tree, "w1", inside, at=NOW + 6))
    assert write(setup, tree, "w1", inside, at=NOW + 7) == ""
