"""Tie a claim to be in a Herdr pane to this process's own ancestors."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.hook_change_files import HookChangeError
from agent_ops.hook_change_list import account_home
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_ops.commands import Runner


def identity_herdr() -> Runner:
    """The account's installed herdr, asked who the caller is.

    Neither ``PATH`` nor any variable of the caller chooses the program or its
    server: it gets the account's home and a system ``PATH``, nothing else.
    """
    home = account_home()
    program = home / ".local" / "bin" / "herdr"
    if not os.access(program, os.X_OK):
        raise HookChangeError(f"herdr is not installed at {program}")
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    return make_runner(str(program), env=env, inherit_env=False)


def _ancestors() -> Iterator[int]:
    pid = os.getppid()
    while pid > 1:
        yield pid
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        pid = int(stat.rpartition(")")[2].split()[1])


def in_pane(herdr: Runner, pane: str) -> bool:
    """Whether this process descends from the shell Herdr records for ``pane``."""
    reply = herdr(["pane", "process-info", "--pane", pane])
    data = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = data.get("result") if data is not None else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    if not isinstance(info, JsonObject):
        return False
    shell = info.get("shell_pid")
    if info.get("pane_id") != pane or not isinstance(shell, int):
        return False
    try:
        return shell in _ancestors()
    except (OSError, ValueError, IndexError):
        return False
