"""Failed user-systemd findings for ``agent_ops.garden``."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

type ExecFn = Callable[[Sequence[str], Path | None], CommandResult]

_EXEC_PATH_RE = re.compile(r"path=([^;\s]+)")
_ANON_RUN_SERVICE = re.compile(r"^run-p\d+-i\d+\.service$")
_MANAGED_BY_RE = re.compile(r"^#\s*Managed by ([A-Za-z0-9][\w.-]*)(?:/|\s|$)")
_PROVIDERS_REL = Path("agent-practices/host-providers")
_SHOW_UNIT = ("systemctl", "--user", "show", "-p", "ExecStart,FragmentPath", "--value")


def _host_provider_repo(resolved: Path, host_repo: Path) -> Path | None:
    xdg = os.environ.get("XDG_DATA_HOME", "")
    bases = [Path(xdg) / _PROVIDERS_REL] * bool(xdg)
    bases.append(Path.home() / ".local/share" / _PROVIDERS_REL)
    for base in bases:
        try:
            b = base.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(b):
            continue
        rel = resolved.relative_to(b).parts
        if all((len(rel) >= 3, "." not in (rel[0][:1], rel[1][:1]))):
            return host_repo.parent / rel[0]
    return None


def _repo_for_path(raw_path: str, host_repo: Path | None) -> Path | None:
    try:
        resolved = Path(raw_path).resolve()
    except OSError:
        return None
    provider = _host_provider_repo(resolved, host_repo) if host_repo else None
    cur = resolved if resolved.is_dir() else resolved.parent
    git_r = next(
        (
            p
            for p in (cur, *cur.parents)
            if (p / ".git").is_file() or (p / ".git" / "HEAD").is_file()
        ),
        None,
    )
    return provider or git_r


def _managed_by_repo(raw_path: str, host_repo: Path | None) -> Path | None:
    """Read an installer's ``# Managed by <repo>/...`` unit header."""
    if host_repo is None:
        return None
    try:
        with Path(raw_path).open(encoding="utf-8", errors="replace") as fh:
            head = [fh.readline() for _ in range(5)]
    except OSError:
        return None
    for ln in head:
        if (m := _MANAGED_BY_RE.match(ln)) and (
            cand := host_repo.parent / m[1]
        ).is_dir():
            return cand
    return None


def _unit_owner_repo(unit: str, run: ExecFn, host_repo: Path | None) -> str:
    res = run([*_SHOW_UNIT, unit], None)
    raws: list[str] = []
    for ln in res.stdout.splitlines() * (res.returncode == 0):
        raw = m.group(1) if (m := _EXEC_PATH_RE.search(ln)) else ln.strip()
        if raw.startswith("/") and (root := _repo_for_path(raw, host_repo)):
            return str(root)
        raws.append(raw)
    for raw in raws:
        if raw.startswith("/") and (root := _managed_by_repo(raw, host_repo)):
            return str(root)
    return str(host_repo or "unknown")


def _without_cleared_transients(
    units: list[str], run: ExecFn, *, clear: bool
) -> list[str]:
    """Unload failed ``systemd-run`` auto-names. Their journal entries stay."""
    anon = [unit for unit in units if _ANON_RUN_SERVICE.match(unit)]
    if not anon or not clear:
        return units
    res = run(["systemctl", "--user", "reset-failed", "--", *anon], None)
    gone: set[str] = set(anon) if res.returncode == 0 else set()
    return [unit for unit in units if unit not in gone]


def scan_systemd_failed(run: ExecFn, *, clear_transients: bool = True) -> list[str]:
    """Flag failed user units. Clear anonymous ``systemd-run`` leftovers."""
    res = run(["systemctl", "--user", "--failed", "--no-legend", "--plain"], None)
    cfg = os.environ.get("AGENT_OPS_HOST_REPO")
    host = Path(cfg).expanduser() if cfg else None
    lines = res.stdout.splitlines() * (res.returncode == 0)
    units = [ln.split()[0] for ln in lines if ln.strip()]
    kept = _without_cleared_transients(units, run, clear=clear_transients)
    return [
        f"systemd: failed user unit {u} (repo: {_unit_owner_repo(u, run, host)})"
        for u in kept
    ]
