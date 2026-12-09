"""Herdr workspace/pane query helpers for overseer rotation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.herdr_launch import PermSpec


@dataclass(frozen=True)
class RelaunchSpec:
    ws_id: str
    cwd: str
    target: object
    explicit_kind: str
    use_quota: bool
    permissions: str | PermSpec


def configure_oversee_parser(
    cmd: argparse.ArgumentParser,
    kinds: Sequence[str],
    perm_levels: Sequence[str],
) -> None:
    """Add ``agent-ops oversee`` flags to ``cmd``."""
    _ = cmd.add_argument(
        "division",
        nargs="?",
        default=None,
        help="optional division name, short acronym, or standalone repo (omit for general oversee)",
    )
    _ = cmd.add_argument(
        "--kind",
        choices=kinds,
        default=None,
        help="host kind when starting or restarting (default: division config or agy)",
    )
    _ = cmd.add_argument(
        "--cwd", default=None, help="working directory for the oversee workspace"
    )
    _ = cmd.add_argument(
        "--focus",
        action="store_true",
        help="focus the oversee workspace after ensuring it",
    )
    _ = cmd.add_argument(
        "--top-only",
        action="store_true",
        help="move an existing general oversee workspace to the top without restarting",
    )
    _ = cmd.add_argument(
        "--permissions",
        choices=perm_levels,
        default=None,
        help="override host tool-permission level (default from [permissions] config)",
    )
    _ = cmd.add_argument(
        "--rotate",
        action="store_true",
        help="rotate idle overseers (>=2h) and nudge working ones (>=4h)",
    )
    _ = cmd.add_argument(
        "--force",
        action="store_true",
        help="rotate non-working overseers regardless of age",
    )
    _ = cmd.add_argument(
        "--quota",
        action="store_true",
        help="pick host/model via agent-quota",
    )


def list_workspace_panes(runner: Runner, workspace_id: str) -> list[str]:
    """Return all pane IDs currently belonging to ``workspace_id``."""
    res = runner(["pane", "list"])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    rows = result.get("panes") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return []
    return [
        p
        for row in rows
        if isinstance(row, JsonObject)
        and row.get("workspace_id") == workspace_id
        and isinstance((p := row.get("pane_id")), str)
        and p
    ]


def workspace_status_map(runner: Runner) -> dict[str, tuple[str, str]]:
    """Return ``label -> (workspace_id, agent_status)`` for current Herdr workspaces."""
    res = runner(["workspace", "list"])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    rows = result.get("workspaces") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return {}
    out: dict[str, tuple[str, str]] = {}
    for row in rows:
        if not isinstance(row, JsonObject):
            continue
        label, ws_id = row.get("label"), row.get("workspace_id")
        if isinstance(label, str) and isinstance(ws_id, str):
            out[label] = (ws_id, str(row.get("agent_status") or "unknown"))
    return out


def close_panes(runner: Runner, pane_ids: list[str]) -> None:
    """Best-effort close of superseded panes after a fresh rotated tab launches."""
    for pane_id in pane_ids:
        _ = runner(["pane", "close", pane_id])


def sleep_workspace(runner: Runner, ws_id: str, label: str, cwd: str) -> str:
    """Replace live agent panes in ``ws_id`` with one idle shell tab so the workspace stays open."""
    old_panes = list_workspace_panes(runner, ws_id)
    made = runner(
        [
            "tab",
            "create",
            "--workspace",
            ws_id,
            "--cwd",
            cwd,
            "--label",
            label,
            "--no-focus",
        ]
    )
    data = loads_object(made.stdout) if made.returncode == 0 else None
    result = data.get("result") if data is not None else None
    root = result.get("root_pane") if isinstance(result, JsonObject) else None
    new_pane = str(root.get("pane_id") or "") if isinstance(root, JsonObject) else ""
    if new_pane:
        close_panes(runner, [p for p in old_panes if p != new_pane])
    return new_pane


def pane_context_bytes(runner: Runner, pane_id: str) -> int:
    """Return approximate recent scrollback byte size for ``pane_id``."""
    res = runner(
        ["pane", "read", "--source", "recent-unwrapped", "--format", "text", pane_id]
    )
    return len(res.stdout.encode("utf-8")) if res.returncode == 0 else 0


def agent_turn_counts(runner: Runner) -> dict[str, tuple[str, int]]:
    """Return ``agent_name -> (pane_id, completion_seq)`` from ``herdr agent list``."""
    res = runner(["agent", "list"])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return {}
    out: dict[str, tuple[str, int]] = {}
    for row in rows:
        if not isinstance(row, JsonObject):
            continue
        name, pane_id = row.get("name"), row.get("pane_id")
        seq = row.get("completion_seq")
        if isinstance(name, str) and isinstance(pane_id, str) and isinstance(seq, int):
            out[name] = (pane_id, seq)
    return out
