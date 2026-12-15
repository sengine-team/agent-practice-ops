"""Regression tests: queued wakes type one short pointer into an idle, empty desk."""

from __future__ import annotations

import json
import os
import stat
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    cli,
    cli_parallel,
    desk_wake,
    dispatch_worktree,
    divisions,
    handoffs,
    inbox_cutover,
    wake,
)

if TYPE_CHECKING:
    from pathlib import Path

type Cap = pytest.CaptureFixture[str]
type MP = pytest.MonkeyPatch
EMPTY, DRAFT = "\u276f \n", "\u276f half-typed owner note\n"
FAKE_HERDR = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root, args = Path(os.environ["FAKE_HERDR"]), sys.argv[1:]
with (root / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
desk = json.loads((root / "desk.json").read_text(encoding="utf-8"))
screen = desk.pop("screen")
ws = {"workspace_id": "wTT", "label": "oversee"}
out = {("agent", "list"): {"agents": [desk]}, ("agent", "get"): {"agent": desk}, ("workspace", "get"): {"workspace": ws}}
if tuple(args[:2]) in out: print(json.dumps({"result": out[tuple(args[:2])]}))
elif args[:2] == ["agent", "read"]: sys.stdout.write(screen)
elif args[:2] != ["agent", "prompt"]: raise SystemExit(1)
"""


class Desk:
    """A fake Herdr exposing one leader desk and recording every call."""

    def __init__(self, tmp_path: Path, mp: MP) -> None:
        self.root = tmp_path / "herdr"
        bindir = self.root / "bin"
        bindir.mkdir(parents=True)
        tool = bindir / "herdr"
        _ = tool.write_text(FAKE_HERDR, encoding="utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        mp.setenv("FAKE_HERDR", str(self.root))
        mp.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
        self.set()

    def set(
        self,
        status: str = "idle",
        *,
        focused: bool = False,
        screen: str = EMPTY,
        name: str = "ovr-sys",
        ready: bool = True,
    ) -> None:
        d = {"name": name, "pane_id": "wTT:p1", "workspace_id": "wTT", "tab_id": "t1"}
        d["agent_status"], d["focused"], d["screen"] = status, focused, screen
        d["interactive_ready"] = ready and status in {"idle", "done"}
        _ = (self.root / "desk.json").write_text(json.dumps(d), encoding="utf-8")

    def prompts(self) -> list[list[str]]:
        log = self.root / "calls.jsonl"
        lines = log.read_text().splitlines() if log.exists() else []
        return [c for ln in lines if (c := json.loads(ln))[:2] == ["agent", "prompt"]]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: MP) -> Desk:
    cfg = tmp_path / "config" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.parent))
    _ = (cfg / "config.toml").write_text('[divisions.sysadmin]\nshort = "sys"\n')
    return Desk(tmp_path, monkeypatch)


def _deliver(capsys: Cap, division: str = "sys") -> str:
    assert (
        cli.main(["handoff", "deliver", "--skip-messages", "--division", division]) == 0
    )
    return capsys.readouterr().out


def _queue(title: str) -> None:
    _ = handoffs.add_handoff(handoffs.HandoffInput("sys", title, "Check the mount"))


def test_handoff_deliver_types_one_pointer_into_idle_empty_desk(
    desk: Desk, capsys: Cap
) -> None:
    _queue("Check the mount")
    out = _deliver(capsys)
    assert "Inbox newly queued: 1 notice(s)." in out
    assert "Inbox queued: 1 eligible unread notice(s)." in out
    assert "Pane notified: 1 pointer(s)." in out
    assert "typed inbox pointer into ovr-sys" in out
    [prompt] = desk.prompts()
    assert prompt[:3] == ["agent", "prompt", "ovr-sys"]
    assert "agent-ops handoff list --division sysadmin --inbox" in prompt[3]
    assert "\n" not in prompt[3]
    assert "Inbox newly queued: 0 notice(s)." in _deliver(capsys)
    assert len(desk.prompts()) == 1


@pytest.mark.parametrize(
    ("status", "focused", "screen"),
    [
        ("working", False, EMPTY),
        ("idle", True, EMPTY),
        ("idle", False, DRAFT),
        ("idle", False, "no composer on screen\n"),
        ("blocked", False, EMPTY),
    ],
)
def test_busy_or_drafting_desk_holds_the_pointer_until_it_is_idle(
    desk: Desk, capsys: Cap, status: str, focused: bool, screen: str
) -> None:
    desk.set(status, focused=focused, screen=screen)
    _queue("Check the mount")
    assert "inbox pointer held for ovr-sys" in _deliver(capsys)
    assert desk.prompts() == []
    desk.set()
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys)
    assert len(desk.prompts()) == 1


def test_acknowledged_inbox_drops_the_pointer_without_typing(
    desk: Desk, capsys: Cap
) -> None:
    desk.set("working")
    _queue("Check the mount")
    _ = _deliver(capsys)
    for item in handoffs.list_handoffs("sysadmin", inbox=True):
        assert handoffs.acknowledge(item, now=5.0) is not None
    desk.set()
    assert "inbox pointer" not in _deliver(capsys)
    assert desk.prompts() == []


def test_ack_of_a_delivered_route_handoff_clears_its_notice(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    desk.set("working")
    inp = handoffs.HandoffInput("sys", "Inspect Herdr dialog", "Check the mount")
    route = handoffs.add_handoff(inp, receipt="h-b-20261213-2236-6208-route")
    monkeypatch.setenv("AGENT_OPS_DIVISION", "sysadmin")
    assert cli.main(["handoff", "ack", route.id]) == 1
    assert "has not been delivered" in capsys.readouterr().err
    _ = _deliver(capsys)
    for _ in range(2):
        assert cli.main(["handoff", "ack", route.id]) == 0
        receipt = json.loads(capsys.readouterr().out)
        assert (receipt["id"], receipt["done"]) == (route.id, None)
    desk.set()
    assert "inbox pointer" not in _deliver(capsys)
    assert desk.prompts() == []


_DIVISION_DESKS = (
    ("local-generation-services", "local-gen", "ovr-local-gen"),
    ("omarchy", "omarchy", "ovr-omarchy"),
    ("pdomain", "pdomain", "ovr-pdomain"),
    ("retvrn-to-civ", "globe-civ", "ovr-globe-civ"),
    ("series-engine", "series-eng", "ovr-series-eng"),
)


@pytest.mark.parametrize(("division", "short", "desk_name"), _DIVISION_DESKS)
def test_division_pointer_mark_types_once_into_the_ovr_short_desk(
    desk: Desk, capsys: Cap, division: str, short: str, desk_name: str
) -> None:
    _append_config(f'\n[divisions.{division}]\nshort = "{short}"\n')
    queue = f"agent:{division}"
    _ = handoffs.add_handoff(handoffs.HandoffInput(queue, "Inbox", "Check", inbox=True))
    _ = wake.pointer_mark(queue).write_text(division, encoding="utf-8")
    desk.set(name=desk_name)
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert f"typed inbox pointer into {desk_name}" in capsys.readouterr().out
    assert desk.prompts()[0][:3] == ["agent", "prompt", desk_name]
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert len(desk.prompts()) == 1


@pytest.mark.parametrize("target", ["wTT:p1", "sys:ovr", "ovr-sys", "ovr:sys"])
def test_wake_and_owed_pointer_resolve_the_same_desk(
    desk: Desk, capsys: Cap, target: str
) -> None:
    args = ["message", target, "--kind", "wake", "--json", "--subject"]
    desk.set(screen=DRAFT)
    assert cli.main([*args, "check the sys inbox", "--body", "first"]) == 0
    held = json.loads(capsys.readouterr().out)
    assert (held["route"], held["status"]) == ("inbox", "queued")
    assert ("pointer held" in held["detail"], desk.prompts()) == (True, [])
    assert wake.pointer_mark("sysadmin").exists()
    assert wake.queue_for("sys", "agent:sys") == "sysadmin"
    _ = (old := wake.pointer_mark("agent:sys")).write_text("sys")
    desk.set()
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys, "sys")
    assert ("sysadmin --inbox" in desk.prompts()[0][3], old.exists()) == (True, False)


def _append_config(text: str) -> None:
    with divisions.config_path().open("a", encoding="utf-8") as config:
        _ = config.write(text)


def _oversee_notice(title: str, *, after: str = "") -> handoffs.Handoff:
    hi = handoffs.HandoffInput
    return handoffs.add_handoff(
        hi("oversee", title, "Inbox body", inbox=True, after_handoff=after)
    )


@pytest.mark.parametrize("value", [None, "false", '"true"'])
def test_oversee_pointer_requires_explicit_true(
    desk: Desk, capsys: Cap, value: str | None
) -> None:
    if value is not None:
        _append_config(f"\n[oversee]\ninbox_pointer = {value}\n")
    desk.set(name="oversee")
    _ = _oversee_notice("Existing inbox item")
    out = _deliver(capsys, "oversee")
    assert "Inbox queued: 1 eligible unread notice(s)." in out
    assert "Pane notified: 0 pointer(s)." in out
    assert desk.prompts() == []


@pytest.mark.parametrize(
    ("status", "focused", "screen", "ready"),
    [
        ("working", False, EMPTY, True),
        ("idle", True, EMPTY, True),
        ("idle", False, DRAFT, True),
        ("idle", False, EMPTY, False),
    ],
)
def test_oversee_pointer_waits_for_the_shared_gate(
    desk: Desk, capsys: Cap, status: str, focused: bool, screen: str, ready: bool
) -> None:
    _append_config("\n[oversee]\ninbox_pointer = true\n")
    desk.set(status, name="oversee", focused=focused, screen=screen, ready=ready)
    first = _oversee_notice("First")
    _ = (_oversee_notice("Second"), _oversee_notice("Waiting", after="missing"))
    assert "Inbox queued: 0 eligible unread notice(s)." in _deliver(capsys, "sys")
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert desk.prompts() == []
    desk.set("done", name="oversee")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, "oversee")
    [prompt] = desk.prompts()
    assert "2 unread inbox notice(s) for `oversee`" in prompt[3]
    assert "Inbox body" not in prompt[3]
    assert handoffs.acknowledge(first, now=5) is not None
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert desk.prompts() == [prompt]
    _ = _oversee_notice("New work")
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert "Pane notified: 1 pointer(s)." in capsys.readouterr().out
    assert len(desk.prompts()) == 2


@pytest.mark.parametrize("mode", ["hold", "inbox", "invalid", "journal"])
def test_oversee_pointer_respects_cutover_fences(
    desk: Desk, capsys: Cap, mode: str
) -> None:
    _append_config("\n[oversee]\ninbox_pointer = true\n")
    desk.set(name="oversee")
    item = _oversee_notice("Existing inbox item")
    if mode == "journal":
        path = handoffs.handoffs_dir() / inbox_cutover.JOURNAL
        divisions.write_json_list(path, [{**item.to_dict(), "id": "migration-test"}])
    else:
        _append_config(f'\n[inbox_cutover]\ndivision = "oversee"\nmode = "{mode}"\n')
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert desk.prompts() == []


def test_brief_add_and_tick_dispatches_wake_idle_lead(
    desk: Desk, monkeypatch: MP
) -> None:
    base = ["brief", "add", "--division", "sys", "--title", "ok", "--summary", "done"]
    assert cli.main([*base, "--severity", "info"]) == 0
    assert desk.prompts() == []
    assert cli.main([*base, "--severity", "info", "--run", "d-1"]) == 0
    assert "--division sysadmin --inbox" in desk.prompts()[0][3]
    for k, v in (("AGENT_OPS_CHAT_SUBJECT", "sys"), ("AGENT_OPS_DIVISION", "sysadmin")):
        monkeypatch.setenv(k, v)
        assert cli.main([*base, "--severity", "decision", "--run", "d-self"]) == 0
        monkeypatch.delenv(k)
    desk.set("working")
    assert cli.main([*base, "--severity", "blocker", "--run", "d-2"]) == 0
    assert len(desk.prompts()) == 1
    desk.set()
    assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 2
    woken: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desk_wake, "wake_division", lambda t, r, **_k: woken.append((t, r)) or "awake"
    )
    mk = dispatch_worktree.IntegrateResult
    held = mk("d-h", "pending", "dispatch/d-h", "/r", (), "b-1", "hold", "sysadmin")
    for item in (
        mk("d-m", "merged", "dispatch/d-m", "/r", (), "", "", "sysadmin"),
        held,
        held,
        mk("d-c", "conflict", "dispatch/d-c", "/r", (), "b-2", "x.py", "sysadmin"),
    ):
        monkeypatch.setattr(cli_parallel, "integrate_completed", lambda i=item: [i])
        assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 5
    assert len([w for w in woken if w[0] == "sysadmin"]) == 3
