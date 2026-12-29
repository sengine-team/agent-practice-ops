"""Classify and clean recognized host temporary paths."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_state, host_config, host_os, pane_tmp_guard
from agent_ops import cleanup_tmp as _ct
from agent_ops.cleanup_tmp import TmpCleanup
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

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
    paths = {Path(name) for name in names}
    absolute = {p for p in paths if p.is_absolute()}
    return (
        tuple(map(Path.resolve, sorted(absolute))),
        frozenset(p.name for p in paths - absolute),
    )


def read_unix_sockets() -> UnixSockets:
    if host_os.DARWIN:
        return _bound_names(host_os.unix_socket_names())
    u = Path("/proc/net/unix")
    rows = u.read_text("utf-8", errors="surrogateescape").splitlines()
    if not next(iter(rows), "").startswith("Num "):
        return None
    names: list[str] = []
    for row in rows[1:]:
        if len(f := row.split(maxsplit=7)) < 7:
            return None
        if len(f) == 8 and not f[7].startswith("@"):
            names.append(f[7])
    return _bound_names(names)


def sockets_clear(path: Path, table: UnixSockets | bool = False) -> bool:
    t = read_unix_sockets() if table is False else table
    if not isinstance(t, tuple) or any(a.is_relative_to(path) for a in t[0]):
        return False
    return not t[1] or not any(p.name in t[1] for p in (path, *path.rglob("*")))


_SESSION_OR_MONITOR = re.compile(
    f"{_ct.MONITOR_NAME.pattern}|{_ct.SESSION_NAME.pattern}"
)
_CI = re.compile(
    r"(?:aop(?:-proof)?\.[a-zA-Z0-9]{6}|ao-(?:ci|smoke)\.[a-zA-Z0-9_]{8}"
    r"|ao-(?:ci|wake|mutate)-[0-9a-f]{4,40}\.[a-zA-Z0-9]{6}|aops-integ-[0-9]{4}"
    r"|agent-ops-(?:d-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}|[a-z]+-base|semantic-mutants)"
    r"\.[a-zA-Z0-9]{6,8})"
)


def clean_host_tmp(host: HostConfig, *, dry_run: bool) -> TmpCleanup:
    state = cleanup_state.cleanup_state_dir()
    pane_ok = _ct.pane_guard(state, config=host)
    roots = {host.tmp_root, host.fast_tmp / "agent-ops"}
    scan_roots = roots | {host.fast_tmp}
    if host.tmp_root == host_config.SHARED_TMP_ROOT:
        scan_roots.add(host.tmp_root.parent)
    paths = sorted({p for root in scan_roots for p in _ct.entries(root)})
    removed, retained, errors = list[Path](), list[Path](), list[str]()
    for path, eligible in _host_candidates(host, state, roots, pane_ok, paths):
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


def _pid_for_scratch(path: Path, remove_pane_tmp: bool) -> re.Match[str] | None:
    pattern = (
        _SESSION_OR_MONITOR if remove_pane_tmp and path.is_dir() else _ct.MONITOR_NAME
    )
    return pattern.fullmatch(path.name)


def _host_candidates(
    host: HostConfig,
    state: Path,
    roots: set[Path],
    pane_ok: Callable[[Path], bool],
    paths: Sequence[Path],
) -> Iterator[tuple[Path, bool]]:
    from agent_ops import cleanup_tmp_evidence as _ev

    git = _ev.git_runner()
    for path in paths:
        if path.parent in roots and (
            _ct.pane_name(path, state) or _ct.LAUNCH_NAME.fullmatch(path.name)
        ):
            yield path, pane_ok(path)
            continue
        pid_name = _pid_for_scratch(path, host.remove_pane_tmp)
        if pid_name or (path.parent == host.fast_tmp and _CI.fullmatch(path.name)):

            def _gs(p: Path, r: Path = path) -> bool:
                return _ev.git_safe(p, host.projects, git, root=r)

            pid = int(next(filter(None, pid_name.groups()))) if pid_name else 0
            yield (
                path,
                not _ct.pid_alive(pid)
                and pane_tmp_guard.tmp_eligible(
                    path, now=time.time(), evidence=_ev.unreferenced, git_safe=_gs
                ),
            )
