"""Clear unheld flock files from closed panes' tmpdirs so tmp-guard can judge them.

``agent-quota tmp-guard`` refuses any tree holding a file named ``*.lock``. Hooks such as the
writing-* touch ledgers leave ``ledger.lock`` flock files in every pane's ``TMPDIR``, so a closed
pane's tmpdir would be refused forever. A flock file means nothing once no process has it open,
so this removes those files when no process still uses the tmpdir at all.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.pane_tmp_guard import lstat_or_none

if TYPE_CHECKING:
    from collections.abc import Iterable

PROC_ROOT = Path("/proc")
TMP_ENV_KEYS = (b"TMPDIR", b"AGENT_QUOTA_TMP_PARENT", b"AGENT_OPS_TMPDIR")


@dataclass
class ProcUse:
    """Paths processes use: cwds, open files, and tmpdir environment values."""

    paths: set[Path] = field(default_factory=set)

    def uses(self, root: Path) -> bool:
        """Return whether any process path is ``root`` or lies under it."""
        real = Path(os.path.realpath(root))
        return any(p == real or p.is_relative_to(real) for p in self.paths)


def _readlink(path: Path) -> Path | None:
    try:
        return path.readlink()
    except OSError:
        return None


def _env_paths(pid_dir: Path) -> list[Path]:
    try:
        raw = (pid_dir / "environ").read_bytes()
    except OSError:
        return []
    found: list[Path] = []
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep and key in TMP_ENV_KEYS and value.startswith(b"/"):
            found.append(Path(os.fsdecode(value)))
    return found


def _fd_paths(pid_dir: Path) -> list[Path]:
    try:
        fds = list((pid_dir / "fd").iterdir())
    except OSError:
        return []
    return [t for t in (_readlink(fd) for fd in fds) if t is not None]


def scan_processes(proc_root: Path = PROC_ROOT) -> ProcUse | None:
    """Snapshot every process's cwd, open files, and tmpdir env, or None if /proc is unreadable."""
    try:
        pid_dirs = [d for d in proc_root.iterdir() if d.name.isdigit()]
    except OSError:
        return None
    use = ProcUse()
    for pid_dir in pid_dirs:
        cwd = _readlink(pid_dir / "cwd")
        if cwd is not None:
            use.paths.add(cwd)
        use.paths.update(_fd_paths(pid_dir))
        use.paths.update(_env_paths(pid_dir))
    return use


def _lock_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            path = Path(dirpath) / name
            st = lstat_or_none(path) if name.endswith(".lock") else None
            if st is not None and stat.S_ISREG(st.st_mode):
                found.append(path)
    return found


def release_stale_locks(
    dirs: Iterable[Path], proc_root: Path = PROC_ROOT
) -> tuple[Path, ...]:
    """Unlink ``*.lock`` files in ``dirs`` no process uses; return the files removed."""
    targets = [d for d in dirs if d.is_dir() and not d.is_symlink()]
    use = scan_processes(proc_root) if targets else None
    if use is None:
        return ()
    removed: list[Path] = []
    for root in targets:
        if use.uses(root):
            continue
        for lock in _lock_files(root):
            lock.unlink(missing_ok=True)
            removed.append(lock)
    return tuple(removed)
