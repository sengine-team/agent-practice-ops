"""Find the committed Agent Verify hooks of an owner-configured repository."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.codex_plugin_tree import hooks_in_file, require_owned_hook_file
from agent_ops.commands import git_common_dir, make_runner

if TYPE_CHECKING:
    from collections.abc import Collection

    from agent_ops.commands import Runner

HOOK_FILE = ".codex/hooks.json"
_VERIFY = re.compile(
    r"""bash -c 'cd "\$\(git rev-parse --show-toplevel\)" && python3 -c """
    r""""import subprocess,sys; src=subprocess.check_output\(\[\\"git\\",\\"show\\","""
    r"""\\"(?P<branch>[A-Za-z0-9][A-Za-z0-9_./-]*):agent_verify/check\.py\\"\]\); """
    r"""exec\(compile\(src,\\"(?P=branch):agent_verify/check\.py\\",\\"exec\\"\), """
    r"""\{\\"__name__\\":\\"__main__\\"\}\)"'"""
)


def _git(git: Runner, *args: str) -> str:
    result = git(args)
    return result.stdout if result.returncode == 0 else ""


def _registered_checkout(path: Path, cwd: Path, repos: Collection[Path]) -> Runner:
    checkout = path.parent.parent
    git = make_runner("git", seconds=5)
    git_dir = git_common_dir(checkout, git)
    if git_dir is None or git_dir.name != ".git" or not git_dir.is_absolute():
        raise ValueError(f"{checkout} has no conventional Git repository")
    if git_dir != git_common_dir(cwd, git):
        raise ValueError(f"{checkout} and {cwd} are in different Git repositories")
    launch_root = Path(
        _git(git, "-C", str(cwd), "rev-parse", "--show-toplevel").strip()
    )
    _require_checkout_path(cwd.resolve(), launch_root)
    primary = git_dir.parent.resolve()
    if primary not in repos:
        raise ValueError(
            f"{primary} is outside the repositories configured in Agent Ops"
        )
    require_owned_hook_file(
        path, primary, git_dir, checkout / ".git", launch_root, launch_root / ".git"
    )
    owner_git = make_runner("git", cwd=primary, seconds=5)
    worktrees = _git(owner_git, "worktree", "list", "--porcelain", "-z").split("\0")
    if {f"worktree {checkout}", f"worktree {launch_root}"} - set(worktrees):
        raise ValueError(
            f"{checkout} and {cwd} must be registered worktrees of {primary}"
        )
    return owner_git


def _require_checkout_path(cwd: Path, checkout: Path) -> None:
    if not cwd.is_relative_to(checkout):
        raise ValueError(f"{cwd} is outside the reported worktree {checkout}")
    for folder in (cwd, *cwd.parents):
        if folder == checkout:
            return
        marker = folder / ".git"
        if marker.exists() or marker.is_symlink():
            raise ValueError(f"{marker} overrides the reported worktree {checkout}")


def _verify_baseline(git: Runner, branch: str, path: Path) -> None:
    configured = _git(git, "config", "--local", "--get", "agent-ops.integrationBranch")
    default = branch in {"main", "master", "local/integration"}
    if (configured and branch != configured.strip()) or (
        not configured and not default
    ):
        raise ValueError(f"{branch} is not a configured integration branch")
    commit = _git(git, "rev-parse", "--verify", f"refs/heads/{branch}").strip()
    if not commit or _git(git, "rev-parse", "--verify", branch).strip() != commit:
        raise ValueError(f"{branch} does not identify a unique local branch")
    profile = _git(git, "show", f"{commit}:agent-verify.toml")
    if not profile or tomllib.loads(profile).get("base") != branch:
        raise ValueError(f"{branch} does not declare itself as the Agent Verify base")
    if _git(git, "show", f"{commit}:{HOOK_FILE}") != path.read_text(encoding="utf-8"):
        raise ValueError(f"{path} differs from the committed file on {branch}")
    if _git(git, "cat-file", "-t", f"{commit}:agent_verify/check.py").strip() != "blob":
        raise ValueError(f"{branch} has no committed Agent Verify checker")


def project_hook_commands(
    path: Path, cwd: Path, repos: Collection[Path]
) -> dict[str, str]:
    """Return commands from a registered checkout's verified Agent Verify hook file."""
    require_owned_hook_file(path, path.parent, path.parent.parent)
    if path != path.resolve():
        raise ValueError(f"{path} is not a canonical path")
    expected = hooks_in_file(path, str(path))
    commands = set(expected.values())
    match = _VERIFY.fullmatch(commands.pop()) if len(commands) == 1 else None
    if match is None:
        raise ValueError(f"{path} uses a command outside the Agent Verify launcher")
    _verify_baseline(_registered_checkout(path, cwd, repos), match["branch"], path)
    return expected
