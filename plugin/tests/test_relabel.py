"""Tests for workspace-matching Herdr tab/pane labels and ``agent-ops relabel``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from _dispatch_helpers import claude_screen
from agent_ops import (
    clean,
    cli,
    dispatch_worker,
    divisions,
    herdr_panes,
    interactive_store,
    layout,
    offload,
    offload_guard,
    oversee,
    relabel,
    rotate_herdr,
    route_spawn,
)
from agent_ops.commands import CommandResult, Runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _ok(payload: dict[str, object]) -> CommandResult:
    return CommandResult(0, json.dumps({"result": payload}), "")


def _create_home(
    cmd: list[str],
    workspaces: list[dict[str, object]],
    tabs: list[dict[str, object]],
    panes: list[dict[str, object]],
) -> CommandResult:
    lbl = cmd[cmd.index("--label") + 1]
    workspaces.append({"workspace_id": "wHOME", "label": lbl})
    tabs.append({"tab_id": "wHOME:t1", "workspace_id": "wHOME", "label": "ntw"})
    root = {"workspace_id": "wHOME", "pane_id": "wHOME:p1", "tab_id": "wHOME:t1"}
    panes.append(root)
    tab = {"tab_id": "wHOME:t1", "workspace_id": "wHOME"}
    return _ok({"tab": tab, "root_pane": root})


def _rename_row(
    rows: list[dict[str, object]], key: str, target_id: str, label: str
) -> CommandResult:
    for row in rows:
        if str(row.get(key)) == target_id:
            row["label"] = label
    return _ok({"ok": True})


def _state_runner(
    workspaces: list[dict[str, object]],
    tabs: list[dict[str, object]],
    panes: list[dict[str, object]],
    agents: list[dict[str, object]],
    calls: list[list[str]],
) -> Runner:
    lists = {
        ("workspace", "list"): ("workspaces", workspaces),
        ("tab", "list"): ("tabs", tabs),
        ("pane", "list"): ("panes", panes),
        ("agent", "list"): ("agents", agents),
    }

    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        offset = 2 if len(cmd) >= 2 and cmd[0] == "--machine" else 0
        head = tuple(cmd[offset : offset + 2])
        if head in lists:
            key, rows = lists[head]
            return _ok({key: rows})
        if head == ("tab", "rename"):
            return _rename_row(tabs, "tab_id", cmd[offset + 2], cmd[offset + 3])
        if head == ("pane", "rename"):
            return _rename_row(panes, "pane_id", cmd[offset + 2], cmd[offset + 3])
        if head == ("workspace", "create"):
            return _create_home(cmd, workspaces, tabs, panes)
        return _ok({})

    return run


def test_standing_desk_creation_sleep_and_route_label_tabs_and_panes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "measured-corpus"
    (repo / ".git").mkdir(parents=True)
    divs = divisions.parse_divisions(
        {"books": {"short": "books", "cwd": str(tmp_path), "repos": [str(repo)]}}
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda: divs)
    calls: list[list[str]] = []
    ws_rows: list[dict[str, object]] = []

    def fake(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        head = tuple(cmd[:2])
        if head == ("workspace", "list"):
            return _ok({"workspaces": ws_rows})
        if head == ("agent", "list"):
            return _ok({"agents": []})
        if head == ("workspace", "create"):
            return _ok(
                {
                    "tab": {"tab_id": "wBK:t1", "workspace_id": "wBK"},
                    "root_pane": {
                        "workspace_id": "wBK",
                        "pane_id": "wBK:p1",
                        "tab_id": "wBK:t1",
                    },
                }
            )
        if head == ("tab", "create"):
            return _ok(
                {
                    "tab": {"tab_id": "wBK:t2", "workspace_id": "wBK"},
                    "root_pane": {
                        "workspace_id": "wBK",
                        "pane_id": "wBK:p2",
                        "tab_id": "wBK:t2",
                    },
                }
            )
        return _ok({})

    res = oversee.ensure_oversee(
        oversee.OverseeOptions(division="books", kind="agy"),
        runner=fake,
        configured=divs,
    )
    assert res.label == "books:ovr"
    assert ["tab", "rename", "wBK:t1", "books:ovr"] in calls
    assert ["pane", "rename", "wBK:p1", "books:ovr"] in calls
    assert any(c[:3] == ["agent", "start", "ovr-books"] for c in calls)

    calls.clear()
    _ = rotate_herdr.sleep_workspace(fake, "wBK", "books:ovr", str(tmp_path))
    assert ["pane", "rename", "wBK:p2", "books:ovr"] in calls

    calls.clear()
    spec = route_spawn.RouteSpec("r-1", "Check", "goal", repo, "claude")
    out = route_spawn.spawn_route(fake, spec)
    assert not out.error
    assert ["tab", "rename", "wBK:t1", "books:ovr"] in calls
    assert ["pane", "rename", "wBK:p1", "books:ovr"] in calls


def test_dispatch_and_offload_use_workspace_and_slug_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "epubcheck"
    (repo / ".git").mkdir(parents=True)
    divs = divisions.parse_divisions(
        {"books": {"short": "books", "repos": [str(repo)]}}
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda: divs)

    def _run_dispatch(
        existing: list[dict[str, object]], *, machine: str = ""
    ) -> tuple[dispatch_worker.DispatchResult, list[list[str]]]:
        calls: list[list[str]] = []

        def fake(args: Sequence[str]) -> CommandResult:
            cmd = list(args)
            calls.append(cmd)
            off = 2 if cmd[:1] == ["--machine"] else 0
            head = tuple(cmd[off : off + 2])
            if head == ("agent", "read"):
                return claude_screen(
                    next(
                        (
                            c[off + 3]
                            for c in calls
                            if c[off : off + 2] == ["agent", "prompt"]
                        ),
                        "",
                    )
                )
            if head == ("workspace", "list"):
                return _ok({"workspaces": existing})
            if head == ("workspace", "create"):
                return _ok(
                    {
                        "tab": {"tab_id": "wB:t1", "workspace_id": "wB"},
                        "root_pane": {
                            "workspace_id": "wB",
                            "pane_id": "wB:p1",
                            "tab_id": "wB:t1",
                        },
                    }
                )
            if head == ("tab", "create"):
                return _ok(
                    {
                        "tab": {"tab_id": "wB:t2", "workspace_id": "wB"},
                        "root_pane": {
                            "workspace_id": "wB",
                            "pane_id": "wB:p2",
                            "tab_id": "wB:t2",
                        },
                    }
                )
            return _ok({})

        opts = dispatch_worker.DispatchOptions(
            str(repo),
            "Run checks",
            "investigate",
            "claude",
            name="workshop-epubcheck",
            machine=machine,
        )
        return dispatch_worker.dispatch_worker(opts, runner=fake), calls

    sole, sole_calls = _run_dispatch([])
    assert not sole.error
    assert sole.agent.startswith("ao-workshop-epubcheck-")
    assert ["tab", "rename", "wB:t1", "books:ao"] in sole_calls
    assert ["pane", "rename", "wB:p1", "books:ao"] in sole_calls

    second, second_calls = _run_dispatch([{"workspace_id": "wB", "label": "books:ao"}])
    assert not second.error
    tab_cmd = next(c for c in second_calls if c[:2] == ["tab", "create"])
    assert tab_cmd[tab_cmd.index("--label") + 1] == "books:ao-workshop-epubcheck"
    assert ["pane", "rename", "wB:p2", "books:ao-workshop-epubcheck"] in second_calls

    host = offload.OffloadHost(
        name="legion",
        enabled=True,
        ssh_host="legion",
        herdr_machine="legion",
        cpu_cores=8,
        ram_gb=32,
        repo_root="/remote/repo",
        workload_classes=("investigate",),
        keep_warm_repos=False,
        sync_on_dispatch=False,
    )
    monkeypatch.setattr(offload, "load_hosts", lambda: (host,))
    monkeypatch.setattr(
        offload,
        "placement",
        lambda *_a, **_k: offload.Placement(host, "/remote/repo", "", True),
    )
    monkeypatch.setattr(offload_guard, "master_error", lambda *_a: "")
    remote, remote_calls = _run_dispatch(
        [{"workspace_id": "wB", "label": "books:ao"}], machine="legion"
    )
    assert not remote.error
    rtab = next(
        c for c in remote_calls if c[:4] == ["--machine", "legion", "tab", "create"]
    )
    assert rtab[rtab.index("--label") + 1] == "books:ao-workshop-epubcheck"
    assert [
        "--machine",
        "legion",
        "pane",
        "rename",
        "wB:p2",
        "books:ao-workshop-epubcheck",
    ] in remote_calls


def test_relabel_dry_run_apply_idempotency_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspaces: list[dict[str, object]] = [
        {"workspace_id": "wOV", "label": "oversee"},
        {"workspace_id": "wBO", "label": "books:ovr"},
        {"workspace_id": "wBA", "label": "books:ao"},
        {"workspace_id": "wSE", "label": "series-eng:ao"},
        {"workspace_id": "wHF", "label": "hh-finance:ao"},
        {"workspace_id": "wME", "label": "workbench"},
    ]
    tabs: list[dict[str, object]] = [
        {"tab_id": "wOV:t1", "workspace_id": "wOV", "label": "oversee"},
        {"tab_id": "wBO:t1", "workspace_id": "wBO", "label": "projects"},
        {"tab_id": "wBO:t2", "workspace_id": "wBO", "label": "int:api-design"},
        {"tab_id": "wBA:t1", "workspace_id": "wBA", "label": "workshop"},
        {"tab_id": "wSE:t1", "workspace_id": "wSE", "label": "annotated"},
        {"tab_id": "wSE:t2", "workspace_id": "wSE", "label": "annotated"},
        {"tab_id": "wHF:t1", "workspace_id": "wHF", "label": "amazon:u1"},
        {"tab_id": "wHF:t2", "workspace_id": "wHF", "label": "amazon:u2"},
        {"tab_id": "wME:t1", "workspace_id": "wME", "label": "editor"},
    ]
    panes: list[dict[str, object]] = [
        {"pane_id": "wOV:p1", "workspace_id": "wOV", "tab_id": "wOV:t1"},
        {"pane_id": "wBO:p1", "workspace_id": "wBO", "tab_id": "wBO:t1"},
        {
            "pane_id": "wBO:p2",
            "workspace_id": "wBO",
            "tab_id": "wBO:t2",
            "label": "int:api-design",
        },
        {
            "pane_id": "wBA:p1",
            "workspace_id": "wBA",
            "tab_id": "wBA:t1",
            "label": "workshop",
        },
        {
            "pane_id": "wSE:p1",
            "workspace_id": "wSE",
            "tab_id": "wSE:t1",
            "label": "annotated",
        },
        {"pane_id": "wSE:p2", "workspace_id": "wSE", "tab_id": "wSE:t1"},
        {
            "pane_id": "wSE:p3",
            "workspace_id": "wSE",
            "tab_id": "wSE:t2",
            "label": "annotated",
        },
        {"pane_id": "wHF:p1", "workspace_id": "wHF", "tab_id": "wHF:t1"},
        {"pane_id": "wHF:p2", "workspace_id": "wHF", "tab_id": "wHF:t2"},
        {
            "pane_id": "wME:p1",
            "workspace_id": "wME",
            "tab_id": "wME:t1",
            "label": "editor",
        },
    ]
    agents: list[dict[str, object]] = [
        {"name": "oversee", "pane_id": "wOV:p1", "workspace_id": "wOV"},
        {"name": "ovr-books", "pane_id": "wBO:p1", "workspace_id": "wBO"},
        {"name": "ao-workshop-corpus-6510", "pane_id": "wBA:p1", "workspace_id": "wBA"},
        {
            "name": "ao-annotated-appendix-d400",
            "pane_id": "wSE:p1",
            "workspace_id": "wSE",
        },
        {
            "name": "ao-annotated-appendix-e511",
            "pane_id": "wSE:p3",
            "workspace_id": "wSE",
        },
        {"name": "ar-679b-ao-build-strict", "pane_id": "wHF:p1", "workspace_id": "wHF"},
        {"name": "ar-679b-ao-verify", "pane_id": "wHF:p2", "workspace_id": "wHF"},
    ]
    calls: list[list[str]] = []
    runner = _state_runner(workspaces, tabs, panes, agents, calls)

    dry = relabel.run_relabel(runner, apply=False, state_dir=tmp_path)
    assert not dry.applied
    assert not any(c[1] in ("rename", "close") for c in calls)
    by_target = {(c.kind, c.target_id): c.desired for c in dry.changes}
    assert by_target[("pane", "wOV:p1")] == "oversee"
    assert ("tab", "wOV:t1") not in by_target
    assert by_target[("tab", "wBO:t1")] == "books:ovr"
    assert by_target[("tab", "wBO:t2")] == "books:ovr-int-api-design"
    assert by_target[("tab", "wBA:t1")] == "books:ao"
    assert by_target[("tab", "wSE:t1")] == "series-eng:ao-annotated-appendix"
    assert by_target[("pane", "wSE:p2")] == "series-eng:ao-annotated-appendix-2"
    assert by_target[("tab", "wSE:t2")] == "series-eng:ao-annotated-appendix-2"
    assert by_target[("tab", "wHF:t1")] == "hh-finance:ao-ao-build-strict"
    assert by_target[("tab", "wHF:t2")] == "hh-finance:ao-ao-verify"
    assert ("tab", "wME:t1") not in by_target
    assert ("pane", "wME:p1") not in by_target

    applied = relabel.run_relabel(runner, apply=True, state_dir=tmp_path)
    assert (applied.applied, applied.errors) == (True, ())
    assert not any(
        c[:2] in (["pane", "close"], ["tab", "close"], ["agent", "rename"])
        for c in calls
    )
    second = relabel.run_relabel(runner, apply=False, state_dir=tmp_path)
    assert second.changes == ()

    parsed_json = json.loads(relabel.format_relabel(dry, json_out=True))
    assert (parsed_json["applied"], len(parsed_json["changes"])) == (
        False,
        len(dry.changes),
    )

    monkeypatch.setattr(relabel, "make_runner", lambda *_a, **_k: runner)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-1")
    assert cli.main(["relabel"]) == 0
    assert "all managed tabs and panes already match" in capsys.readouterr().out
    assert cli.main(["relabel", "--apply"]) == 1
    assert "worker sessions cannot run" in capsys.readouterr().err


def test_oversee_focus_layout_and_protection_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspaces: list[dict[str, object]] = [
        {"workspace_id": "wOV", "label": "oversee"},
        {"workspace_id": "wBO", "label": "books:ovr"},
    ]
    tabs: list[dict[str, object]] = [
        {"tab_id": "wOV:t1", "workspace_id": "wOV", "label": "projects"},
        {"tab_id": "wBO:t1", "workspace_id": "wBO", "label": "projects"},
        {"tab_id": "wBO:t2", "workspace_id": "wBO", "label": "books:ovr-int-pair"},
    ]
    panes: list[dict[str, object]] = [
        {"pane_id": "wOV:p1", "workspace_id": "wOV", "tab_id": "wOV:t1"},
        {"pane_id": "wBO:p1", "workspace_id": "wBO", "tab_id": "wBO:t1"},
        {
            "pane_id": "wBO:p2",
            "workspace_id": "wBO",
            "tab_id": "wBO:t2",
            "label": "books:ovr-int-pair",
        },
    ]
    agents: list[dict[str, object]] = [
        {"name": "oversee", "pane_id": "wOV:p1", "workspace_id": "wOV"},
        {"name": "ovr-books", "pane_id": "wBO:p1", "workspace_id": "wBO"},
    ]
    calls: list[list[str]] = []
    runner = _state_runner(workspaces, tabs, panes, agents, calls)

    dry_layout = layout.apply_layout(
        layout.LayoutOptions(dry_run=True), runner=runner, configured={}
    )
    assert not dry_layout.relabel.applied
    assert any(
        c.target_id == "wBO:t1" and c.desired == "books:ovr"
        for c in dry_layout.relabel.changes
    )
    assert not any(c[:2] == ["tab", "rename"] for c in calls)

    res = oversee.ensure_oversee(
        oversee.OverseeOptions(focus=True),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=runner,
        move_fn=lambda _ws, _sock: None,
        configured={},
    )
    assert res.action == "running"
    assert ["tab", "rename", "wOV:t1", "oversee"] in calls
    assert ["tab", "rename", "wBO:t1", "books:ovr"] in calls
    assert ["workspace", "focus", "wOV"] in calls

    socket_path = str(tmp_path / "herdr.sock")
    monkeypatch.setenv("HERDR_SOCKET_PATH", socket_path)
    moves: list[tuple[str, int, str]] = []
    lay = layout.apply_layout(
        layout.LayoutOptions(ensure_home=True),
        runner=runner,
        move_fn=lambda ws, index, sock: moves.append((ws, index, sock)),
        configured={},
    )
    assert (lay.home_created, lay.relabel.applied, lay.moves) == (True, True, 1)
    assert moves == [("wHOME", 1, socket_path)]
    assert ["tab", "rename", "wHOME:t1", "~"] in calls
    assert ["pane", "rename", "wHOME:p1", "~"] in calls

    assert herdr_panes.is_int_pane(panes[2], {"wBO:t2": "books:ovr-int-pair"})
    assert rotate_herdr.list_workspace_panes(runner, "wBO") == ["wBO:p1"]

    gen_ws = [{"workspace_id": "wG", "label": "oversee:ao"}]
    gen_tabs = [
        {"tab_id": "wG:t1", "workspace_id": "wG", "label": "projects"},
        {"tab_id": "wG:t2", "workspace_id": "wG", "label": "oversee:ao-audit"},
    ]
    gen_panes = [
        {
            "pane_id": "wG:p1",
            "workspace_id": "wG",
            "tab_id": "wG:t1",
            "agent_status": "done",
        },
        {
            "pane_id": "wG:p2",
            "workspace_id": "wG",
            "tab_id": "wG:t2",
            "agent_status": "done",
        },
    ]
    c_calls: list[list[str]] = []
    c_runner = _state_runner(gen_ws, gen_tabs, gen_panes, [], c_calls)
    cleaned = clean.run_clean(
        clean.CleanOptions(), now=100.0, runner=c_runner, state_dir=tmp_path
    )
    assert cleaned.closed_panes == ("wG:p2",)
    assert divisions.is_interactive_label("books:ovr-int-pair")
    assert interactive_store.is_interactive_label("books:ovr-int-pair")

    m_calls: list[list[str]] = []
    m_runner = _state_runner(
        [{"workspace_id": "wL", "label": "books:ao"}],
        [{"tab_id": "wL:t1", "workspace_id": "wL", "label": "workshop"}],
        [
            {
                "pane_id": "wL:p1",
                "workspace_id": "wL",
                "tab_id": "wL:t1",
                "label": "workshop",
            }
        ],
        [],
        m_calls,
    )
    m_res = relabel.run_relabel(m_runner, apply=True, machine="legion")
    assert (m_res.applied, m_res.errors) == (True, ())
    assert ["--machine", "legion", "tab", "rename", "wL:t1", "books:ao"] in m_calls
    assert ["--machine", "legion", "pane", "rename", "wL:p1", "books:ao"] in m_calls
