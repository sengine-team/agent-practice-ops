"""Tests for receipt-based ``agent-ops clean``, live child detection, and ``--force``."""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    clean,
    clean_cli,
    clean_receipt,
    dispatch_worktree_store,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _git(cwd: Path, *args: str) -> str:
    cfg = (
        "user.name=t",
        "user.email=t@example.invalid",
        "commit.gpgsign=false",
        "core.hooksPath=/dev/null",
    )
    cmd = ["git", *(x for c in cfg for x in ("-c", c)), "-C", str(cwd), *args]
    return subprocess.run(
        cmd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _worktree(st_dir: Path, root: Path, did: str) -> Path:
    wt = root / ".worktrees" / f"dispatch-{did}"
    wt.mkdir(parents=True)
    _ = _git(wt, "init", "-q")
    _ = (wt / "README.md").write_text("base\n", "utf-8")
    _ = _git(wt, "add", "README.md")
    _ = _git(wt, "commit", "-q", "-m", "base")
    rec = dispatch_worktree_store.DispatchWorktree(
        did,
        "agent-practice",
        str(root),
        str(wt),
        f"dispatch/{did}",
        _git(wt, "rev-parse", "HEAD"),
        f"ao-{did}",
        1000.0,
        "active",
    )
    dispatch_worktree_store.upsert_record(rec, st_dir)
    return wt


def _write_launch(
    st_dir: Path, did: str, pane: str, agent: str, machine: str = ""
) -> None:
    folder = st_dir / "dispatches"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "dispatch_id": did,
        "division": "agent-practice",
        "repo": "/tmp/repo",
        "mode": "investigate",
        "agent": agent,
        "agent_kind": "agy",
        "model": "gemini-4-neon-high",
        "pane": pane,
        "machine": machine,
    }
    _ = (folder / f"{did}.json").write_text(json.dumps(payload), "utf-8")


def _brief(
    did: str, sev: str = "info", title: str = "Done", summary: str = "OK"
) -> None:
    _ = briefs.add_brief(
        briefs.BriefInput("agent-practice", title, summary, sev, run_id=did)
    )


@dataclass
class _Herdr:
    panes: list[dict[str, object]]
    agents: list[dict[str, object]] = field(default_factory=list)
    proc_info: dict[str, dict[str, object]] = field(default_factory=dict)
    closed: list[str] = field(default_factory=list)
    workspaces: list[dict[str, object]] = field(
        default_factory=lambda: [{"workspace_id": "wAO", "label": "ap:ao"}]
    )

    def __call__(self, args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("pane", "close"):
            self.closed.append(args[2])
            return CommandResult(0, "{}", "")
        if head == ("agent", "read"):
            return CommandResult(0, "ready\n", "")
        if head == ("pane", "process-info") and "--pane" in args:
            info = self.proc_info.get(args[args.index("--pane") + 1])
            return CommandResult(
                0, json.dumps({"result": {"process_info": info} if info else {}}), ""
            )
        lists: dict[tuple[str, ...], dict[str, object]] = {
            ("workspace", "list"): {"workspaces": self.workspaces},
            ("pane", "list"): {"panes": self.panes},
            ("agent", "list"): {"agents": self.agents},
        }
        return CommandResult(0, json.dumps({"result": lists.get(head, {})}), "")


@dataclass
class _MultiHerdr:
    local: _Herdr
    remotes: dict[str, _Herdr]
    down: set[str] = field(default_factory=set)
    seen: list[str] = field(default_factory=list)
    closed: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str]) -> CommandResult:
        if args[:1] != ["--machine"]:
            if tuple(args[:2]) == ("pane", "close"):
                self.closed.append(("local", args[2]))
            return self.local(args)
        machine, rest = args[1], args[2:]
        self.seen.append(machine)
        if machine in self.down or machine not in self.remotes:
            return CommandResult(1, "", "ssh unreachable")
        if tuple(rest[:2]) == ("pane", "close"):
            self.closed.append((machine, rest[2]))
        return self.remotes[machine](rest)


def _pane(
    pid: str,
    *,
    status: str = "done",
    cwd: str = "",
    focused: bool = False,
    ws: str = "wAO",
) -> dict[str, object]:
    row: dict[str, object] = {
        "workspace_id": ws,
        "pane_id": pid,
        "agent_status": status,
        "focused": focused,
    }
    if cwd:
        row["cwd"] = cwd
    return row


def _proc(pid: int, name: str, argv: list[str] | None = None) -> dict[str, object]:
    if argv is None:
        return {"pid": pid, "name": name}
    return {"pid": pid, "name": name, "argv": argv, "cmdline": " ".join(argv)}


def _run(
    herdr: _Herdr | _MultiHerdr,
    st_dir: Path,
    now: float = 1000.0,
    opts: clean.CleanOptions | None = None,
) -> clean.CleanResult:
    return clean.run_clean(
        opts or clean.CleanOptions(), now=now, runner=herdr, state_dir=st_dir
    )


def test_clean_holds_non_worktree_dispatch_on_transient_done_until_manual_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir = tmp_path / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    _write_launch(st_dir, "d-agy-1", "wAO:p-agy", "ao-investigate-1")
    herdr = _Herdr(
        [_pane("wAO:p-agy")], [{"pane_id": "wAO:p-agy", "name": "ao-investigate-1"}]
    )
    first = _run(herdr, st_dir)
    assert (first.closed_panes, first.held_panes) == ((), ("wAO:p-agy",))
    assert first.held_lines == ("skipped wAO:p-agy (missing completion receipt)",)
    _ = briefs.auto_brief_on_stop(
        {"AGENT_OPS_DISPATCH_ID": "d-agy-1", "AGENT_OPS_DIVISION": "agent-practice"}
    )
    _brief("d-agy-1", "decision", "Need decision", "Choice A or B")
    second = _run(herdr, st_dir, 1010.0)
    assert (second.closed_panes, second.held_panes) == ((), ("wAO:p-agy",))
    _brief("d-agy-1", "info", "Investigation done", "Summary")
    third = _run(herdr, st_dir, 1020.0)
    assert (third.closed_panes, third.held_panes) == (("wAO:p-agy",), ())


def test_clean_holds_active_worktree_with_only_decision_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = _worktree(st_dir, root, "d-dec")
    _ = (wt / "README.md").write_text("committed\n", "utf-8")
    _ = _git(wt, "commit", "-q", "-am", "done")
    _brief("d-dec", "decision", "Charter decision", "Added module")
    herdr = _Herdr(
        [_pane("wAO:p-dec", cwd=str(wt))],
        [{"pane_id": "wAO:p-dec", "name": "ao-d-dec"}],
    )
    held = _run(herdr, st_dir)
    assert held.closed_panes == ()
    assert held.held_lines == ("skipped wAO:p-dec (missing completion receipt)",)
    _brief("d-dec", "info", "CI passed", "All green")
    assert _run(herdr, st_dir, 1005.0).closed_panes == ("wAO:p-dec",)


def test_clean_holds_pane_with_live_child_process_and_ignores_mcp_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = _worktree(st_dir, root, "d-proc")
    _brief("d-proc", "info", "CI passed", "Done")
    docgraph = [
        "bash",
        "/home/ntw/.local/bin/docgraph-host",
        "agent-practice-docs",
        "mcp",
    ]
    mcp_only = {
        "shell_pid": 100,
        "foreground_process_group_id": 200,
        "foreground_processes": [
            _proc(200, "agy", ["agy"]),
            _proc(201, "bash", docgraph),
            _proc(202, "bwrap", ["/usr/bin/bwrap", "agent-practice-docs", "mcp"]),
        ],
    }
    with_pytest = {
        **mcp_only,
        "foreground_processes": [
            *mcp_only["foreground_processes"],
            _proc(203, "pytest", ["pytest", "-q"]),
        ],
    }
    herdr = _Herdr(
        [_pane("wAO:p-proc", cwd=str(wt))],
        [{"pane_id": "wAO:p-proc", "name": "ao-d-proc"}],
        {"wAO:p-proc": with_pytest},
    )
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-proc") is True
    held = _run(herdr, st_dir)
    assert held.closed_panes == ()
    assert held.held_lines == (
        "skipped wAO:p-proc (live background task or child process)",
    )
    herdr.proc_info["wAO:p-proc"] = mcp_only
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-proc") is False
    assert _run(herdr, st_dir, 1005.0).closed_panes == ("wAO:p-proc",)


def test_clean_force_bypasses_receipt_and_dirty_holds_but_keeps_focused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    dirty = _worktree(st_dir, root, "d-force")
    _ = (dirty / "README.md").write_text("unsaved\n", "utf-8")
    focused_wt = _worktree(st_dir, root, "d-focus")
    herdr = _Herdr(
        [
            _pane("wAO:p-force", cwd=str(dirty)),
            _pane("wAO:p-focus", cwd=str(focused_wt), focused=True),
        ],
        [
            {"pane_id": "wAO:p-force", "name": "ao-d-force"},
            {"pane_id": "wAO:p-focus", "name": "ao-d-focus"},
        ],
    )
    normal = _run(herdr, st_dir)
    assert normal.closed_panes == ()
    assert normal.held_lines == ("skipped wAO:p-force (uncommitted worktree changes)",)
    forced = _run(herdr, st_dir, 1005.0, clean.CleanOptions(force=True))
    assert forced.closed_panes == ("wAO:p-force",)
    assert forced.closure_lines == ("closed wAO:p-force (forced: agent status done)",)


def test_clean_cli_reports_skipped_reasons_and_accepts_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = tmp_path
    for var in (
        "AGENT_RUNS_UNIT",
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_OPS_MODE",
        "AGENT_RUNS_MODE",
    ):
        monkeypatch.delenv(var, raising=False)
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    assert (parser.parse_args([]).force, parser.parse_args(["--force"]).force) == (
        False,
        True,
    )
    held_lines = (
        "skipped wAO:p1 (missing completion receipt)",
        "skipped wAO:p2 (uncommitted worktree changes)",
    )
    fake_res = clean.CleanResult(
        (), (), held_panes=("wAO:p1", "wAO:p2"), held_lines=held_lines
    )
    monkeypatch.setattr(clean, "run_clean", lambda _opts: fake_res)
    rc, out = (
        clean_cli.cmd_clean_args(parser.parse_args(["--dry-run"])),
        capsys.readouterr().out,
    )
    assert (rc, "skipped 2 pane(s)" in out) == (0, True)
    assert all(f"clean: {line}" in out for line in held_lines)


def test_clean_ignores_agent_mcp_helpers_and_zombies_but_holds_real_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt_done, wt_dirty = (
        _worktree(st_dir, root, "d-done-mcp"),
        _worktree(st_dir, root, "d-dirty-mcp"),
    )
    _ = (wt_dirty / "README.md").write_text("dirty\n", "utf-8")
    for did in ("d-done-mcp", "d-dirty-mcp"):
        _brief(did, "info", "CI passed", "Done")
    helpers = [
        _proc(200, "claude", ["claude"]),
        _proc(201, "omarchy-agent-a"),
        _proc(202, "python3", ["python3", "/cfg/agent-knowledge/mcp/run.py"]),
        _proc(203, "node-MainThread", ["node", "/proj/browser-driver/dist/mcp.js"]),
        _proc(204, "uv", ["uv", "tool", "uvx", "--from", "git+https://x", "se-mcp"]),
        _proc(205, "python", ["/cache/bin/python", "/cache/bin/series-engine-mcp"]),
    ]

    def info(*extra: dict[str, object]) -> dict[str, object]:
        return {
            "shell_pid": 100,
            "foreground_process_group_id": 200,
            "foreground_processes": [*helpers, *extra],
        }

    rows = (
        ("wAO:p-done", wt_done, False, "ao-d-done-mcp", {}),
        ("wAO:p-dirty", wt_dirty, False, "ao-d-dirty-mcp", {}),
        ("wAO:p-focus", wt_done, True, "ao-d-done-mcp", {}),
        ("wAO:p-int", wt_done, False, "ao-d-done-mcp", {"tab_label": "int:pair"}),
        ("wAO:p-ovr", wt_done, False, "ovr-ap", {}),
        ("wAO:p-oversee", wt_done, False, "oversee", {}),
        ("wAO:p-pytest", wt_done, False, "ao-d-done-mcp", {}),
        ("wAO:p-ruff", wt_done, False, "ao-d-done-mcp", {}),
    )
    uv_p = _proc(
        206,
        "uv",
        ["uv", "run", "--project", "..", "--locked", "pytest", "/cfg/mcp/run.py"],
    )
    sh_c = _proc(207, "bash", ["bash", "-c", "python3 /cfg/mcp/run.py"])
    herdr = _Herdr(
        [_pane(p, cwd=str(w), focused=f) | ex for p, w, f, _, ex in rows],
        [{"pane_id": p, "name": who} for p, _, _, who, _ in rows],
        {
            "wAO:p-done": info(),
            "wAO:p-dirty": info(),
            "wAO:p-pytest": info(uv_p),
            "wAO:p-ruff": info(sh_c),
        },
    )
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-done") is False
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-pytest") is True
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-ruff") is True
    for extra in (
        _proc(208, "python3", ["python3", "tests/test_mcp_server.py"]),
        _proc(209, "vitest", ["vitest", "run", "/proj/browser-driver/dist/mcp.js"]),
        _proc(210, "bash", ["bash", "-lc", "python3 /cfg/mcp/run.py"]),
    ):
        herdr.proc_info["wAO:p-check"] = info(extra)
        assert clean_receipt.pane_has_live_children(herdr, "wAO:p-check") is True
    res = _run(herdr, st_dir)
    assert res.closed_panes == ("wAO:p-done",)
    assert res.held_lines == (
        "skipped wAO:p-dirty (uncommitted worktree changes)",
        "skipped wAO:p-pytest (live background task or child process)",
        "skipped wAO:p-ruff (live background task or child process)",
    )


def test_clean_sweeps_offload_herdr_machines_with_same_safety_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, cfg_dir = tmp_path / "agent-ops", tmp_path / "cfg" / "agent-practice"
    cfg_dir.mkdir(parents=True)
    cfg = (
        '[[offload]]\nname = "desk-a"\nenabled = true\nssh_host = "desk.example"\n'
        'herdr_machine = "m-desk"\nworkspace_root = "/srv/offload"\n'
        '[[offload]]\nname = "desk-b"\nenabled = true\nherdr_machine = "m-desk"\n'
        'workspace_root = "/srv/alt"\n'
        '[[offload]]\nname = "nossh"\nenabled = true\nherdr_machine = "m-nossh"\n'
        'workspace_root = "/srv/nossh"\n'
        '[[offload]]\nname = "off-box"\nenabled = false\nssh_host = "off.example"\n'
        'herdr_machine = "m-off"\n'
        '[[offload]]\nname = "down-box"\nenabled = true\nssh_host = "down.example"\n'
        'herdr_machine = "m-down"\n'
    )
    _ = (cfg_dir / "host.toml").write_text(cfg, encoding="utf-8")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    dids = "d-loc d-rem-ok d-rem-dirty d-rem-busy d-rem-ssherr d-rem-root d-nossh"
    for did in dids.split():
        _brief(did)
    _write_launch(st_dir, "d-loc", "w4:p1", "ao-local")
    _write_launch(st_dir, "d-rem-root", "w4:p9", "ao-r9", machine="desk-b")
    idle_path = st_dir / "clean-idle.json"
    _ = idle_path.write_text(
        json.dumps([{"pane_id": "m-down/w9:p1", "since": 500.0, "seq": 1}]), "utf-8"
    )
    specs = (
        ("w4:p1", "done", False, "/srv/offload/dispatch-d-rem-ok", "w4"),
        ("w4:p2", "done", False, "/srv/offload/dispatch-d-rem-nobrief", "w4"),
        ("w4:p3", "done", False, "/home/u", "w4"),
        ("w4:p4", "done", False, "/srv/offload/dispatch-d-rem-busy", "w4"),
        ("w4:p5", "working", False, "/srv/offload/dispatch-d-rem-ok", "w4"),
        ("w4:p6", "done", True, "/srv/offload/dispatch-d-rem-ok", "w4"),
        ("w4:p7", "idle", False, "/home/u/repo/.worktrees/dispatch-d-rem-idle", "w4"),
        ("w4:p8", "done", False, "/srv/offload/dispatch-d-rem-ssherr", "w4"),
        ("w4:p9", "done", False, "/srv/offload", "w4"),
        ("w1:p1", "done", False, "/home/u", "w1"),
    )
    agents: list[dict[str, object]] = [
        {"pane_id": f"w4:p{i}", "name": f"ao-r{i}"} for i in range(1, 10)
    ]
    agents[2]["foreground_cwd"] = "/srv/alt/dirty-wt"
    busy = {"shell_pid": 10, "foreground_process_group_id": 20}
    busy["foreground_processes"] = [_proc(21, "pytest", ["pytest"])]
    ws = [{"workspace_id": "w1", "label": "~"}, {"workspace_id": "w4", "label": "s:ao"}]
    rem_p = [_pane(p, status=st, focused=f, cwd=c, ws=w) for p, st, f, c, w in specs]
    rem_herdr = _Herdr(rem_p, agents, {"w4:p4": busy}, workspaces=ws)
    ns_p = [_pane("w4:p1", cwd="/srv/nossh/dispatch-d-nossh", ws="w4")]
    ns_herdr = _Herdr(ns_p, [{"pane_id": "w4:p1", "name": "ao-ns"}], workspaces=ws[1:])
    loc = _Herdr([_pane("w4:p1")], [{"pane_id": "w4:p1", "name": "ao-local"}])
    multi = _MultiHerdr(loc, {"m-desk": rem_herdr, "m-nossh": ns_herdr}, {"m-down"})
    ssh_cmds: list[str] = []

    def fake_ssh(_host: str, cmd: str) -> CommandResult:
        ssh_cmds.append(cmd)
        if "dirty-wt" in cmd:
            return CommandResult(0, " M file.py\n", "")
        rc = 255 if "d-rem-ssherr" in cmd else 0
        return CommandResult(rc, "", "ssh timeout" if rc else "")

    monkeypatch.setattr(clean_cli, "ssh_run", fake_ssh)
    want = ("w4:p1", "m-desk/w4:p1", "m-desk/w4:p9")
    dry = _run(multi, st_dir, 1000.0, clean.CleanOptions(dry_run=True))
    assert (dry.closed_panes, multi.closed, "m-off" in multi.seen) == (want, [], False)
    assert all("'/srv/offload'" not in c for c in ssh_cmds)
    res = _run(multi, st_dir)
    assert (res.closed_panes, res.skipped_errors) == (want, ())
    assert multi.closed == [
        ("local", "w4:p1"),
        ("m-desk", "w4:p1"),
        ("m-desk", "w4:p9"),
    ]
    assert set(res.held_lines) == {
        "skipped m-desk/w4:p2 (missing completion receipt)",
        "skipped m-desk/w4:p3 (uncommitted worktree changes)",
        "skipped m-desk/w4:p4 (live background task or child process)",
        "skipped m-desk/w4:p8 (uncommitted worktree changes)",
        "skipped m-nossh/w4:p1 (uncommitted worktree changes)",
    }
    tracked = {row["pane_id"] for row in json.loads(idle_path.read_text("utf-8"))}
    assert {"m-down/w9:p1", "m-desk/w4:p7"} <= tracked
    forced = set(
        _run(multi, st_dir, 1005.0, clean.CleanOptions(force=True)).closed_panes
    )
    assert {"m-desk/w4:p2", "m-desk/w4:p3"} <= forced
    assert not ({"m-desk/w4:p5", "m-desk/w4:p6", "m-desk/w1:p1"} & forced)
