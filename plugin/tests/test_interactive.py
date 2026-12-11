"""Tests for interactive dispatch tabs, 2h idle sweep, and garden surfacing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean, dispatch_cli, dispatch_worker, garden, interactive
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


def _stub(replies: dict[tuple[str, ...], CommandResult], calls: list[list[str]]):
    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        for pfx, res in replies.items():
            if tuple(cmd[: len(pfx)]) == pfx:
                return res
        return CommandResult(0, "{}", "")

    return run


def _ok(payload: dict[str, object]) -> CommandResult:
    return CommandResult(0, json.dumps({"result": payload}), "")


def _root(ws: str, pid: str) -> CommandResult:
    return _ok({"root_pane": {"workspace_id": ws, "pane_id": pid}})


def _sess(
    slug: str, pid: str, ts: float, hp: Path, who: str = "", n: float | None = None
):
    ws, ag = pid.split(":")[0], who or f"a-{slug}"
    return interactive.InteractiveSession(
        slug, f"int:{slug}", "ap", ws, pid, ag, "/r", "build", ts, str(hp), n
    )


def _pane(pid: str, lbl: str, st: str, foc: bool = False) -> dict[str, object]:
    ws = pid.split(":")[0]
    row = {"workspace_id": ws, "pane_id": pid, "label": lbl}
    return {**row, "agent_status": st, "focused": foc}


def test_dispatch_interactive_and_missing_ovr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, state = tmp_path / "cfg/agent-ops", tmp_path / "st/agent-ops"
    cfg.mkdir(parents=True)
    for k, v in (("XDG_CONFIG_HOME", "cfg"), ("XDG_STATE_HOME", "st")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    repo = tmp_path / "agent-practice-demo"
    (repo / ".git").mkdir(parents=True)
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg / "config.toml").write_text(toml, encoding="utf-8")
    calls: list[list[str]] = []
    ws_ok = _ok({"workspaces": [{"workspace_id": "wO", "label": "ap:ovr"}]})
    rep = {
        ("workspace", "list"): ws_ok,
        ("tab", "create"): _root("wO", "wO:p2"),
        ("notification", "show"): CommandResult(1, "", "off"),
    }
    parser = argparse.ArgumentParser()
    dispatch_cli.configure_dispatch_parser(parser, ("agy", "claude"))
    assert parser.parse_args([str(repo), "Pair", "--interactive"]).interactive is True
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Pair API", "review", "agy", "API Design!", interactive=True
    )
    res = dispatch_worker.dispatch_worker(opts, runner=_stub(rep, calls))
    assert (res.error, res.workspace, res.pane) == ("", "wO", "wO:p2")
    tab = next(c for c in calls if c[:2] == ["tab", "create"])
    assert {"wO", "int:api-design", "AGENT_OPS_INTERACTIVE=1"} <= set(tab)
    assert "AGENT_OPS_INTERACTIVE_SLUG=api-design" in tab
    note = next(c for c in calls if c[:2] == ["notification", "show"])
    assert note[:5] == ["notification", "show", "--sound", "request", "--body"]
    assert note[-1] == "int:api-design"
    p3 = next(c for c in calls if c[:2] == ["agent", "prompt"])[3]
    body = Path(p3.removeprefix("Read ").removesuffix(" and follow it.")).read_text(
        "utf-8"
    )
    assert all(tok in body for tok in ("ask_question", "AskUserQuestion"))
    assert "herdr notification show --sound request" in body
    assert "handoff-int-api-design.md" in body
    s0 = interactive.load_sessions(state)[0]
    assert (s0.tab_label, s0.pane_id, s0.nudged_at) == ("int:api-design", "wO:p2", None)
    c2: list[list[str]] = []
    c3: list[list[str]] = []
    r2 = {
        ("workspace", "list"): _ok({"workspaces": []}),
        ("workspace", "create"): _root("wN", "wN:p1"),
        ("tab", "create"): _root("wN", "wN:p2"),
    }
    spec = interactive.InteractiveSpec(tmp_path, "pd", "pd", "build", "d1", "My_Repo")
    assert interactive.open_interactive_pane(_stub(r2, c2), spec) == ("wN", "wN:p2", "")
    assert any(c[:2] == ["workspace", "create"] and "pd:ovr" in c for c in c2)
    assert any(c[:2] == ["tab", "create"] and "int:my_repo" in c for c in c2)
    assert ["pane", "close", "wN:p1"] in c2
    r3 = {**r2, ("tab", "create"): CommandResult(1, "", "boom")}
    err = interactive.open_interactive_pane(_stub(r3, c3), spec)[2]
    assert err.startswith("could not open")
    assert ["pane", "close", "wN:p1"] in c3


def test_sweep_interactive_nudge_handoff_grace(tmp_path: Path) -> None:
    base, hpath = 10_000.0, interactive.handoff_path
    h_r, h_g = hpath("ready", state_dir=tmp_path), hpath("grace", state_dir=tmp_path)
    h_r.parent.mkdir(parents=True, exist_ok=True)
    _ = h_r.write_text("# Ready handoff\nNext: ship\n", encoding="utf-8")
    for args in (
        ("fresh", "wO:p2", base - 600.0, hpath("fresh", state_dir=tmp_path), "", None),
        ("nudge", "wO:p3", base - 7300.0, hpath("nudge", state_dir=tmp_path), "", None),
        ("ready", "wO:p4", base - 7300.0, h_r, "", None),
        ("grace", "wO:p5", base - 8000.0, h_g, "", base - 700.0),
        ("focused", "wO:p6", base - 7300.0, h_r, "", None),
        ("leader", "wO:p1", base - 9000.0, h_r, "ovr-ap", None),
    ):
        interactive.record_session(_sess(*args), state_dir=tmp_path)
    panes = [
        _pane("wO:p1", "ap:ovr", "idle"),
        _pane("wO:p2", "int:fresh", "idle"),
        _pane("wO:p3", "int:nudge", "idle"),
        _pane("wO:p4", "int:ready", "done"),
        _pane("wO:p5", "int:grace", "idle"),
        _pane("wO:p6", "int:focused", "done", True),
    ]
    ags = [{"name": "ovr-ap", "pane_id": "wO:p1", "agent_status": "idle"}]
    calls: list[list[str]] = []
    rep = {
        ("pane", "list"): _ok({"panes": panes}),
        ("agent", "list"): _ok({"agents": ags}),
    }
    res = interactive.sweep_interactive_tabs(
        _stub(rep, calls), now=base, state_dir=tmp_path
    )
    assert (res.nudged, res.closed_panes) == (("a-nudge",), ("wO:p4", "wO:p5"))
    assert all(["pane", "close", p] not in calls for p in ("wO:p1", "wO:p6"))
    assert any(c[:3] == ["agent", "prompt", "a-nudge"] for c in calls)
    assert (h_r.is_file(), h_g.is_file()) == (True, True)
    rem = {s.slug: s for s in interactive.load_sessions(tmp_path)}
    want_keys = {"fresh", "nudge", "focused", "leader"}
    assert (set(rem), rem["nudge"].nudged_at) == (want_keys, base)


def test_clean_and_garden_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = tmp_path / "st/agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    h_done = interactive.handoff_path("done-tab", state_dir=st)
    h_done.parent.mkdir(parents=True, exist_ok=True)
    _ = h_done.write_text("# Need OAuth sign-off\nDetails\n", encoding="utf-8")
    _ = interactive.handoff_path("empty", state_dir=st).write_text(" \n", "utf-8")
    interactive.record_session(_sess("done-tab", "wPD:p2", 100.0, h_done), state_dir=st)
    p = [_pane("wPD:p1", "pd:ovr", "exited"), _pane("wPD:p2", "int:done-tab", "exited")]
    ws = _ok({"workspaces": [{"workspace_id": "wPD", "label": "pd:ovr"}]})
    calls: list[list[str]] = []
    rep = {
        ("workspace", "list"): ws,
        ("pane", "list"): _ok({"panes": p}),
        ("agent", "list"): _ok({"agents": []}),
    }
    run = _stub(rep, calls)
    dry = clean.run_clean(
        clean.CleanOptions(dry_run=True), now=500.0, runner=run, state_dir=st
    )
    assert dry.closed_panes == ("wPD:p2",)
    assert not any(c[:2] == ["pane", "close"] for c in calls)
    real = clean.run_clean(clean.CleanOptions(), now=500.0, runner=run, state_dir=st)
    assert real.closed_panes == ("wPD:p2",)
    assert ["pane", "close", "wPD:p2"] in calls
    assert ["pane", "close", "wPD:p1"] not in calls
    assert h_done.is_file()
    assert interactive.load_sessions(st) == []
    found = interactive.scan_unfinished_handoffs(st)
    assert len(found) == 1
    assert f"interactive: unfinished handoff done-tab ({h_done})" in found[0]
    assert "Need OAuth sign-off" in found[0]

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        return _ok({"agents": []}) if argv[0] == "herdr" else CommandResult(0, "", "")

    no, g_opts = tmp_path / "none", garden.GardenOptions(since="1h", repos=())
    digest = garden.run_garden(
        g_opts, now=2000.0, events_path=no, nightly_dir=no, exec_fn=fake_exec
    )
    assert any("interactive: unfinished handoff done-tab" in f for f in digest.findings)
