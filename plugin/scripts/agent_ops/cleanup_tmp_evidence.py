"""Collect live references and Git evidence for a proposed tmp removal."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_live, cleanup_state, cleanup_tmp, cleanup_tmp_git
from agent_ops import pane_tmp_locks as _locks
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.cleanup_live import HerdrSnapshot, LiveHerdr

git_runner, git_safe = cleanup_tmp_git.git_runner, cleanup_tmp_git.git_safe
type _Socks = tuple[tuple[Path, ...], frozenset[str]] | None
type _Reg = JsonObject | bool | None
type _Launch = tuple[
    frozenset[str] | None, dict[str, str], dict[str, str], frozenset[str]
]


def _read_sockets() -> _Socks:
    raw = Path("/proc/net/unix").read_text("utf-8", errors="surrogateescape")
    rows = raw.splitlines()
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


def _sockets_clear(path: Path, table: _Socks | bool = False) -> bool:
    t = _read_sockets() if table is False else table
    if not isinstance(t, tuple) or any(a.is_relative_to(path) for a in t[0]):
        return False
    return not t[1] or not any(p.name in t[1] for p in (path, *path.rglob("*")))


def unreferenced(path: Path) -> bool:
    procs = _locks.scan_processes(strict=True)
    return procs is not None and not procs.uses(path) and _sockets_clear(path)


_DEFAULT_UNREF = unreferenced


def _read_reg(state: Path) -> _Reg:
    try:
        return loads_object((state / "pane-tmpdirs.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _reg_hit(path: Path, reg: _Reg, pids: frozenset[str]) -> bool:
    if reg is False:
        return False
    return not isinstance(reg, dict) or any(
        not isinstance(v, str) or Path(v).resolve().is_relative_to(path)
        for k, v in reg.items()
        if k in pids
    )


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
    path: Path, live: LiveHerdr | None, reg: _Reg, lf: Callable[[], _Launch]
) -> bool:
    if live is None or any(p.is_relative_to(path) for p in live.cwds):
        return False
    if _reg_hit(path, reg, live.pane_ids):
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
    return _binding_ok(path, lh, _read_reg(state), lambda: _launch(state))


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

    live_fn, reg_fn = cache(_live), cache(lambda: _read_reg(state))
    procs_fn = cache(lambda: _locks.scan_processes(strict=True))
    socks_fn, lf = cache(_read_sockets), cache(lambda: _launch(state))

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
    reg = _read_reg(state) if state is not None else False
    target = path.resolve()
    return isinstance(reg, dict) and any(
        isinstance(v, str) and Path(v).resolve() == target for v in reg.values()
    )
