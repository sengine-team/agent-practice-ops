"""Tests for the singleton oversee Herdr workspace manager."""

from __future__ import annotations

import configparser
import json
import socket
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
    w1 = [{"workspace_id": "w1", "label": "other"}]
    rp = {"workspace_id": "wOV", "pane_id": "wOV:p1"}
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(workspaces=w1),
            ("agent", "list"): _res(agents=[]),
            ("workspace", "create"): _res(root_pane=rp),
        },
        calls,
    )
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(cwd="/tmp/projects"),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=runner,
        move_fn=lambda ws, sock: moved.append((ws, sock)),
    )
    assert (res, moved) == (
        oversee.OverseeResult("started", "wOV", "wOV:p1", True),
        [("wOV", "/tmp/herdr.sock")],
    )
    sc = next(c for c in calls if c[:2] == ["agent", "start"])
    want = ["agent", "start", "oversee", "--kind", "agy", "--pane", "wOV:p1", "--"]
    assert sc[:8] == want
    flags = {"--model", "gemini-4-hydrogen-high", "--dangerously-skip-permissions"}
    assert flags <= set(sc)
    perms = json.loads(sc[sc.index("--settings") + 1])["permissions"]
    assert "allow" not in perms
    denies = {
        "command(gh release *)",
        "command(git push --force *)",
        "command(rm -rf ~ *)",
    }
    assert denies <= set(perms["deny"])
    assert any(c[:2] == ["agent", "prompt"] for c in calls)


def test_ensure_oversee_keeps_singleton_and_moves_back_to_top() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    ws = [
        {"workspace_id": "w1", "label": "other"},
        {"workspace_id": "wOV", "label": "oversee"},
    ]
    ag = [{"name": "oversee", "workspace_id": "wOV", "pane_id": "wOV:p1"}]
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(workspaces=ws),
            ("agent", "list"): _res(agents=ag),
            ("status", "server"): json.dumps({"socket": "/tmp/s.sock"}),
        },
        calls,
    )
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(focus=True),
        environ={},
        runner=runner,
        move_fn=lambda ws_, sock: moved.append((ws_, sock)),
    )
    assert (res, moved) == (
        oversee.OverseeResult("running", "wOV", "wOV:p1", True),
        [("wOV", "/tmp/s.sock")],
    )
    assert not any(c[:2] == ["agent", "start"] for c in calls)
    assert ["workspace", "focus", "wOV"] in calls


def test_ensure_oversee_restarts_closed_agent_in_existing_workspace() -> None:
    calls: list[list[str]] = []
    moved: list[tuple[str, str]] = []
    ws = [
        {"workspace_id": "w1", "label": "other"},
        {"workspace_id": "wOV", "label": "oversee"},
    ]
    ps = [
        {"workspace_id": "wOV", "pane_id": "wOV:p1", "tab_id": "wOV:t1"},
        {"workspace_id": "wOV", "pane_id": "wOV:p9", "tab_id": "wOV:t9"},
    ]
    ts = [
        {"workspace_id": "wOV", "tab_id": "wOV:t1", "label": "oversee"},
        {"workspace_id": "wOV", "tab_id": "wOV:t9", "label": "int:pair"},
    ]
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(workspaces=ws),
            ("agent", "list"): _res(agents=[]),
            ("pane", "list"): _res(panes=ps),
            ("tab", "list"): _res(tabs=ts),
            ("tab", "create"): _res(root_pane={"pane_id": "wOV:p2"}),
        },
        calls,
    )
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(kind="codex", cwd="/tmp/projects"),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=runner,
        move_fn=lambda ws_, sock: moved.append((ws_, sock)),
    )
    assert (res, moved) == (
        oversee.OverseeResult("restarted", "wOV", "wOV:p2", True),
        [("wOV", "/tmp/herdr.sock")],
    )
    assert any(c[:2] == ["tab", "create"] for c in calls)
    assert ["pane", "close", "wOV:p1"] in calls
    assert ["pane", "close", "wOV:p9"] not in calls
    assert {"--no-daemon", "--yolo"} <= set(
        next(c for c in calls if c[:2] == ["agent", "start"])
    )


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
    assert (res, moved) == (oversee.OverseeResult("top", "wOV", None, False), [])

    missing_runner = _fake_runner({("workspace", "list"): _res(workspaces=[])}, [])
    with pytest.raises(oversee.OverseeError, match="No oversee workspace"):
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
    want = {
        "id": "oversee-top",
        "method": "workspace.move",
        "params": {"workspace_id": "wOV", "insert_index": 0},
    }
    assert received == [want]


def test_dispatch_worker_spawns_into_agent_ops_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_worker

    cfg_dir = tmp_path / "config/agent-ops"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    repo = tmp_path / "agent-practice-demo"
    (repo / ".git").mkdir(parents=True)
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg_dir / "config.toml").write_text(toml, encoding="utf-8")
    calls: list[list[str]] = []
    rp1 = {"workspace_id": "wD1", "pane_id": "wD1:p1"}
    runner = _fake_runner(
        {
            ("workspace", "list"): _res(workspaces=[]),
            ("workspace", "create"): _res(root_pane=rp1),
        },
        calls,
    )
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Fix flaky test", "investigate", "agy", "flaky"
    )
    res = dispatch_worker.dispatch_worker(opts, runner=runner)
    assert (res.error, res.workspace, res.pane) == ("", "wD1", "wD1:p1")
    assert "ap:ao" in next(c for c in calls if c[:2] == ["workspace", "create"])
    p = next(c for c in calls if c[:2] == ["agent", "prompt"])[3]
    assert (p.startswith("Read "), p.endswith(" and follow it.")) == (True, True)
    body = Path(p.removeprefix("Read ").removesuffix(" and follow it.")).read_text(
        "utf-8"
    )
    assert (
        "agent-ops brief add" in body,
        "Read-only" in body,
        "wait-for-cpu" in body,
    ) == (
        True,
        True,
        False,
    )

    fail_calls: list[list[str]] = []
    rp2 = {"workspace_id": "wD2", "pane_id": "wD2:p1"}

    def fail_start(args: Sequence[str]) -> CommandResult:
        fail_calls.append(list(args))
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(0, _res(workspaces=[]), "")
        if head == ("workspace", "create"):
            return CommandResult(0, _res(root_pane=rp2), "")
        if head == ("agent", "start"):
            return CommandResult(1, "", "start boom")
        return CommandResult(0, "{}", "")

    bad = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(repo), "Fix", "investigate", "agy", "bad"),
        runner=fail_start,
    )
    assert ("start boom" in bad.error, ["pane", "close", "wD2:p1"] in fail_calls) == (
        True,
        True,
    )


def test_ensure_oversee_per_division_lock_prevents_concurrent_duplicate_launch() -> (
    None
):
    from agent_ops import divisions

    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    in_start, release = threading.Event(), threading.Event()
    agents: list[dict[str, str]] = []
    start_count = 0
    ws_ap = [{"workspace_id": "wAP", "label": "ap:ovr"}]
    rp_ap = {"workspace_id": "wAP", "pane_id": "wAP:p2"}

    def racing(args: Sequence[str]) -> CommandResult:
        nonlocal start_count
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(0, _res(workspaces=ws_ap), "")
        if head == ("agent", "list"):
            return CommandResult(0, _res(agents=list(agents)), "")
        if head == ("tab", "create"):
            return CommandResult(0, _res(root_pane=rp_ap), "")
        if head == ("agent", "start"):
            start_count += 1
            in_start.set()
            assert release.wait(timeout=2.0)
            agents.append(
                {"name": "ovr-ap", "workspace_id": "wAP", "pane_id": "wAP:p2"}
            )
        return CommandResult(0, _res(), "")

    results: list[oversee.OverseeResult] = []
    opts = oversee.OverseeOptions(division="ap", cwd="/tmp")

    def go() -> None:
        results.append(oversee.ensure_oversee(opts, runner=racing, configured=divs))

    t1, t2 = threading.Thread(target=go), threading.Thread(target=go)
    t1.start()
    assert in_start.wait(timeout=2.0)
    t2.start()
    release.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)
    assert (start_count, sorted(r.action for r in results)) == (
        1,
        ["restarted", "running"],
    )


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
    specs = (
        ("ap:ao", "idle"),
        ("immich-config", "idle"),
        ("seb:ovr", "idle"),
        ("oversee", "idle"),
        ("agent-runs:se-llm", "working"),
        ("books:ovr", "idle"),
        ("~", "unknown"),
        ("ovr:pd", "idle"),
        ("ap:ovr", "idle"),
        ("pda:ovr", "idle"),
        ("books:ao", "idle"),
        ("pd:ao", "working"),
        ("ao", "idle"),
        ("misc:ao", "done"),
    )
    rows = [
        layout.WorkspaceRow(f"w{i}", lbl, st) for i, (lbl, st) in enumerate(specs, 1)
    ]
    want = (
        "oversee books:ovr books:ao ovr:pd pd:ao pda:ovr seb:ovr "
        "ap:ovr ap:ao ~ immich-config agent-runs:se-llm ao misc:ao"
    )
    assert " ".join(r.label for r in layout.compute_order(rows, configured)) == want


def test_oversee_startup_service_waits_for_graphical_session_and_herdr() -> None:
    cfg = configparser.ConfigParser(interpolation=None)
    unit = Path(__file__).parents[1] / "systemd/agent-oversee-startup.service"
    assert cfg.read(unit)
    want = "graphical-session.target"
    assert (cfg["Unit"]["After"], cfg["Install"]["WantedBy"]) == (want, want)
    cmd = cfg["Service"]["ExecStart"]
    assert "herdr workspace list >/dev/null 2>&1 && break" in cmd
    assert "herdr status server" not in cmd
    assert "exec %h/.local/bin/agent-ops oversee" in cmd
