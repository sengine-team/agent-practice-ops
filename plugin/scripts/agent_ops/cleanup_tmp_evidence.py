"""Collect live references and Git evidence for a proposed tmp removal."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_live, cleanup_state, cleanup_tmp, pane_tmp_locks
from agent_ops.commands import make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner


def git_safe(path: Path, sources: tuple[Path, ...], git: Runner) -> bool:
    argv = ["--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(path)]
    top = git([*argv, "rev-parse", "--show-toplevel"])
    if top.returncode or top.stdout.rstrip("\n") != str(path):
        return False
    status = git([*argv, "status", "--porcelain", "--untracked-files=all", "--ignored"])
    if status.returncode or status.stdout:
        return False
    head = git([*argv, "rev-parse", "--verify", "HEAD^{commit}"])
    return head.returncode == 0 and any(
        git(
            ["-C", str(source), "merge-base", "--is-ancestor", head.stdout.strip(), ref]
        ).returncode
        == 0
        for source in sources
        if not source.resolve().is_relative_to(path)
        for ref in (
            "refs/heads/master",
            "refs/remotes/origin/master",
            "refs/heads/main",
        )
    )


def unreferenced(path: Path) -> bool:
    processes = pane_tmp_locks.scan_processes(strict=True)
    return processes is not None and not processes.uses(path) and _sockets_clear(path)


def _sockets_clear(path: Path) -> bool:
    rows = (
        Path("/proc/net/unix")
        .read_text(encoding="utf-8", errors="surrogateescape")
        .splitlines()
    )
    if not rows or not rows[0].startswith("Num "):
        return False
    relative: set[str] = set()
    for row in rows[1:]:
        fields = row.split(maxsplit=7)
        if len(fields) < 7:
            return False
        if len(fields) == 8 and not fields[7].startswith("@"):
            address = Path(fields[7])
            if not address.is_absolute():
                relative.add(address.name)
            elif address.resolve().is_relative_to(path):
                return False
    return not relative or not any(p.name in relative for p in (path, *path.rglob("*")))


def no_live_binding(path: Path, state: Path) -> bool:
    live = cleanup_live.live_herdr(make_runner("herdr"), frozenset())
    if live is None or any(p.is_relative_to(path) for p in live.cwds):
        return False
    if _registered_live(path, state, live.pane_ids):
        return False
    launch = cleanup_tmp.LAUNCH_NAME.fullmatch(path.name)
    if launch is not None:
        launch_id = launch[1]
        protected = cleanup_state.protected_dispatch_ids(state)
        panes, agents = cleanup_live.load_dispatch_launches(state)
        return (
            protected is not None
            and launch_id not in protected
            and launch_id not in cleanup_live.live_run_ids(state)
            and not any(panes.get(p) == launch_id for p in live.pane_ids)
            and not any(agents.get(a) == launch_id for a in live.agents)
        )
    return not any(
        cleanup_tmp.pid_alive(int(session[1]))
        for child in path.iterdir()
        if (session := cleanup_tmp.SESSION_NAME.fullmatch(child.name)) is not None
    )


def _registered_live(path: Path, state: Path, pane_ids: frozenset[str]) -> bool:
    try:
        registry = loads_object(
            (state / "pane-tmpdirs.json").read_text(encoding="utf-8")
        )
    except FileNotFoundError:
        return False
    return registry is None or any(
        not isinstance(raw, str) or Path(raw).resolve().is_relative_to(path)
        for key, raw in registry.items()
        if key in pane_ids
    )


def git_runner() -> Runner:
    return make_runner(
        "git",
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        inherit_env=False,
    )
