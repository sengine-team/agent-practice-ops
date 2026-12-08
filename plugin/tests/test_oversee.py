"""Tests for the singleton oversee-runs Herdr workspace manager."""

from __future__ import annotations

import json
import socket
import threading
from typing import TYPE_CHECKING

import pytest
from agent_runs import oversee
from agent_runs.commands import CommandResult, Runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _fake_runner(
    responses: dict[tuple[str, ...], str],
    calls: list[list[str]],
) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        for prefix, out in responses.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return CommandResult(0, out, "")
        return CommandResult(0, "{}", "")

    return run


def test_ensure_oversee_starts_workspace_at_top_with_agy_neon() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    runner = _fake_runner(
        {
            ("workspace", "list"): json.dumps(
                {"result": {"workspaces": [{"workspace_id": "w1", "label": "other"}]}}
            ),
            ("agent", "list"): json.dumps({"result": {"agents": []}}),
            ("workspace", "create"): json.dumps(
                {
                    "result": {
                        "root_pane": {"workspace_id": "wOV", "pane_id": "wOV:p1"},
                    }
                }
            ),
        },
        calls,
    )
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(cwd="/tmp/projects"),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=runner,
        move_fn=lambda ws, sock: moved.append((ws, sock)),
    )
    assert res == oversee.OverseeResult("started", "wOV", "wOV:p1", True)
    assert moved == [("wOV", "/tmp/herdr.sock")]
    start_cmd = next(c for c in calls if c[:2] == ["agent", "start"])
    assert start_cmd[:12] == [
        "agent",
        "start",
        "oversee-runs",
        "--kind",
        "agy",
        "--pane",
        "wOV:p1",
        "--",
        "--model",
        "gemini-4-neon-high",
        "--mode",
        "auto",
    ]
    assert start_cmd[12] == "--settings"
    settings = json.loads(start_cmd[13])
    assert "unsandboxed(agent-runs *)" in settings["permissions"]["allow"]
    assert "command(gh release *)" in settings["permissions"]["deny"]
    assert "command(git push --force *)" in settings["permissions"]["deny"]
    assert "command(git push *)" not in settings["permissions"]["allow"]
    assert "command(git commit *)" not in settings["permissions"]["allow"]
    assert any(c[:2] == ["agent", "prompt"] for c in calls)


def test_ensure_oversee_keeps_singleton_and_moves_back_to_top() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    runner = _fake_runner(
        {
            ("workspace", "list"): json.dumps(
                {
                    "result": {
                        "workspaces": [
                            {"workspace_id": "w1", "label": "other"},
                            {"workspace_id": "wOV", "label": "oversee-runs"},
                        ]
                    }
                }
            ),
            ("agent", "list"): json.dumps(
                {
                    "result": {
                        "agents": [
                            {
                                "name": "oversee-runs",
                                "workspace_id": "wOV",
                                "pane_id": "wOV:p1",
                            }
                        ]
                    }
                }
            ),
            ("status", "server"): json.dumps({"socket": "/tmp/s.sock"}),
        },
        calls,
    )
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(focus=True),
        environ={},
        runner=runner,
        move_fn=lambda ws, sock: moved.append((ws, sock)),
    )
    assert res == oversee.OverseeResult("running", "wOV", "wOV:p1", True)
    assert moved == [("wOV", "/tmp/s.sock")]
    assert not any(c[:2] == ["agent", "start"] for c in calls)
    assert ["workspace", "focus", "wOV"] in calls


def test_ensure_oversee_restarts_closed_agent_in_existing_workspace() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    runner = _fake_runner(
        {
            ("workspace", "list"): json.dumps(
                {
                    "result": {
                        "workspaces": [
                            {"workspace_id": "w1", "label": "other"},
                            {"workspace_id": "wOV", "label": "oversee-runs"},
                        ]
                    }
                }
            ),
            ("agent", "list"): json.dumps({"result": {"agents": []}}),
            ("tab", "create"): json.dumps(
                {"result": {"root_pane": {"pane_id": "wOV:p2"}}}
            ),
        },
        calls,
    )
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(kind="codex", cwd="/tmp/projects"),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=runner,
        move_fn=lambda ws, sock: moved.append((ws, sock)),
    )
    assert res == oversee.OverseeResult("restarted", "wOV", "wOV:p2", True)
    assert moved == [("wOV", "/tmp/herdr.sock")]
    assert any(c[:2] == ["tab", "create"] for c in calls)
    start_cmd = next(c for c in calls if c[:2] == ["agent", "start"])
    assert "--no-daemon" in start_cmd
    assert "--approve-for-me" in start_cmd


def test_ensure_oversee_top_only_moves_or_errors() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    runner = _fake_runner(
        {
            ("workspace", "list"): json.dumps(
                {
                    "result": {
                        "workspaces": [
                            {"workspace_id": "wOV", "label": "oversee-runs"},
                        ]
                    }
                }
            ),
        },
        calls,
    )
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(top_only=True),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=runner,
        move_fn=lambda ws, sock: moved.append((ws, sock)),
    )
    assert res == oversee.OverseeResult("top", "wOV", None, False)
    assert moved == []

    missing_runner = _fake_runner(
        {("workspace", "list"): json.dumps({"result": {"workspaces": []}})},
        [],
    )
    with pytest.raises(oversee.OverseeError, match="No oversee-runs workspace"):
        _ = oversee.ensure_oversee(
            oversee.OverseeOptions(top_only=True), environ={}, runner=missing_runner
        )


def test_move_workspace_to_top_sends_socket_move_request(tmp_path: Path) -> None:
    sock_path = tmp_path / "herdr.sock"
    received: list[dict[str, object]] = []
    ready = threading.Event()

    def serve() -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            srv.bind(str(sock_path))
            srv.listen(1)
            ready.set()
            conn, _ = srv.accept()
            with conn:
                line = conn.makefile("r", encoding="utf-8").readline()
                received.append(json.loads(line))
                conn.sendall(b'{"id":"oversee-top","result":{"ok":true}}\n')

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(timeout=2.0)
    oversee.move_workspace_to_top("wOV", str(sock_path))
    thread.join(timeout=2.0)
    assert received == [
        {
            "id": "oversee-top",
            "method": "workspace.move",
            "params": {"workspace_id": "wOV", "insert_index": 0},
        }
    ]
