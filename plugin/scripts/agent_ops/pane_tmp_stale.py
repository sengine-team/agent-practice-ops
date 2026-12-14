"""Release unheld flock files from closed panes before quota cleanup."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from agent_ops.pane_tmp_guard import lstat_or_none
from agent_ops.pane_tmp_locks import scan_processes


def _lock_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            path = Path(dirpath) / name
            st = lstat_or_none(path) if name.endswith(".lock") else None
            if st is not None and stat.S_ISREG(st.st_mode):
                found.append(path)
    return found


def release_stale_locks(root: Path, proc_root: Path) -> None:
    """Unlink ``*.lock`` files in a closed pane directory if no process uses it."""
    use = scan_processes(proc_root)
    if use is None or use.uses(root):
        return
    for lock in _lock_files(root):
        lock.unlink(missing_ok=True)
