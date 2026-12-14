"""Collect live references and Git evidence for a proposed tmp removal."""

from __future__ import annotations

from pathlib import Path

from agent_ops import cleanup_live, cleanup_state, cleanup_tmp, cleanup_tmp_git
from agent_ops import pane_tmp_locks as _locks
from agent_ops.commands import make_runner
from agent_ops.jsontypes import loads_object

git_runner = cleanup_tmp_git.git_runner
git_safe = cleanup_tmp_git.git_safe


def unreferenced(path: Path) -> bool:
    processes = _locks.scan_processes(strict=True)
    return processes is not None and not processes.uses(path) and _sockets_clear(path)


def _sockets_clear(path: Path) -> bool:
    raw = Path("/proc/net/unix").read_text("utf-8", errors="surrogateescape")
    rows = raw.splitlines()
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


def is_pane_slot(path: Path, state: Path | None) -> bool:
    bad = cleanup_tmp.SLOT_NAME.fullmatch(path.name) is None or path.is_symlink()
    if bad or not path.is_dir():
        return False
    if not path.name.isdigit() or any(
        cleanup_tmp.SESSION_NAME.fullmatch(c.name) for c in cleanup_tmp.entries(path)
    ):
        return True
    if state is None:
        return False
    try:
        reg = loads_object((state / "pane-tmpdirs.json").read_text(encoding="utf-8"))
    except OSError:
        return False
    target = path.resolve()
    return reg is not None and any(
        isinstance(raw, str) and Path(raw).resolve() == target for raw in reg.values()
    )


def _registered_live(path: Path, state: Path, pane_ids: frozenset[str]) -> bool:
    try:
        reg = loads_object((state / "pane-tmpdirs.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    return reg is None or any(
        not isinstance(raw, str) or Path(raw).resolve().is_relative_to(path)
        for key, raw in reg.items()
        if key in pane_ids
    )
