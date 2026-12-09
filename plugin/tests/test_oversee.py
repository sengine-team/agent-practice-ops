"""Tests for the singleton oversee Herdr workspace manager."""

from __future__ import annotations

import configparser
import json
import socket
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import oversee
from agent_ops.commands import CommandResult, Runner

if TYPE_CHECKING:
    from collections.abc import Sequence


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


def _res(**payload: object) -> str:
    return json.dumps({"result": payload})


def test_ensure_oversee_starts_workspace_at_top_with_agy_neon() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(
                workspaces=[{"workspace_id": "w1", "label": "other"}]
            ),
            ("agent", "list"): _res(agents=[]),
            ("workspace", "create"): _res(
                root_pane={"workspace_id": "wOV", "pane_id": "wOV:p1"}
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
    assert " ".join(start_cmd[:8]) == "agent start oversee --kind agy --pane wOV:p1 --"
    assert "--model" in start_cmd
    assert "gemini-4-hydrogen-high" in start_cmd
    assert "--dangerously-skip-permissions" in start_cmd
    settings = json.loads(start_cmd[start_cmd.index("--settings") + 1])
    assert "allow" not in settings["permissions"]
    assert "command(gh release *)" in settings["permissions"]["deny"]
    assert "command(git push --force *)" in settings["permissions"]["deny"]
    assert "command(rm -rf ~ *)" in settings["permissions"]["deny"]
    assert any(c[:2] == ["agent", "prompt"] for c in calls)


def test_ensure_oversee_keeps_singleton_and_moves_back_to_top() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(
                workspaces=[
                    {"workspace_id": "w1", "label": "other"},
                    {"workspace_id": "wOV", "label": "oversee"},
                ]
            ),
            ("agent", "list"): _res(
                agents=[{"name": "oversee", "workspace_id": "wOV", "pane_id": "wOV:p1"}]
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
            ("workspace", "list"): _res(
                workspaces=[
                    {"workspace_id": "w1", "label": "other"},
                    {"workspace_id": "wOV", "label": "oversee"},
                ]
            ),
            ("agent", "list"): _res(agents=[]),
            ("pane", "list"): _res(
                panes=[
                    {"workspace_id": "wOV", "pane_id": "wOV:p1", "tab_id": "wOV:t1"},
                    {"workspace_id": "wOV", "pane_id": "wOV:p9", "tab_id": "wOV:t9"},
                ]
            ),
            ("tab", "list"): _res(
                tabs=[
                    {"workspace_id": "wOV", "tab_id": "wOV:t1", "label": "oversee"},
                    {"workspace_id": "wOV", "tab_id": "wOV:t9", "label": "int:pair"},
                ]
            ),
            ("tab", "create"): _res(root_pane={"pane_id": "wOV:p2"}),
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
    assert ["pane", "close", "wOV:p1"] in calls
    assert ["pane", "close", "wOV:p9"] not in calls
    start_cmd = next(c for c in calls if c[:2] == ["agent", "start"])
    assert "--no-daemon" in start_cmd
    assert "--yolo" in start_cmd


def test_ensure_oversee_top_only_moves_or_errors() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(
                workspaces=[{"workspace_id": "wOV", "label": "oversee"}]
            )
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

    missing_runner = _fake_runner({("workspace", "list"): _res(workspaces=[])}, [])
    with pytest.raises(oversee.OverseeError, match="No oversee workspace"):
        _ = oversee.ensure_oversee(
            oversee.OverseeOptions(top_only=True), environ={}, runner=missing_runner
        )


def test_move_workspace_to_top_sends_socket_move_request() -> None:
    received: list[dict[str, object]] = []
    ready = threading.Event()
    with tempfile.TemporaryDirectory(prefix="ao-") as sock_dir:
        sock_path = Path(sock_dir) / "h.sock"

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
    params = {"workspace_id": "wOV", "insert_index": 0}
    assert received == [
        {"id": "oversee-top", "method": "workspace.move", "params": params}
    ]


def test_dispatch_worker_spawns_into_agent_ops_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_worker

    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    repo = tmp_path / "agent-practice-demo"
    (repo / ".git").mkdir(parents=True)
    _ = (cfg_dir / "config.toml").write_text(
        '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n',
        encoding="utf-8",
    )
    calls: list[list[str]] = []
    pane = {"workspace_id": "wD1", "pane_id": "wD1:p1"}
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(workspaces=[]),
            ("workspace", "create"): _res(root_pane=pane),
        },
        calls,
    )
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Fix flaky test", "investigate", "agy", "flaky"
    )
    res = dispatch_worker.dispatch_worker(opts, runner=runner)
    assert (res.error, res.workspace, res.pane) == ("", "wD1", "wD1:p1")
    assert "ap:ao" in next(c for c in calls if c[:2] == ["workspace", "create"])
    prompt = next(c for c in calls if c[:2] == ["agent", "prompt"])[3]
    assert (prompt.startswith("Read "), prompt.endswith(" and follow it.")) == (
        True,
        True,
    )
    body = Path(prompt.removeprefix("Read ").removesuffix(" and follow it.")).read_text(
        encoding="utf-8"
    )
    assert all(tok in body for tok in ("agent-ops brief add", "Read-only"))
    assert "wait-for-cpu" not in body


def test_oversee_and_division_briefs_require_question_tool() -> None:
    from agent_ops import divisions, oversee_target

    div = divisions.Division(name="agent-practice", short="ap")
    gen = oversee_target.general_target().brief
    div_b = oversee_target.division_brief(div, {"agent-practice": div})
    assert all("ask_question" in b and "AskUserQuestion" in b for b in (gen, div_b))


def test_build_worker_prompts_include_wait_for_cpu(tmp_path: Path) -> None:
    from agent_ops import dispatch_worktree, interactive

    wt = dispatch_worktree.DispatchWorktree("d", "ap", "/r", "/w", "b", "a", "g", 0.0)
    assert all("wait-for-cpu" in dispatch_worktree.build_note(x) for x in (None, wt))
    spec, fn = interactive.InteractiveSpec, interactive.interactive_brief
    assert "wait-for-cpu" in fn(spec(tmp_path, "ap", "ap", "build", "d", "x"), "Fix")
    assert "wait-for-cpu" not in fn(spec(tmp_path, "ap", "ap", "review", "d", "x"), "R")


def test_layout_orders_oversee_tree_home_interactive_and_workers() -> None:
    from agent_ops import divisions, layout

    configured = divisions.parse_divisions(
        {
            "books": {"short": "books"},
            "public-domain": {"short": "pd", "parent": "books"},
            "pdomain": {"short": "pda", "parent": "public-domain"},
            "standard-ebooks": {"short": "seb", "parent": "public-domain"},
            "series-engine": {"short": "se", "parent": "books"},
            "agent-practice": {"short": "ap"},
        }
    )
    raw = (
        "w1/ap:ao/idle w2/immich-config/idle w3/seb:ovr/idle w4/oversee/idle "
        "w5/agent-runs:se-llm/working w6/books:ovr/idle w7/~/unknown w8/ovr:pd/idle "
        "w9/ap:ovr/idle w10/pda:ovr/idle w11/books:ao/idle w12/pd:ao/working "
        "w13/ao/idle w14/misc:ao/done"
    )
    rows = [layout.WorkspaceRow(*tok.split("/")) for tok in raw.split()]
    ordered = layout.compute_order(rows, configured)
    expected = (
        "oversee books:ovr books:ao ovr:pd pd:ao pda:ovr seb:ovr ap:ovr ap:ao "
        "~ immich-config agent-runs:se-llm ao misc:ao"
    )
    assert " ".join(r.label for r in ordered) == expected


def test_oversee_startup_service_waits_for_graphical_session_and_herdr() -> None:
    cfg = configparser.ConfigParser(interpolation=None)
    assert cfg.read(Path(__file__).parents[1] / "systemd/agent-oversee-startup.service")
    assert cfg["Unit"]["After"] == "graphical-session.target"
    assert cfg["Install"]["WantedBy"] == "graphical-session.target"
    cmd = cfg["Service"]["ExecStart"]
    assert "herdr workspace list >/dev/null 2>&1 && break" in cmd
    assert "herdr status server" not in cmd
    assert "exec %h/.local/bin/agent-ops oversee" in cmd
