"""Low-level Herdr CLI and Unix-socket helpers for the oversee-runs workspace."""

from __future__ import annotations

import json
import socket
from typing import TYPE_CHECKING

from agent_runs import herdr_launch
from agent_runs.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_runs.commands import CommandResult, Runner

WORKSPACE_LABEL = "oversee-runs"
AGENT_NAME = "oversee-runs"
DEFAULT_AGY_MODEL = "gemini-4-neon-high"
_SOCKET_TIMEOUT_S = 5.0
_BRIEF = (
    "You are the singleton cross-project oversee-runs session. Read the "
    "oversee-runs skill. Run `agent-runs status --json`, `agent-runs list`, "
    "and `collie walky who --json`. Always brief the owner by project, run "
    "title, and concise description (never bare r-... IDs), track all active "
    "project `route` sessions, present one prioritized inbox of open owner "
    "decisions, relay owner answers via WalkyTalky, and kick off new project "
    "runs via start-project-run when asked."
)


class OverseeError(RuntimeError):
    """Raised when Herdr cannot create, restart, or move oversee-runs."""


def herdr(args: Sequence[str], runner: Runner) -> CommandResult:
    """Run ``herdr`` and raise ``OverseeError`` on non-zero exit."""
    res = runner(args)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
        raise OverseeError(f"herdr {' '.join(args[:2])} failed: {detail}")
    return res


def herdr_json(args: Sequence[str], runner: Runner) -> JsonObject:
    """Run ``herdr`` and decode its JSON object output."""
    res = herdr(args, runner)
    parsed = loads_object(res.stdout)
    if parsed is None:
        raise OverseeError(f"herdr {' '.join(args[:2])} returned unreadable JSON")
    return parsed


def find_socket(environ: Mapping[str, str], runner: Runner) -> str:
    """Return the active Herdr Unix socket path."""
    env_path = environ.get("HERDR_SOCKET_PATH", "").strip()
    if env_path:
        return env_path
    data = herdr_json(["status", "server", "--json"], runner)
    sock = data.get("socket")
    if isinstance(sock, str) and sock.strip():
        return sock.strip()
    raise OverseeError("Herdr socket path not found; is the Herdr server running?")


def move_workspace_to_top(workspace_id: str, socket_path: str) -> None:
    """Move ``workspace_id`` to index 0 via Herdr's ``workspace.move`` socket API."""
    payload = (
        json.dumps(
            {
                "id": "oversee-top",
                "method": "workspace.move",
                "params": {"workspace_id": workspace_id, "insert_index": 0},
            }
        )
        + "\n"
    ).encode()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(_SOCKET_TIMEOUT_S)
            conn.connect(socket_path)
            conn.sendall(payload)
            raw = conn.makefile("r", encoding="utf-8").readline()
    except OSError as exc:
        raise OverseeError(f"Herdr socket move failed: {exc}") from exc
    reply = loads_object(raw)
    if reply is None:
        raise OverseeError("Herdr socket returned an unreadable workspace.move reply")
    err_obj = reply.get("error")
    if isinstance(err_obj, JsonObject):
        raise OverseeError(str(err_obj.get("message") or err_obj))


def find_workspace(runner: Runner) -> tuple[str | None, int | None]:
    """Return ``(workspace_id, index)`` for the ``oversee-runs`` workspace."""
    data = herdr_json(["workspace", "list"], runner)
    result = data.get("result")
    rows = result.get("workspaces") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return None, None
    for index, raw in enumerate(rows):
        if isinstance(raw, JsonObject) and raw.get("label") == WORKSPACE_LABEL:
            ws_id = raw.get("workspace_id")
            if isinstance(ws_id, str) and ws_id:
                return ws_id, index
    return None, None


def find_live_agent(runner: Runner) -> tuple[str | None, str | None]:
    """Return ``(workspace_id, pane_id)`` when ``oversee-runs`` is alive."""
    data = herdr_json(["agent", "list"], runner)
    result = data.get("result")
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return None, None
    for raw in rows:
        if not isinstance(raw, JsonObject) or raw.get("name") != AGENT_NAME:
            continue
        ws_id = raw.get("workspace_id")
        pane_id = raw.get("pane_id")
        if isinstance(ws_id, str) and ws_id:
            return ws_id, pane_id if isinstance(pane_id, str) else None
    return None, None


def _root_pane(data: JsonObject) -> str:
    result = data.get("result")
    root = result.get("root_pane") if isinstance(result, JsonObject) else None
    pane_id = root.get("pane_id") if isinstance(root, JsonObject) else None
    if isinstance(pane_id, str) and pane_id:
        return pane_id
    raise OverseeError("herdr did not return result.root_pane.pane_id")


def _workspace_id(data: JsonObject) -> str:
    result = data.get("result")
    if isinstance(result, JsonObject):
        root = result.get("root_pane")
        for obj in (root, result):
            if isinstance(obj, JsonObject):
                ws_id = obj.get("workspace_id")
                if isinstance(ws_id, str) and ws_id:
                    return ws_id
    raise OverseeError("herdr did not return result.root_pane.workspace_id")


def create_or_reopen(
    ws_id: str | None, target_cwd: str, runner: Runner
) -> tuple[str, str, str]:
    """Create the ``oversee-runs`` workspace or add a fresh tab to an existing one."""
    if ws_id is None:
        created = herdr_json(
            [
                "workspace",
                "create",
                "--cwd",
                target_cwd,
                "--label",
                WORKSPACE_LABEL,
                "--no-focus",
            ],
            runner,
        )
        return _workspace_id(created), _root_pane(created), "started"
    tab = herdr_json(
        [
            "tab",
            "create",
            "--workspace",
            ws_id,
            "--cwd",
            target_cwd,
            "--label",
            WORKSPACE_LABEL,
            "--no-focus",
        ],
        runner,
    )
    return ws_id, _root_pane(tab), "restarted"


def launch_agent(
    ws_id: str,
    pane_id: str,
    kind: str,
    runner: Runner,
    *,
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS,
) -> herdr_launch.LaunchResult:
    """Tag metadata, start ``oversee-runs``, approve folder trust, and brief."""
    for target_kind, target_id in (("workspace", ws_id), ("pane", pane_id)):
        _ = runner(
            [
                target_kind,
                "report-metadata",
                "--source",
                "agent-runs",
                "--token",
                f"role={WORKSPACE_LABEL}",
                target_id,
            ]
        )
    launched = herdr_launch.start_agent(
        runner,
        herdr_launch.LaunchOptions(
            name=AGENT_NAME,
            kind=kind,
            pane=pane_id,
            approve_trust=True,
            use_default_agy_model=True,
            permissions=herdr_launch.as_perm_spec(permissions, default_role="oversee"),
        ),
    )
    if launched.error:
        raise OverseeError(launched.error)
    if not launched.waiting_on_prompt:
        _ = herdr(["agent", "prompt", AGENT_NAME, _BRIEF], runner)
    return launched
