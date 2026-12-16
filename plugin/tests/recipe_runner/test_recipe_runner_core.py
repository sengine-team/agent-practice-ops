"""Exercise recipe validation and outcomes with in-memory Git observations."""

from __future__ import annotations

import pytest
from agent_ops.recipe_runner.core import (
    Escalation,
    GateBrief,
    Recipe,
    check_checkout,
    format_result,
)

SHA = "a" * 40
REPO = "/work/repo"
LOG_PATH = "/state/recipes/output.log"


@pytest.mark.parametrize("target", ["test-install", "install", "ci", "check"])
def test_just_allowlist(target: str) -> None:
    argv = ("just", target)
    assert Recipe(REPO, SHA, argv).execution_argv() == argv


@pytest.mark.parametrize("ref", ["release/stable", "refs/heads/release/stable"])
def test_push_pins_commit_to_one_destination_branch(ref: str) -> None:
    recipe = Recipe(REPO, SHA, ("git", "push", "origin", ref))
    assert recipe.execution_argv() == (
        "git",
        "-c",
        "remote.origin.mirror=false",
        "push",
        "--no-follow-tags",
        "--recurse-submodules=no",
        "--",
        "origin",
        f"{SHA}:refs/heads/release/stable",
    )


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("sh", "-c", "just ci"),
        ("just ci",),
        ("just", "build"),
        ("just", "ci", "install"),
        ("just", "install", "--prefix=/somewhere"),
        ("git", "push"),
        ("git", "push", "--force", "origin", "master"),
        ("git", "push", "-f", "master"),
        ("git", "push", "origin", "+master"),
        ("git", "push", "origin", ":master"),
        ("git", "push", "origin", "master:other"),
        ("git", "push", "origin", "master", "other"),
        ("git", "push", "ssh://elsewhere/other", "master"),
        ("git", "push", "origin", "refs/tags/release"),
        ("git", "push", "origin", "master~1"),
        ("git", "push", "origin", "topic/../master"),
        ("git", "push", "origin", "topic/a.lock"),
    ],
)
def test_rejects_commands_outside_allowlist(argv: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match=r"recipe|push"):
        Recipe(REPO, SHA, argv)


@pytest.mark.parametrize("sha", ["HEAD", SHA[:12], "z" * 40, "0" * 40])
def test_requires_full_commit_id(sha: str) -> None:
    with pytest.raises(ValueError, match="full Git commit ID"):
        Recipe(REPO, sha, ("just", "ci"))


def test_requires_absolute_checkout_path() -> None:
    with pytest.raises(ValueError, match="absolute local path"):
        Recipe("relative/repo", SHA, ("just", "ci"))


@pytest.mark.parametrize("sha", [SHA, "A" * 64])
def test_exact_clean_checkout_passes(sha: str) -> None:
    recipe = Recipe(REPO, sha, ("just", "ci"))
    assert (
        check_checkout(
            recipe, head_sha=f"{sha.lower()}\n", porcelain="", log_path=LOG_PATH
        )
        is None
    )


@pytest.mark.parametrize("head", ["b" * 40, SHA[:12], ""])
def test_refuses_head_drift(head: str) -> None:
    recipe = Recipe(REPO, SHA, ("just", "ci"))
    assert check_checkout(
        recipe, head_sha=head, porcelain="", log_path=LOG_PATH
    ) == Escalation(
        "sha-drift",
        recipe,
        f"Expected HEAD {SHA}. Observed {head or 'unavailable'}.",
        LOG_PATH,
    )


@pytest.mark.parametrize(
    "porcelain", ["M  staged\n", " M modified\n", "?? untracked\n"]
)
def test_refuses_dirty_checkout(porcelain: str) -> None:
    recipe = Recipe(REPO, SHA, ("just", "ci"))
    assert check_checkout(
        recipe, head_sha=SHA, porcelain=porcelain, log_path=LOG_PATH
    ) == Escalation(
        "dirty-tree", recipe, "The checkout has uncommitted changes.", LOG_PATH
    )


def test_only_exit_zero_produces_gate_pass() -> None:
    recipe = Recipe(REPO, SHA, ("just", "ci"))
    assert format_result(recipe, exit_code=0, log_path=LOG_PATH) == GateBrief(
        "gate: pass just ci", f"Exit 0 at {SHA}. Log: {LOG_PATH}", "info"
    )


@pytest.mark.parametrize("exit_code", [1, -15])
def test_nonzero_exit_escalates_with_log(exit_code: int) -> None:
    recipe = Recipe(REPO, SHA, ("just", "ci"))
    assert format_result(recipe, exit_code=exit_code, log_path=LOG_PATH) == Escalation(
        "nonzero-exit", recipe, f"just ci exited with status {exit_code}.", LOG_PATH
    )


def test_timeout_escalates_with_log() -> None:
    recipe = Recipe(REPO, SHA, ("just", "ci"))
    assert format_result(recipe, exit_code=None, log_path=LOG_PATH) == Escalation(
        "timeout", recipe, "just ci timed out.", LOG_PATH
    )


@pytest.mark.parametrize("log_path", ["", "relative.log", "/state/\0bad.log"])
def test_requires_absolute_log_path(log_path: str) -> None:
    recipe = Recipe(REPO, SHA, ("just", "ci"))
    with pytest.raises(ValueError, match="log_path must be an absolute local path"):
        check_checkout(recipe, head_sha="", porcelain="", log_path=log_path)
    with pytest.raises(ValueError, match="log_path must be an absolute local path"):
        format_result(recipe, exit_code=0, log_path=log_path)
