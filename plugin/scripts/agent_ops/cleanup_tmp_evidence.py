"""Collect live references and Git evidence for a proposed tmp removal."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_live,
    cleanup_state,
    cleanup_tmp,
    cleanup_tmp_git,
    cleanup_tmp_host,
)
from agent_ops import pane_tmp_locks as _locks
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.cleanup_live import HerdrSnapshot, LiveHerdr
    from agent_ops.cleanup_tmp_host import PaneReg

git_runner, git_safe = cleanup_tmp_git.git_runner, cleanup_tmp_git.git_safe
_sockets_clear = cleanup_tmp_host.sockets_clear
type _Launch = tuple[
    frozenset[str] | None, dict[str, str], dict[str, str], frozenset[str]
]


def unreferenced(path: Path) -> bool:
    procs = _locks.scan_processes(strict=True)
    return procs is not None and not procs.uses(path) and _sockets_clear(path)


_DEFAULT_UNREF = unreferenced


def _launch_clear(lid: str, live: LiveHerdr, lf: Callable[[], _Launch]) -> bool:
    prot, ps, ags, runs = lf()
    return (
        prot is not None
        and lid not in prot
        and lid not in runs
        and not any(ps.get(p) == lid for p in live.pane_ids)
        and not any(ags.get(a) == lid for a in live.agents)
    )


def _binding_ok(
    path: Path, live: LiveHerdr | None, reg: PaneReg, lf: Callable[[], _Launch]
) -> bool:
    if live is None or any(p.is_relative_to(path) for p in live.cwds):
        return False
    if cleanup_tmp_host.reg_hits_live(path, reg, live.pane_ids):
        return False
    if (m := cleanup_tmp.LAUNCH_NAME.fullmatch(path.name)) is not None:
        return _launch_clear(m[1], live, lf)
    return not any(
        cleanup_tmp.pid_alive(int(s[1]))
        for c in path.iterdir()
        if (s := cleanup_tmp.SESSION_NAME.fullmatch(c.name))
    )


def _launch(state: Path) -> _Launch:
    ps, ags = cleanup_live.load_dispatch_launches(state)
    prot = cleanup_state.protected_dispatch_ids(state)
    return prot, ps, ags, cleanup_live.live_run_ids(state)


def no_live_binding(
    path: Path, state: Path, *, closed_panes: frozenset[str] = frozenset()
) -> bool:
    lh = cleanup_live.live_herdr(make_runner("herdr"), closed_panes)
    return _binding_ok(
        path, lh, cleanup_tmp_host.read_pane_reg(state), lambda: _launch(state)
    )


def make_evidence(
    state: Path,
    snap: HerdrSnapshot | None = None,
    closed_panes: frozenset[str] = frozenset(),
) -> tuple[Callable[[Path], bool], Callable[[Path], bool]]:
    """Return ``(cached_prefilter, fresh_confirm)`` predicates for one sweep."""

    def _live() -> LiveHerdr | None:
        if snap is not None and snap.panes is not None and snap.agents is not None:
            return cleanup_live.live_herdr_from_rows(
                snap.panes, snap.agents, closed_panes
            )
        return cleanup_live.live_herdr(make_runner("herdr"), closed_panes)

    live_fn, reg_fn = cache(_live), cache(lambda: cleanup_tmp_host.read_pane_reg(state))
    procs_fn, socks_fn = (
        cache(lambda: _locks.scan_processes(strict=True)),
        cache(cleanup_tmp_host.read_unix_sockets),
    )
    lf = cache(lambda: _launch(state))

    def prefilter(path: Path) -> bool:
        if unreferenced is not _DEFAULT_UNREF:
            ok = unreferenced(path)
        else:
            p = procs_fn()
            ok = p is not None and not p.uses(path) and _sockets_clear(path, socks_fn())
        return ok and _binding_ok(path, live_fn(), reg_fn(), lf)

    def confirm(path: Path) -> bool:
        return unreferenced(path) and no_live_binding(
            path, state, closed_panes=closed_panes
        )

    return prefilter, confirm


def is_pane_slot(path: Path, state: Path | None) -> bool:
    bad = cleanup_tmp.SLOT_NAME.fullmatch(path.name) is None or path.is_symlink()
    if bad or not path.is_dir():
        return False
    if not path.name.isdigit() or any(
        cleanup_tmp.SESSION_NAME.fullmatch(c.name) for c in cleanup_tmp.entries(path)
    ):
        return True
    reg = cleanup_tmp_host.read_pane_reg(state) if state is not None else False
    target = path.resolve()
    return isinstance(reg, dict) and any(
        isinstance(v, str) and Path(v).resolve() == target for v in reg.values()
    )
