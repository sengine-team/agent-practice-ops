"""Plan and run deterministic cleanup of closed and orphaned per-pane tmpdirs."""

from __future__ import annotations

import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.pane_tmp_guard import TmpCleanResult, lstat_or_none
from agent_ops.pane_tmp_locks import PROC_ROOT
from agent_ops.pane_tmp_quota import apply_tmp_guard
from agent_ops.pane_tmp_stale import release_stale_locks

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from agent_ops.commands import Runner

ORPHAN_GRACE_SECONDS = 60.0


@dataclass(frozen=True)
class TmpCleanOptions:
    """Settings for cleaning closed and orphaned pane tmpdirs."""

    state_dir: Path | None = None
    tmp_root: Path | None = None
    dry_run: bool = False
    now: float | None = None
    orphan_grace_s: float = ORPHAN_GRACE_SECONDS
    quota_runner: Runner | None = None
    proc_root: Path = PROC_ROOT
    guard: Callable[[Path], bool] | None = None


def _collect_orphans(
    root: Path, known: set[Path], moment: float, grace_s: float
) -> dict[Path, str]:
    st = lstat_or_none(root)
    if st is None or not stat.S_ISDIR(st.st_mode):
        return {}
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return {}
    found: dict[Path, str] = {}
    for child in entries:
        if child.name.startswith(".") or child in known:
            continue
        cst = lstat_or_none(child)
        if (
            cst is not None
            and stat.S_ISDIR(cst.st_mode)
            and moment - cst.st_mtime >= grace_s
        ):
            found[child] = "agent-ops orphaned pane tmpdir"
    return found


def _plan_candidates(
    registry: Mapping[str, str],
    live: set[str],
    root: Path,
    cfg: TmpCleanOptions,
    moment: float,
) -> tuple[dict[Path, str], dict[str, Path], set[str]]:
    live_dirs = {Path(d) for p, d in registry.items() if p in live}
    closed_map = {p: Path(d) for p, d in registry.items() if p not in live}
    stale = {
        p
        for p, path in closed_map.items()
        if path in live_dirs or lstat_or_none(path) is None
    }
    candidates = {
        path: f"agent-ops closed pane {p}"
        for p, path in closed_map.items()
        if p not in stale
    }
    known = live_dirs | set(candidates) | {Path(d) for d in registry.values()}
    candidates.update(_collect_orphans(root, known, moment, cfg.orphan_grace_s))
    return candidates, closed_map, stale


def clean_pane_tmpdirs(
    live_panes: Collection[str], opts: TmpCleanOptions | None = None
) -> TmpCleanResult:
    """Clean tmpdirs for closed panes and aged orphans, retaining refused entries."""
    from agent_ops import pane_tmp

    cfg = TmpCleanOptions() if opts is None else opts
    moment = time.time() if cfg.now is None else cfg.now
    state = pane_tmp.resolve_state_dir(cfg.state_dir)
    reg_file = state / pane_tmp.REGISTRY_NAME
    root = pane_tmp.resolve_tmp_root(cfg.tmp_root, state_dir=state)
    candidates, closed_map, stale_panes = _plan_candidates(
        pane_tmp.read_registry(reg_file), set(live_panes), root, cfg, moment
    )
    result = _apply_candidates(state, root, candidates, set(closed_map.values()), cfg)
    if not cfg.dry_run:
        removed_set = set(result.removed)
        drop = stale_panes | {
            p for p, path in closed_map.items() if path in removed_set
        }
        pane_tmp.prune_registry(reg_file, drop)
    return result


def _apply_candidates(
    state: Path,
    root: Path,
    candidates: Mapping[Path, str],
    registered: set[Path],
    cfg: TmpCleanOptions,
) -> TmpCleanResult:
    removed: list[Path] = []
    retained: list[Path] = []
    errors: list[str] = []
    for path, note in candidates.items():
        if path.parent != root or cfg.guard is None or not cfg.guard(path):
            retained.append(path)
            continue
        if not cfg.dry_run and path in registered:
            release_stale_locks(path, cfg.proc_root)
        step = apply_tmp_guard(
            state, {path: note}, dry_run=cfg.dry_run, quota_runner=cfg.quota_runner
        )
        removed.extend(step.removed)
        retained.extend(step.retained)
        errors.extend(step.errors)
    return TmpCleanResult(tuple(removed), tuple(retained), tuple(errors))


def live_pane_ids(herdr: Runner) -> set[str] | None:
    """Return live Herdr pane IDs, or None when ``herdr pane list`` fails."""
    res = herdr(["pane", "list"])
    parsed = loads_object(res.stdout) if res.returncode == 0 else None
    result = parsed.get("result") if parsed is not None else None
    rows = result.get("panes") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return None
    out: set[str] = set()
    for row in rows:
        pid = row.get("pane_id") if isinstance(row, JsonObject) else None
        if isinstance(pid, str) and pid:
            out.add(pid)
    return out


def clean_from_herdr(
    herdr: Runner, closed_panes: Collection[str], opts: TmpCleanOptions | None = None
) -> TmpCleanResult:
    """Query live Herdr panes, subtract ``closed_panes``, and clean pane tmpdirs."""
    live = live_pane_ids(herdr)
    if live is None:
        return TmpCleanResult()
    return clean_pane_tmpdirs(live - set(closed_panes), opts)
