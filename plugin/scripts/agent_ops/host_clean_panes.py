"""Closing agentless Herdr panes left in removable or deleted workspaces."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import interactive_store

if TYPE_CHECKING:
    from agent_ops.host_clean_config import (
        HostCleanConfig,
        HostCleanReport,
        HostCleanRunners,
    )
    from agent_ops.jsontypes import JsonObject

_DEAD_STATUSES = frozenset({"", "unknown", "exited", "stopped"})


def _workspace_of(cwd: Path, roots: tuple[Path, ...]) -> Path | None:
    for root in (r for r in roots if cwd.is_relative_to(r)):
        parts = cwd.relative_to(root).parts
        if parts and parts[0].startswith("dispatch-"):
            return root / parts[0]
    return None


def _agentless(row: JsonObject) -> bool:
    status = str(row.get("agent_status") or "")
    return row.get("focused") is not True and status in _DEAD_STATUSES


def _dead_pane_ids(
    run: HostCleanRunners, cfg: HostCleanConfig, ready: set[Path]
) -> list[tuple[str, str]]:
    rows = interactive_store.herdr_rows(run.herdr, ["pane", "list"], "panes")
    found: list[tuple[str, str]] = []
    for row in (r for r in rows or () if _agentless(r)):
        pid, cwd = str(row.get("pane_id") or ""), str(row.get("cwd") or "")
        ws = _workspace_of(Path(cwd), cfg.workspace_roots) if pid and cwd else None
        if ws is not None and (ws in ready or not ws.exists()):
            found.append((pid, cwd))
    return found


def close_panes(
    run: HostCleanRunners, cfg: HostCleanConfig, ready: set[Path], rep: HostCleanReport
) -> None:
    for pid, cwd in _dead_pane_ids(run, cfg, ready):
        if not rep.dry_run:
            done = run.herdr(["pane", "close", pid])
            if done.returncode != 0:
                rep.errors.append(
                    f"pane {pid}: {done.stderr.strip() or 'close failed'}"
                )
                continue
        rep.panes.append(f"{pid} ({cwd})")
