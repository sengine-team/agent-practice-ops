"""Unused host provider copies for ``agent_ops.garden``."""

from __future__ import annotations

import os
import re
from contextlib import suppress
from itertools import chain
from pathlib import Path

_HEX40 = "[0-9a-f]" * 40
_REV_IN_RE = re.compile(r"(?:^|/)([0-9a-f]{40})(?:/|$)")


def _installer_kept(root: Path) -> set[str]:
    """Revisions ``install.bash`` keeps on purpose: its rollback and unit-link targets."""
    kept: set[str] = set()
    with suppress(OSError):
        kept.update(re.findall(_HEX40, (root / ".install-revisions").read_text()))
    cfg = os.environ.get("XDG_CONFIG_HOME") or f"{Path.home()}/.config"
    for link in (Path(cfg).expanduser() / "systemd/user").rglob("*"):
        if link.is_symlink() and (m := _REV_IN_RE.search(str(link.resolve()))):
            kept.add(m.group(1))
    return kept


def scan_old_copies(root: Path, used: set[str]) -> list[str]:
    """Report provider copies neither in use nor kept by ``install.bash``."""
    used = used | _installer_kept(root)
    fs = chain(root.glob(_HEX40), (root / "agy").glob(_HEX40))
    old = [p for p in fs if all((p.is_dir(follow_symlinks=False), p.name not in used))]
    if not old:
        return []
    n_s = sum(p.parent == root for p in old)
    paths = chain.from_iterable(p.rglob("*") for p in old)
    tot = sum(p.stat().st_size for p in paths if p.is_file(follow_symlinks=False))
    u = (f"{tot / 1024:.1f} KB", f"{tot / 1_048_576:.1f} MB")[tot >= 1_048_576]
    msg = f"providers: {n_s} old snapshot(s), {len(old) - n_s} old agy bundle(s) ({u})"
    return [msg]
