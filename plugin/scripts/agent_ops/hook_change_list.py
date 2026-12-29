"""The allow list of repositories, and which repository a path is.

The list is read from the account's own home, taken from the password database, so
that no environment variable can move it. A repository is the identity of its git
common directory, so every spelling, worktree, symlink and bind mount is one.
"""

from __future__ import annotations

import pwd
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.hook_change_files import HookChangeError
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from agent_ops.commands import Runner


class ListError(HookChangeError):
    """The list cannot say which repositories are on it."""


def account_home() -> Path:
    import os

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def list_path() -> Path:
    return account_home() / ".config" / "agent-ops" / "hook-change.toml"


def _identity(git: Runner, path: str) -> tuple[int, int] | None:
    done = git(["-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"])
    if done.returncode != 0:
        return None
    found = Path(done.stdout.removesuffix("\n")).stat()
    return found.st_dev, found.st_ino


def _entries(account: Path) -> list[str]:
    path = list_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise ListError(f"{path} cannot be read as TOML") from exc
    if unknown := sorted(set(data) - {"repos"}):
        raise ListError(f"{path}: unknown key {', '.join(unknown)}; only repos is read")
    repos = data.get("repos", [])
    if not is_list(repos) or not all(isinstance(r, str) for r in repos):
        raise ListError(f"{path}: repos must be a list of paths")
    return [str(account / str(r).removeprefix("~/")) for r in repos]


def listed(git: Runner, repo: str) -> bool:
    """Whether the account's list lets this repository use the route."""
    wanted: set[tuple[int, int]] = set()
    for entry in _entries(account_home()):
        found = _identity(git, entry)
        if found is None:
            raise ListError(f"{list_path()} names {entry}, which is not a repository")
        wanted.add(found)
    if not wanted:
        return False
    mine = _identity(git, repo)
    if mine is None:
        raise HookChangeError(f"{repo} is not a repository")
    return mine in wanted
