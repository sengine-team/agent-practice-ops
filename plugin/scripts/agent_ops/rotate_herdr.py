"""Herdr workspace/pane query helpers for overseer rotation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    from agent_ops.commands import Runner


@dataclass(frozen=True)
class RelaunchSpec:
    ws_id: str
    cwd: str
    target: object
    explicit_kind: str
    use_quota: bool
    permissions: object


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
        help="pick host/model via agent-practice-quota-select",
    )


def _rows(runner: Runner, args: Sequence[str], key: str) -> list[JsonObject]:
    res = runner(args)
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def list_workspace_panes(runner: Runner, workspace_id: str) -> list[str]:
    """Return non-interactive pane IDs currently belonging to ``workspace_id``."""
    panes = [
        r
        for r in _rows(runner, ["pane", "list"], "panes")
        if r.get("workspace_id") == workspace_id
    ]
    if not panes:
        return []
    int_tabs = {
        t.get("tab_id")
        for t in _rows(runner, ["tab", "list", "--workspace", workspace_id], "tabs")
        if str(t.get("label") or "").startswith("int:")
    }
    return [
        p
        for r in panes
        if isinstance((p := r.get("pane_id")), str)
        and p
        and r.get("tab_id") not in int_tabs
        and not str(r.get("tab_label") or r.get("label") or "").startswith("int:")
    ]


def workspace_status_map(runner: Runner) -> dict[str, tuple[str, str]]:
    """Return ``label -> (workspace_id, agent_status)`` for current Herdr workspaces."""
    out: dict[str, tuple[str, str]] = {}
    for row in _rows(runner, ["workspace", "list"], "workspaces"):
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
