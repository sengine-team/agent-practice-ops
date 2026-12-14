"""Apply deterministic Herdr sidebar layout via ``workspace.move``."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, herdr_launch, relabel
from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.layout_order import WorkspaceRow as WorkspaceRow
from agent_ops.layout_order import compute_order as compute_order
from agent_ops.oversee_target import (
    OverseeError,
    find_socket,
    herdr_json,
    move_workspace,
)
from agent_ops.relabel import format_relabel

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping


@dataclass(frozen=True)
class LayoutOptions:
    """Options controlling one ``apply_layout`` pass."""

    ensure_home: bool = True
    dry_run: bool = False
    relabel: bool = True
    by_activity: bool = True


@dataclass(frozen=True)
class LayoutResult:
    """Outcome of running ``apply_layout``."""

    order: tuple[str, ...]
    moves: int
    home_created: bool = False
    relabel: relabel.RelabelResult = field(default_factory=relabel.RelabelResult)


def configure_layout_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops layout`` flags on ``cmd``."""
    _ = cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="print the target workspace order without moving anything",
    )
    _ = cmd.add_argument(
        "--no-home",
        action="store_true",
        help="do not auto-create an interactive `~` workspace if missing",
    )


def _list_workspaces(runner: Runner) -> list[WorkspaceRow]:
    data = herdr_json(["workspace", "list"], runner)
    result = data.get("result")
    rows = result.get("workspaces") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return []
    found: list[WorkspaceRow] = []
    for raw in rows:
        if not isinstance(raw, JsonObject):
            continue
        ws_id, label = raw.get("workspace_id"), raw.get("label")
        status = raw.get("agent_status")
        if isinstance(ws_id, str) and ws_id and isinstance(label, str):
            found.append(
                WorkspaceRow(
                    ws_id, label, status if isinstance(status, str) else "unknown"
                )
            )
    return found


def _apply_moves(
    current: list[WorkspaceRow],
    target: list[WorkspaceRow],
    sock: str,
    move_fn: Callable[[str, int, str], None],
) -> int:
    live_ids = [r.workspace_id for r in current]
    moves = 0
    for idx, row in enumerate(target):
        cur_idx = live_ids.index(row.workspace_id)
        if cur_idx != idx:
            move_fn(row.workspace_id, idx, sock)
            live_ids.insert(idx, live_ids.pop(cur_idx))
            moves += 1
    return moves


def _home_pane_id(reply: JsonObject) -> str:
    res = reply.get("result")
    root = res.get("root_pane") if isinstance(res, JsonObject) else None
    pid = root.get("pane_id") if isinstance(root, JsonObject) else None
    return pid if isinstance(pid, str) else ""


def apply_layout(
    opts: LayoutOptions | None = None,
    *,
    runner: Runner | None = None,
    move_fn: Callable[[str, int, str], None] = move_workspace,
    configured: Mapping[str, divisions.Division] | None = None,
) -> LayoutResult:
    """Apply deterministic sidebar ordering and tab/pane relabelling across Herdr."""
    cfg = LayoutOptions() if opts is None else opts
    run_cmd = make_runner("herdr") if runner is None else runner
    loaded = divisions.load_divisions() if configured is None else configured
    current = _list_workspaces(run_cmd)
    home_created = False
    if cfg.ensure_home and not cfg.dry_run and not any(r.label == "~" for r in current):
        cmd = ["workspace", "create", "--cwd", str(Path.home()), "--label", "~"]
        made = herdr_json([*cmd, "--no-focus"], run_cmd)
        herdr_launch.label_pane(
            run_cmd, made, _home_pane_id(made), "~", rename_tab=True
        )
        home_created = True
        current = _list_workspaces(run_cmd)
    target = compute_order(current, loaded, by_activity=cfg.by_activity)
    relabeled = relabel.RelabelResult()
    if cfg.relabel:
        relabeled = relabel.run_relabel(run_cmd, apply=not cfg.dry_run)
    same = [r.workspace_id for r in current] == [r.workspace_id for r in target]
    if cfg.dry_run or same:
        return LayoutResult(tuple(r.label for r in target), 0, home_created, relabeled)
    sock = find_socket(os.environ, run_cmd)
    moves = _apply_moves(current, target, sock, move_fn)
    return LayoutResult(tuple(r.label for r in target), moves, home_created, relabeled)


_AUTO = LayoutOptions(ensure_home=False, relabel=False, by_activity=False)
_AUTO_AFTER = frozenset(
    ["oversee", "dispatch", "dispatch-queue", "tick", "tick-dispatches", "clean"]
) | {"chat"}


def auto_layout(
    runner: Runner | None = None,
    move_fn: Callable[[str, int, str], None] = move_workspace,
    configured: Mapping[str, divisions.Division] | None = None,
) -> int:
    """Reorder workspaces only: no relabel, no ``~``, no focus; never raises."""
    if os.environ.get("AGENT_OPS_NO_AUTO_LAYOUT", "").strip():
        return 0
    try:
        with divisions.file_lock(divisions.state_path() / "locks" / "layout"):
            res = apply_layout(
                _AUTO, runner=runner, move_fn=move_fn, configured=configured
            )
            return res.moves
    except (OverseeError, OSError, ValueError):
        return 0


def settle_layout(args: object, code: int) -> int:
    """Run ``auto_layout`` after a command that may create or adopt a workspace."""
    skip = any(getattr(args, n, False) for n in ("dry_run", "rotate", "handoff_pane"))
    named = getattr(args, "command", "") in _AUTO_AFTER
    allowed = divisions.require_orchestrator(os.environ) is None
    if not skip and named and allowed:
        _ = auto_layout()
    return code


def cmd_layout_args(args: argparse.Namespace) -> int:
    """CLI entry point for ``agent-ops layout``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    opts = LayoutOptions(
        ensure_home=not bool(getattr(args, "no_home", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    try:
        res = apply_layout(opts)
    except OverseeError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 1
    note = " (dry-run)" if opts.dry_run else f" ({res.moves} move(s))"
    _ = sys.stdout.write(f"layout{note}: {', '.join(res.order)}\n")
    if res.relabel.changes or res.relabel.errors:
        _ = sys.stdout.write(f"{format_relabel(res.relabel)}\n")
    return 1 if res.relabel.errors else 0
