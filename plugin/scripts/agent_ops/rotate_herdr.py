"""Herdr workspace/pane query helpers for overseer rotation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions, herdr_launch, prompt_snapshot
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
    previous_kind: str = ""
    configured_kind: str | None = None
    explicit_model: str = ""


_OVERSEE_FLAGS = (
    ("--focus", "focus the oversee workspace after ensuring it"),
    (
        "--top-only",
        "move an existing general oversee workspace to the top without restarting",
    ),
    ("--rotate", "rotate eligible overseers and report when a nudge is due"),
    ("--force", "rotate non-working overseers regardless of age"),
    ("--quota", "pick host/model via agent-practice-quota-select"),
)


def configure_oversee_parser(
    cmd: argparse.ArgumentParser, kinds: Sequence[str], perm_levels: Sequence[str]
) -> None:
    """Add ``agent-ops oversee`` flags to ``cmd``."""
    _ = cmd.add_argument("division", nargs="?", default=None, help="division or repo")
    _ = cmd.add_argument("--kind", choices=kinds, default=None, help="host kind")
    _ = cmd.add_argument("--model", default="", help="native model ID")
    _ = cmd.add_argument("--cwd", default=None, help="oversee working directory")
    _ = cmd.add_argument(
        "--permissions", choices=perm_levels, default=None, help="permission level"
    )
    for flag, help_text in _OVERSEE_FLAGS:
        _ = cmd.add_argument(flag, action="store_true", help=help_text)
    _ = cmd.add_argument(
        "--handoff-pane",
        default="",
        metavar="PANE",
        help="rotate only this leader pane after its current handoff",
    )


def _rows(runner: Runner, args: Sequence[str], key: str) -> list[JsonObject]:
    res = runner(args)
    data = loads_object(res.stdout) if res.returncode == 0 else None
    result = data.get("result") if data is not None else None
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def _non_int_panes(
    runner: Runner, workspace_id: str
) -> tuple[list[tuple[JsonObject, str]], dict[str, str]]:
    panes = [
        r
        for r in _rows(runner, ["pane", "list"], "panes")
        if r.get("workspace_id") == workspace_id
    ]
    if not panes:
        return [], {}
    tabs = _rows(runner, ["tab", "list", "--workspace", workspace_id], "tabs")
    tab_labels = {
        str(tid): str(t.get("label", "")) for t in tabs if (tid := t.get("tab_id"))
    }
    int_tabs = {
        tid for tid, lbl in tab_labels.items() if divisions.is_interactive_label(lbl)
    }
    kept = [
        (r, p)
        for r in panes
        if isinstance((p := r.get("pane_id")), str)
        and p
        and str(r.get("tab_id", "")) not in int_tabs
        and not divisions.is_interactive_label(
            str(r.get("tab_label", r.get("label", "")))
        )
    ]
    return kept, tab_labels


def list_workspace_panes(runner: Runner, workspace_id: str) -> list[str]:
    """Return non-interactive pane IDs currently belonging to ``workspace_id``."""
    return [pid for _, pid in _non_int_panes(runner, workspace_id)[0]]


def prune_stale_panes(runner: Runner, ws_id: str, ws_label: str = "") -> list[str]:
    """Close unfocused agent-less stale/bare-shell tabs in an oversee workspace."""
    non_int, tab_labels = _non_int_panes(runner, ws_id)
    if len(non_int) <= 1:
        return []
    live = {
        str(p)
        for a in _rows(runner, ["agent", "list"], "agents")
        if a.get("workspace_id") == ws_id and (p := a.get("pane_id"))
    }
    stale = prompt_snapshot.select_stale_panes(non_int, tab_labels, live, ws_label)
    close_panes(runner, stale)
    return stale


def workspace_status_map(runner: Runner) -> dict[str, tuple[str, str]]:
    """Return ``label -> (workspace_id, agent_status)`` for current Herdr workspaces."""
    out: dict[str, tuple[str, str]] = {}
    for row in _rows(runner, ["workspace", "list"], "workspaces"):
        label, ws_id = row.get("label"), row.get("workspace_id")
        if isinstance(label, str) and isinstance(ws_id, str):
            out[label] = (ws_id, str(row.get("agent_status") or "unknown"))
    return out


def agent_rows(runner: Runner, *, pane_id: str = "") -> list[JsonObject]:
    """Return live Herdr agent rows, limited to one pane when specified."""
    rows = _rows(runner, ["agent", "list"], "agents")
    return [row for row in rows if row.get("pane_id") == pane_id] if pane_id else rows


def close_panes(runner: Runner, pane_ids: list[str]) -> None:
    """Best-effort close of superseded panes after a fresh rotated tab launches."""
    for pane_id in pane_ids:
        _ = runner(["pane", "close", pane_id])


def sleep_workspace(runner: Runner, ws_id: str, label: str, cwd: str) -> str:
    """Replace live agent panes in ``ws_id`` with one idle shell tab so the workspace stays open."""
    old_panes = list_workspace_panes(runner, ws_id)
    head = ["tab", "create", "--workspace", ws_id, "--cwd", cwd]
    made = runner([*head, "--label", label, "--no-focus"])
    data = loads_object(made.stdout) if made.returncode == 0 else None
    result = data.get("result") if data is not None else None
    root = result.get("root_pane") if isinstance(result, JsonObject) else None
    new_pane = str(root.get("pane_id") or "") if isinstance(root, JsonObject) else ""
    if new_pane:
        herdr_launch.label_pane(runner, made.stdout, new_pane, label, rename_tab=False)
        close_panes(runner, [p for p in old_panes if p != new_pane])
    return new_pane
