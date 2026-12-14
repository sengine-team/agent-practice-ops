"""Classify and clean recognized host temporary paths."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from agent_ops import cleanup_state, cleanup_tmp, cleanup_tmp_evidence, pane_tmp_guard
from agent_ops.cleanup_tmp import TmpCleanup

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.host_config import HostConfig


_CI = re.compile(
    r"(?:aop(?:-proof)?\.[a-zA-Z0-9]{6}|ao-(?:ci|smoke)\.[a-zA-Z0-9_]{8}"
    r"|ao-(?:ci|wake|mutate)-[0-9a-f]{4,40}\.[a-zA-Z0-9]{6}|aops-integ-[0-9]{4}"
    r"|agent-ops-(?:d-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}|[a-z]+-base|semantic-mutants)"
    r"\.[a-zA-Z0-9]{6,8})"
)


def clean_host_tmp(host: HostConfig, *, dry_run: bool) -> TmpCleanup:
    git = cleanup_tmp_evidence.git_runner()
    state = cleanup_state.cleanup_state_dir()
    pane_ok = cleanup_tmp.pane_guard(state, config=host)
    roots = {host.tmp_root, host.fast_tmp / "agent-ops"}
    removed: list[Path] = []
    retained: list[Path] = []
    errors: list[str] = []
    for path, eligible in _host_candidates(host, state, roots, pane_ok, git):
        if not eligible:
            retained.append(path)
            continue
        try:
            if not dry_run:
                cleanup_tmp.remove_tree(path)
            removed.append(path)
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    legacy = cleanup_tmp.clean_dead_tmp(host.tmp_root, dry_run=dry_run)
    return TmpCleanup((*legacy.removed, *removed), tuple(retained), tuple(errors))


def _host_candidates(
    host: HostConfig,
    state: Path,
    roots: set[Path],
    pane_ok: Callable[[Path], bool],
    git: Runner,
) -> Iterator[tuple[Path, bool]]:
    paths = sorted({p for r in (*roots, host.fast_tmp) for p in cleanup_tmp.entries(r)})
    for path in paths:
        monitor = cleanup_tmp.MONITOR_NAME.fullmatch(path.name)
        is_pane = cleanup_tmp.pane_name(
            path, state
        ) or cleanup_tmp.LAUNCH_NAME.fullmatch(path.name)
        if path.parent in roots and is_pane:
            yield path, pane_ok(path)
        elif monitor or (path.parent == host.fast_tmp and _CI.fullmatch(path.name)):
            dead_mon = not monitor or not cleanup_tmp.pid_alive(int(monitor[1]))
            ok = dead_mon and pane_tmp_guard.tmp_eligible(
                path,
                now=time.time(),
                evidence=cleanup_tmp_evidence.unreferenced,
                git_safe=lambda p, r=path: cleanup_tmp_evidence.git_safe(
                    p, host.projects, git, root=r
                ),
            )
            yield path, ok
