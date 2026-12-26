"""Tests for interactive dispatch tabs, safe cleanup, and garden surfacing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import clean, dispatch_cli, dispatch_worker, garden, interactive
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence


def _stub(replies: dict[tuple[str, ...], CommandResult], calls: list[list[str]]):
    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        for pfx, res in replies.items():
            if tuple(cmd[: len(pfx)]) == pfx:
                return res
        if tuple(cmd[:2]) == ("agent", "read"):
            return CommandResult(0, "───\n> \n───\n", "")
        if tuple(cmd[:2]) == ("agent", "get"):
            return _ok({"agent": {"agent_status": "working"}})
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
    assert {"wO", "ap:ovr-int-api-design", "AGENT_OPS_INTERACTIVE=1"} <= set(tab)
    assert ["pane", "rename", "wO:p2", "ap:ovr-int-api-design"] in calls
    assert "AGENT_OPS_INTERACTIVE_SLUG=api-design" in tab
    note = next(c for c in calls if c[:2] == ["notification", "show"])
    want = ["notification", "show", "ap:ovr-int-api-design", "--sound", "request"]
    assert note[:6] == [*want, "--body"]
    p3 = next(c for c in calls if c[:2] == ["agent", "prompt"])[3]
    body = Path(p3.removeprefix("Read ").removesuffix(" and follow it.")).read_text(
        "utf-8"
    )
    assert all(tok in body for tok in ("ask_question", "AskUserQuestion"))
    assert 'herdr notification show "ap:ovr-int-api-design" --sound request' in body
    assert "handoff-int-api-design.md" in body
    s0 = interactive.load_sessions(state)[0]
    assert (s0.tab_label, s0.pane_id, s0.nudged_at) == (
        "ap:ovr-int-api-design",
        "wO:p2",
        None,
    )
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
    assert any(c[:2] == ["tab", "create"] and "pd:ovr-int-my_repo" in c for c in c2)
    assert ["pane", "rename", "wN:p2", "pd:ovr-int-my_repo"] in c2
    assert ["pane", "close", "wN:p1"] in c2
    r3 = {**r2, ("tab", "create"): CommandResult(1, "", "boom")}
    err = interactive.open_interactive_pane(_stub(r3, c3), spec)[2]
    assert err.startswith("could not open")
    assert ["pane", "close", "wN:p1"] in c3


@pytest.mark.parametrize(
    ("status", "has_handoff"), [("idle", True), ("done", True), ("idle", False)]
)
def test_clean_preserves_old_live_interactive_build(
    tmp_path: Path, status: str, has_handoff: bool
) -> None:
    handoff = interactive.handoff_path("ready", state_dir=tmp_path)
    body = "# Ready handoff\nNext: ship\n"
    if has_handoff:
        handoff.parent.mkdir(parents=True)
        _ = handoff.write_text(body, encoding="utf-8")
    sess = _sess("ready", "wO:p2", 100.0, handoff)
    interactive.record_session(sess, state_dir=tmp_path)
    calls: list[list[str]] = []
    ws = [{"workspace_id": "wO", "label": "ap:ovr"}]
    rep = {
        ("workspace", "list"): _ok({"workspaces": ws}),
        ("pane", "list"): _ok({"panes": [_pane(sess.pane_id, sess.tab_label, status)]}),
        ("agent", "list"): _ok({"agents": []}),
    }
    res = clean.run_clean(now=10_000.0, runner=_stub(rep, calls), state_dir=tmp_path)
    assert res.closed_panes == ()
    assert all(c[:2] not in (["pane", "close"], ["agent", "prompt"]) for c in calls)
    assert interactive.load_sessions(tmp_path) == [sess]
    assert handoff.read_text("utf-8") == body if has_handoff else not handoff.exists()


def test_clean_and_garden_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = tmp_path / "st/agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    h_done = interactive.handoff_path("done-tab", state_dir=st)
    h_done.parent.mkdir(parents=True, exist_ok=True)
    _ = h_done.write_text("# Need OAuth sign-off\nDetails\n", encoding="utf-8")
    _ = interactive.handoff_path("empty", state_dir=st).write_text(" \n", "utf-8")
    pairs = (("done-tab", "wPD:p2"), ("stopped", "wPD:p3"), ("focused", "wPD:p4"))
    for slug, pid in (*pairs, ("missing", "wPD:p5")):
        interactive.record_session(_sess(slug, pid, 100.0, h_done), state_dir=st)
    p = [
        _pane("wPD:p1", "pd:ovr", "exited"),
        _pane("wPD:p2", "int:done-tab", "exited"),
        _pane("wPD:p3", "int:stopped", "stopped"),
        _pane("wPD:p4", "int:focused", "exited", True),
    ]
    ws = _ok({"workspaces": [{"workspace_id": "wPD", "label": "pd:ovr"}]})
    calls: list[list[str]] = []
    rep = {("workspace", "list"): ws, ("pane", "list"): _ok({"panes": p})}
    rep[("agent", "list")] = _ok({"agents": []})
    run = _stub(rep, calls)
    dry_o = clean.CleanOptions(dry_run=True)
    dry = clean.run_clean(dry_o, now=500.0, runner=run, state_dir=st)
    assert dry.closed_panes == ("wPD:p2", "wPD:p3")
    assert not any(c[:2] == ["pane", "close"] for c in calls)
    assert len(interactive.load_sessions(st)) == 4
    real = clean.run_clean(clean.CleanOptions(), now=500.0, runner=run, state_dir=st)
    assert real.closed_panes == ("wPD:p2", "wPD:p3")
    assert [c[2] for c in calls if c[:2] == ["pane", "close"]] == ["wPD:p2", "wPD:p3"]
    assert h_done.is_file()
    assert [sess.slug for sess in interactive.load_sessions(st)] == ["focused"]
    dest = interactive.handoff_path("aged-orphan", state_dir=st)
    _ = dest.write_text("No work remains.\n", encoding="utf-8")
    found = interactive.scan_unfinished_handoffs(st, now=dest.stat().st_mtime + 7200)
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


def test_sweep_exited_agentless_unknown_and_reused_tabs(tmp_path: Path) -> None:
    specs = (
        ("gone", "int:gone", "wO:p2", "", False, "", ""),
        ("unk", "int:unk", "wO:p3", "unknown", False, "", ""),
        ("foc", "int:foc", "wO:p4", "unknown", True, "", ""),
        ("reused", "int:reused", "wO:p5", "unknown", False, "notes", ""),
        ("tabren", "int:tabren", "wO:p8", "", False, "", ""),
        ("plans", "chat-int-plans", "wC:p2", "idle", False, "", ""),
        ("live", "int:live", "wO:p6", "unknown", False, "", ""),
        ("desk", "int:desk", "wO:p7", "exited", False, "", ""),
        ("agent", "int:agent", "wO:p9", "", False, "", "claude"),
        ("other", "int:other", "wO:p10", "unknown", False, "int:new", ""),
    )
    panes: list[dict[str, object]] = []
    sess_cls, sweep = interactive.InteractiveSession, interactive.sweep_interactive_tabs
    for slug, lbl, pid, st, foc, live_lbl, ag in specs:
        s = sess_cls(slug, lbl, "ap", "wO", pid, f"ao-{slug}", "/r", "review", 1.0, "")
        interactive.record_session(s, state_dir=tmp_path)
        row = _pane(pid, live_lbl or lbl, st, foc) | {"tab_id": f"t-{slug}"}
        if not st:
            del row["agent_status"]
        panes.append(row | ({"agent": ag} if ag else {}))
    ags = [
        {"pane_id": "wC:p2", "name": "ao-plans", "agent_status": "idle"},
        {"pane_id": "wO:p6", "name": "ao-live", "agent_status": "idle"},
        {"pane_id": "wO:p7", "name": "ovr-ap", "agent_status": "exited"},
    ]
    rep = {("pane", "list"): _ok({"panes": panes})}
    rep[("agent", "list")] = _ok({"agents": ags})
    rep[("tab", "list")] = _ok({"tabs": [{"tab_id": "t-tabren", "label": "shell"}]})
    fail = {**rep, ("agent", "list"): CommandResult(1, "", "down")}
    assert sweep(_stub(fail, []), state_dir=tmp_path).closed_panes == ()
    calls: list[list[str]] = []
    dry = sweep(_stub(rep, calls), state_dir=tmp_path, dry_run=True)
    assert dry.closed_panes == ("wO:p2", "wO:p3")
    assert "would prune reused int:reused" in dry.lines
    assert len(interactive.load_sessions(tmp_path)) == len(specs)
    res = sweep(_stub(rep, calls), state_dir=tmp_path)
    assert res.closed_panes == ("wO:p2", "wO:p3")
    assert [c[2] for c in calls if c[:2] == ["pane", "close"]] == ["wO:p2", "wO:p3"]
    kept = [s.slug for s in interactive.load_sessions(tmp_path)]
    assert kept == ["foc", "plans", "live", "desk", "agent", "other"]
    assert {"pruned reused int:reused", "pruned reused int:tabren"} <= set(res.lines)
