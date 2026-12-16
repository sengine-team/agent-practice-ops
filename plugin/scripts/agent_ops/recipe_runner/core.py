"""Pure rules for running a recipe after its authorization has been verified."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePath
from shlex import join
from typing import Literal

_JUST_RECIPES = frozenset(
    {("just", "test-install"), ("just", "install"), ("just", "ci"), ("just", "check")}
)
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.ASCII | re.IGNORECASE)
_REMOTE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_BRANCH = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*")


def _check_absolute_path(path: str, field: str) -> None:
    if "\0" in path or not PurePath(path).is_absolute():
        raise ValueError(f"{field} must be an absolute local path")


def _branch_name(ref: str) -> str:
    return ref.removeprefix("refs/heads/")


def _check_push(argv: tuple[str, ...]) -> None:
    if len(argv) != 4 or argv[:2] != ("git", "push"):
        raise ValueError("recipe must match an allowlisted command")
    remote, ref = argv[2:]
    branch = _branch_name(ref)
    if not _REMOTE.fullmatch(remote):
        raise ValueError("push requires a named remote")
    if (
        not _BRANCH.fullmatch(branch)
        or branch == "HEAD"
        or branch.startswith("refs/")
        or ".." in branch
        or branch.endswith(".")
        or any(
            not part or part.startswith(".") or part.endswith(".lock")
            for part in branch.split("/")
        )
    ):
        raise ValueError("push requires a single destination branch")


@dataclass(frozen=True)
class Recipe:
    """A local checkout, its pinned commit, and one command's arguments."""

    repo: str
    expected_sha: str
    argv: tuple[str, ...]

    def __post_init__(self) -> None:
        _check_absolute_path(self.repo, "repo")
        if not _SHA.fullmatch(self.expected_sha) or not self.expected_sha.strip("0"):
            raise ValueError("expected_sha must be a full Git commit ID")
        if self.argv not in _JUST_RECIPES:
            _check_push(self.argv)

    def execution_argv(self) -> tuple[str, ...]:
        """Use the pinned commit for a normal push to one branch of a configured remote."""
        if self.argv[:2] != ("git", "push"):
            return self.argv
        remote, ref = self.argv[2:]
        return (
            "git",
            "-c",
            f"remote.{remote}.mirror=false",
            "push",
            "--no-follow-tags",
            "--recurse-submodules=no",
            "--",
            remote,
            f"{self.expected_sha.lower()}:refs/heads/{_branch_name(ref)}",
        )


@dataclass(frozen=True)
class GateBrief:
    title: str
    summary: str
    severity: Literal["info"] = "info"


@dataclass(frozen=True)
class Escalation:
    reason: Literal["sha-drift", "dirty-tree", "nonzero-exit", "timeout"]
    recipe: Recipe
    summary: str
    log_path: str


def check_checkout(
    recipe: Recipe, *, head_sha: str, porcelain: str, log_path: str
) -> Escalation | None:
    """Check HEAD and Git porcelain output gathered with untracked files included."""
    _check_absolute_path(log_path, "log_path")
    if head_sha.strip().lower() != recipe.expected_sha.lower():
        actual = head_sha.strip() or "unavailable"
        return Escalation(
            "sha-drift",
            recipe,
            f"Expected HEAD {recipe.expected_sha}. Observed {actual}.",
            log_path,
        )
    if porcelain:
        return Escalation(
            "dirty-tree", recipe, "The checkout has uncommitted changes.", log_path
        )
    return None


def format_result(
    recipe: Recipe, *, exit_code: int | None, log_path: str
) -> GateBrief | Escalation:
    """Format a completed command. A missing exit code represents a timeout."""
    _check_absolute_path(log_path, "log_path")
    command = join(recipe.argv)
    if exit_code is None:
        return Escalation("timeout", recipe, f"{command} timed out.", log_path)
    if exit_code != 0:
        return Escalation(
            "nonzero-exit",
            recipe,
            f"{command} exited with status {exit_code}.",
            log_path,
        )
    return GateBrief(
        f"gate: pass {command}",
        f"Exit 0 at {recipe.expected_sha}. Log: {log_path}",
    )
