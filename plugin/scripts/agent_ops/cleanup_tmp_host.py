"""Classify and clean recognized host temporary paths."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_state, host_os, pane_tmp_guard
from agent_ops import cleanup_tmp as _ct
from agent_ops.cleanup_tmp import TmpCleanup
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from agent_ops.commands import Runner
    from agent_ops.host_config import HostConfig

type UnixSockets = tuple[tuple[Path, ...], frozenset[str]] | None
type PaneReg = JsonObject | bool | None


def read_pane_reg(state: Path) -> PaneReg:
    try:
        return loads_object((state / "pane-tmpdirs.json").read_text("utf-8"))
    except FileNotFoundError:
        return False
    except OSError:
        return None


def reg_hits_live(path: Path, reg: PaneReg, pids: frozenset[str]) -> bool:
    if reg is False:
        return False
    if not isinstance(reg, dict):
        return True
    return any(
        not isinstance(v, str) or Path(v).resolve().is_relative_to(path)
        for k, v in reg.items()
        if k in pids
    )


def _bound_names(names: list[str]) -> UnixSockets:
    paths = [Path(name) for name in names]
    return (
        tuple(p.resolve() for p in paths if p.is_absolute()),
        frozenset(p.name for p in paths if not p.is_absolute()),
    )


def read_unix_sockets() -> UnixSockets:
    if host_os.DARWIN:
        return _bound_names(host_os.unix_socket_names())
    u = Path("/proc/net/unix")
    rows = u.read_text("utf-8", errors="surrogateescape").splitlines()
    if not rows or not rows[0].startswith("Num "):
        return None
    abs_p, rel = list[Path](), set[str]()
    for row in rows[1:]:
        if len(f := row.split(maxsplit=7)) < 7:
            return None
        if len(f) == 8 and not f[7].startswith("@"):
            a = Path(f[7])
            abs_p.append(a.resolve()) if a.is_absolute() else rel.add(a.name)
    return tuple(abs_p), frozenset(rel)


def sockets_clear(path: Path, table: UnixSockets | bool = False) -> bool:
    t = read_unix_sockets() if table is False else table
    if not isinstance(t, tuple) or any(a.is_relative_to(path) for a in t[0]):
        return False
    return not t[1] or not any(p.name in t[1] for p in (path, *path.rglob("*")))


_CI = re.compile(
    r"(?:aop(?:-proof)?\.[a-zA-Z0-9]{6}|ao-(?:ci|smoke)\.[a-zA-Z0-9_]{8}"
    r"|ao-(?:ci|wake|mutate)-[0-9a-f]{4,40}\.[a-zA-Z0-9]{6}|aops-integ-[0-9]{4}"
    r"|agent-ops-(?:d-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}|[a-z]+-base|semantic-mutants)"
    r"\.[a-zA-Z0-9]{6,8})"
)


def clean_host_tmp(host: HostConfig, *, dry_run: bool) -> TmpCleanup:
    from agent_ops import cleanup_tmp_evidence as _ev

    git, state = _ev.git_runner(), cleanup_state.cleanup_state_dir()
    pane_ok = _ct.pane_guard(state, config=host)
    roots = {host.tmp_root, host.fast_tmp / "agent-ops"}
    removed, retained, errors = list[Path](), list[Path](), list[str]()
    for path, eligible in _host_candidates(host, state, roots, pane_ok, git):
        if not eligible:
            retained.append(path)
            continue
        try:
            if not dry_run:
                _ct.remove_tree(path)
            removed.append(path)
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    legacy = _ct.clean_dead_tmp(host.tmp_root, dry_run=dry_run)
    return TmpCleanup((*legacy.removed, *removed), tuple(retained), tuple(errors))


def _host_candidates(
    host: HostConfig,
    state: Path,
    roots: set[Path],
    pane_ok: Callable[[Path], bool],
    git: Runner,
) -> Iterator[tuple[Path, bool]]:
    from agent_ops import cleanup_tmp_evidence as _ev

    paths = sorted({p for r in (*roots, host.fast_tmp) for p in _ct.entries(r)})
    for path in paths:
        mon = _ct.MONITOR_NAME.fullmatch(path.name)
        is_pane = _ct.pane_name(path, state) or _ct.LAUNCH_NAME.fullmatch(path.name)
        if path.parent in roots and is_pane:
            yield path, pane_ok(path)
        elif mon or (path.parent == host.fast_tmp and _CI.fullmatch(path.name)):
            dead = not mon or not _ct.pid_alive(int(mon[1]))

            def _gs(p: Path, r: Path = path) -> bool:
                return _ev.git_safe(p, host.projects, git, root=r)

            ok = dead and pane_tmp_guard.tmp_eligible(
                path, now=time.time(), evidence=_ev.unreferenced, git_safe=_gs
            )
            yield path, ok
