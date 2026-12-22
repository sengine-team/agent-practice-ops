"""Run the Agent Practice Builds CodeGraph wrapper for one Git worktree."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.cli_io import err as _err

if TYPE_CHECKING:
    import argparse


_ACTIONS = ("init", "sync", "status", "explore")
_GIT_CONTEXT_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
)


def configure_parser(command: argparse.ArgumentParser) -> None:
    """Register the ``agent-ops codegraph`` command."""
    actions = command.add_subparsers(dest="codegraph_action", required=True)
    for action in _ACTIONS:
        parser = actions.add_parser(action, help=f"CodeGraph {action} for one worktree")
        _ = parser.add_argument(
            "--repo",
            type=Path,
            help="Git worktree to index, defaults to the current worktree",
        )
        if action == "explore":
            _ = parser.add_argument(
                "query", nargs="+", help="code relationship to trace"
            )


def _worktree_root(path: Path) -> Path | None:
    """Return the Git worktree root for ``path`` when Git can resolve one."""
    environment = os.environ.copy()
    for key in _GIT_CONTEXT_VARIABLES:
        environment.pop(key, None)
    try:
        result = subprocess.run(
            ("git", "-C", str(path), "rev-parse", "--show-toplevel"),
            capture_output=True,
            check=False,
            env=environment,
            text=True,
            timeout=5.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    raw = result.stdout.removesuffix("\n")
    if result.returncode != 0 or not raw:
        return None
    return Path(raw).resolve()


def cmd_args(args: argparse.Namespace, cwd: Path) -> int:
    """Run the selected CodeGraph action through the Builds-owned wrapper."""
    repo_arg = getattr(args, "repo", None)
    candidate = repo_arg if isinstance(repo_arg, Path) else cwd
    if not candidate.is_absolute():
        candidate = cwd / candidate
    root = _worktree_root(candidate)
    if root is None:
        _err(f"CodeGraph requires a Git worktree: {candidate}")
        return 2

    executable = shutil.which("build-codegraph")
    if executable is None:
        _err(
            "build-codegraph is unavailable. Install Agent Practice Builds with CodeGraph support."
        )
        return 127

    action = str(getattr(args, "codegraph_action", ""))
    command = [executable, action, str(root)]
    if action == "explore":
        query = getattr(args, "query", [])
        command.append(" ".join(str(word) for word in query))
    try:
        result = subprocess.run(command, check=False)
    except OSError as exc:
        _err(f"could not run build-codegraph: {exc}")
        return 126
    return result.returncode
