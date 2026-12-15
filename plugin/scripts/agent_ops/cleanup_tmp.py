from __future__ import annotations

import os
import re
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import pane_tmp_guard

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.cleanup_live import HerdrSnapshot
    from agent_ops.host_config import HostConfig

_PID_NAME = re.compile(r"^(\d+)(?:\.(?:lock|sock|pid))?$")
MONITOR_NAME = re.compile(r"(?:\.brmon\.|\.seb-mon-)([1-9][0-9]*)")
SLOT_NAME = re.compile(r"[a-z0-9_]{8}")
SESSION_NAME = re.compile(r"agent-(?:claude|codex|grok|agy)-([1-9][0-9]*)")
LAUNCH_NAME = re.compile(r"([dr]-[0-9]{8}-[0-9]{4}-[0-9a-f]{4})-[a-zA-Z0-9_]{4,12}")


@dataclass(frozen=True)
class TmpCleanup:
    removed: tuple[Path, ...] = ()
    retained: tuple[Path, ...] = ()
    errors: tuple[str, ...] = ()


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True
    return True


def owning_pid(path: Path) -> int | None:
    if (match := _PID_NAME.fullmatch(path.name)) is not None:
        return int(match.group(1))
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > 32:
            return None
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    return int(text) if text.isascii() and text.isdigit() else None


def remove_tree(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        if not shutil.rmtree.avoids_symlink_attacks:
            msg = "safe directory removal is unavailable"
            raise OSError(msg)
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def clean_dead_tmp(root: Path, *, dry_run: bool) -> TmpCleanup:
    removed: list[Path] = []
    for entry in entries(root):
        skip = (
            MONITOR_NAME.fullmatch(entry.name)
            or LAUNCH_NAME.fullmatch(entry.name)
            or entry.is_symlink()
            or pane_name(entry)
        )
        if skip or (pid := owning_pid(entry)) is None or pid_alive(pid):
            continue
        removed.append(entry)
        if dry_run:
            continue
        try:
            remove_tree(entry)
        except OSError:
            removed.pop()
    return TmpCleanup(tuple(removed))


def entries(root: Path) -> list[Path]:
    try:
        return sorted(root.iterdir()) if root.resolve() == root else []
    except (OSError, RuntimeError):
        return []


def pane_name(path: Path, state: Path | None = None) -> bool:
    from agent_ops import cleanup_tmp_evidence

    return cleanup_tmp_evidence.is_pane_slot(path, state)


def pane_guard(
    state: Path,
    *,
    config: HostConfig | None = None,
    now: float | None = None,
    snap: HerdrSnapshot | None = None,
    closed_panes: frozenset[str] = frozenset(),
) -> Callable[[Path], bool]:
    from agent_ops import cleanup_tmp_evidence
    from agent_ops.host_config import load_host_config

    host, git = (
        load_host_config() if config is None else config,
        cleanup_tmp_evidence.git_runner(),
    )
    prefilter, confirm = cleanup_tmp_evidence.make_evidence(state, snap, closed_panes)

    def eligible(path: Path) -> bool:
        if not host.remove_pane_tmp or not (
            pane_name(path, state) or LAUNCH_NAME.fullmatch(path.name)
        ):
            return False
        ts = time.time() if now is None else now
        return pane_tmp_guard.tmp_eligible(
            path,
            now=ts,
            evidence=prefilter,
            confirm=confirm,
            git_safe=lambda p: cleanup_tmp_evidence.git_safe(
                p, host.projects, git, root=path
            ),
        )

    return eligible


def clean_host_tmp(host: HostConfig, *, dry_run: bool) -> TmpCleanup:
    from agent_ops import cleanup_tmp_host

    return cleanup_tmp_host.clean_host_tmp(host, dry_run=dry_run)


def proc_cwds() -> tuple[Path, ...] | None:
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    found: set[Path] = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            found.add((entry / "cwd").readlink().resolve())
        except OSError:
            continue
    return tuple(found)


def path_busy(worktree: Path, busy_cwds: tuple[Path, ...] | None) -> bool:
    if busy_cwds is None:
        return True
    try:
        target = worktree.resolve()
    except OSError:
        return True
    return any(candidate.is_relative_to(target) for candidate in busy_cwds)
