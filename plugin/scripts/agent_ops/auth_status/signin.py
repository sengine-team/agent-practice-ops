"""Open one Herdr tab per needed login and run the login command in it. No agent."""

from __future__ import annotations

import json
import os
import shlex
import socket
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner

LOCAL = "local"
URGENT_WORKSPACE = "URGENT-agent-login"
LOGIN = {
    "codex": "codex login",
    "claude": "claude auth login",
    "antigravity": "agy login",
    "grok": "grok login",
}
# Logins whose browser callback goes to localhost need a device code on another host.
REMOTE_LOGIN = {"codex": "codex login --device-auth"}
BUTTON = "signin"


def login_command(target: str, provider: str) -> str:
    """The login command for ``provider``, over ``ssh -t`` unless ``target`` is local."""
    login = LOGIN.get(provider, f"{provider} login")
    if target == LOCAL:
        return login
    return f"ssh -t {shlex.quote(target)} {REMOTE_LOGIN.get(provider, login)}"


def _result(stdout: str) -> JsonObject:
    raw = loads_object(stdout)
    res = raw.get("result") if raw is not None else None
    return res if isinstance(res, JsonObject) else JsonObject()


def _text(obj: object, key: str) -> str:
    value = obj.get(key) if isinstance(obj, JsonObject) else None
    return value if isinstance(value, str) else ""


def _root(stdout: str) -> tuple[str, str]:
    root = _result(stdout).get("root_pane")
    return _text(root, "workspace_id"), _text(root, "pane_id")


def _workspace(herdr: Runner) -> tuple[str, str]:
    """The URGENT workspace id, plus its fresh root pane when it was just made."""
    listed = _result(herdr(["workspace", "list"]).stdout).get("workspaces")
    for row in listed if is_list(listed) else []:
        if _text(row, "label") == URGENT_WORKSPACE and _text(row, "workspace_id"):
            return _text(row, "workspace_id"), ""
    made = herdr(["workspace", "create", "--label", URGENT_WORKSPACE, "--focus"])
    return _root(made.stdout)


def move_to_top(ws: str, herdr: Runner) -> str:
    """Put ``ws`` first in Herdr's sidebar; returns an error string, empty on success."""
    path = os.environ.get("HERDR_SOCKET_PATH", "") or _text(
        loads_object(herdr(["status", "server", "--json"]).stdout), "socket"
    )
    if not path:
        return "Herdr socket not found"
    params = {"workspace_id": ws, "insert_index": 0}
    body = {"id": "auth-signin-top", "method": "workspace.move", "params": params}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(3)
            conn.connect(path)
            conn.sendall((json.dumps(body) + "\n").encode())
            _ = conn.recv(4096)
    except OSError as exc:
        return str(exc)
    return ""


def open_logins(
    needs: Mapping[str, Sequence[str]],
    targets: Mapping[str, str],
    herdr: Runner,
    to_top: Callable[[str], None],
) -> int:
    """Run each login in its own tab of the URGENT workspace; 1 if Herdr refused."""
    ws, spare = _workspace(herdr)
    if not ws:
        return 1
    to_top(ws)
    for host, providers in needs.items():
        for provider in providers:
            label = f"login-{provider}-{host}"
            pane, spare = spare, ""
            if not pane:
                made = herdr(
                    ["tab", "create", "--workspace", ws, "--label", label, "--focus"]
                )
                pane = _root(made.stdout)[1]
            if not pane:
                return 1
            command = login_command(targets.get(host, host), provider)
            _ = herdr(["pane", "run", pane, command])
    _ = herdr(["workspace", "focus", ws])
    return 0


def offer_args(line: str, host: str, provider: str) -> list[str]:
    """A ``systemd-run`` command that shows ``line`` with a Sign in now button.

    It runs as its own transient unit, so it outlives the daily check's service
    while it waits for a click, and opens the login tabs only if the owner clicks.
    """
    notice = shlex.join(
        ["notify-send", "agent-ops", line, f"--action={BUTTON}=Sign in now"]
    )
    signin = shlex.join(
        ["agent-ops", "auth", "signin", "--host", host, "--provider", provider]
    )
    script = f'[ "$({notice})" = {BUTTON} ] && exec {signin}'
    return ["systemd-run", "--user", "--collect", "--quiet", "--", "sh", "-c", script]
