"""Regression tests: queued wakes type one short pointer into an idle, empty desk."""

from __future__ import annotations

import json
import os
import stat
from typing import TYPE_CHECKING

import pytest
from agent_ops import cli, divisions, handoffs, inbox_cutover, wake

if TYPE_CHECKING:
    from pathlib import Path

EMPTY = "\u276f \n"
DRAFT = "\u276f half-typed owner note\n"
FAKE_HERDR = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ["FAKE_HERDR"])
args = sys.argv[1:]
with (root / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
desk = json.loads((root / "desk.json").read_text(encoding="utf-8"))
screen = desk.pop("screen")
if args[:2] == ["agent", "list"]:
    print(json.dumps({"result": {"agents": [desk]}}))
elif args[:2] == ["agent", "get"]:
    print(json.dumps({"result": {"agent": desk}}))
elif args[:2] == ["agent", "read"]:
    sys.stdout.write(screen)
elif args[:2] == ["workspace", "get"]:
    print(json.dumps({"result": {"workspace": {"workspace_id": "wTT", "label": "oversee"}}}))
elif args[:2] != ["agent", "prompt"]:
    raise SystemExit(1)
"""


class Desk:
    """A fake Herdr exposing one leader desk and recording every call."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path / "herdr"
        bindir = self.root / "bin"
        bindir.mkdir(parents=True)
        tool = bindir / "herdr"
        _ = tool.write_text(FAKE_HERDR, encoding="utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("FAKE_HERDR", str(self.root))
        monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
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
        desk = {
            "name": name,
            "pane_id": "wTT:p1",
            "workspace_id": "wTT",
            "tab_id": "t1",
            "agent_status": status,
            "focused": focused,
            "interactive_ready": ready and status in {"idle", "done"},
            "screen": screen,
        }
        _ = (self.root / "desk.json").write_text(json.dumps(desk), encoding="utf-8")

    def prompts(self) -> list[list[str]]:
        log = self.root / "calls.jsonl"
        if not log.exists():
            return []
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        return [c for c in calls if c[:2] == ["agent", "prompt"]]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    cfg = tmp_path / "config" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.parent))
    _ = (cfg / "config.toml").write_text('[divisions.sysadmin]\nshort = "sys"\n')
    return Desk(tmp_path, monkeypatch)


def _deliver(capsys: pytest.CaptureFixture[str], division: str = "sys") -> str:
    assert (
        cli.main(["handoff", "deliver", "--skip-messages", "--division", division]) == 0
    )
    return capsys.readouterr().out


def _queue(title: str) -> None:
    _ = handoffs.add_handoff(handoffs.HandoffInput("sys", title, "Check the mount"))


def test_handoff_deliver_types_one_pointer_into_idle_empty_desk(
    desk: Desk, capsys: pytest.CaptureFixture[str]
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
    desk: Desk,
    capsys: pytest.CaptureFixture[str],
    status: str,
    focused: bool,
    screen: str,
) -> None:
    desk.set(status, focused=focused, screen=screen)
    _queue("Check the mount")
    out = _deliver(capsys)
    assert "inbox pointer held for ovr-sys" in out
    assert desk.prompts() == []
    desk.set()
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys)
    assert len(desk.prompts()) == 1


def test_acknowledged_inbox_drops_the_pointer_without_typing(
    desk: Desk, capsys: pytest.CaptureFixture[str]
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
    desk: Desk, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.set("working")
    route = handoffs.HandoffInput("sys", "Inspect Herdr dialog", "Check the mount")
    route = handoffs.add_handoff(route, receipt="h-b-20261213-2236-6208-route")
    monkeypatch.setenv("AGENT_OPS_DIVISION", "sysadmin")
    assert cli.main(["handoff", "ack", route.id]) == 1
    assert "has not been delivered" in capsys.readouterr().err
    _ = _deliver(capsys)
    for _attempt in range(2):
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
    desk: Desk,
    capsys: pytest.CaptureFixture[str],
    division: str,
    short: str,
    desk_name: str,
) -> None:
    _append_config(f'\n[divisions.{division}]\nshort = "{short}"\n')
    queue = f"agent:{division}"
    _ = handoffs.add_handoff(
        handoffs.HandoffInput(queue, "Inbox", "Check the desk", inbox=True)
    )
    _ = wake.pointer_mark(queue).write_text(division, encoding="utf-8")
    desk.set(name=desk_name)
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert f"typed inbox pointer into {desk_name}" in capsys.readouterr().out
    [prompt] = desk.prompts()
    assert prompt[:3] == ["agent", "prompt", desk_name]
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert len(desk.prompts()) == 1


@pytest.mark.parametrize("target", ["wTT:p1", "sys:ovr", "ovr-sys", "ovr:sys"])
def test_wake_and_owed_pointer_resolve_the_same_desk(
    desk: Desk, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    args = ["message", target, "--kind", "wake", "--json", "--subject"]
    desk.set(screen=DRAFT)
    assert cli.main([*args, "check the sys inbox", "--body", "first"]) == 0
    held = json.loads(capsys.readouterr().out)
    assert (held["route"], held["status"]) == ("inbox", "queued")
    assert "pointer held" in held["detail"]
    assert desk.prompts() == []
    _ = wake.pointer_mark("agent:ovr-sys").write_text(target, encoding="utf-8")
    desk.set()
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert "typed inbox pointer into ovr-sys" in capsys.readouterr().out
    [prompt] = desk.prompts()
    assert "agent-ops handoff list --division agent:ovr-sys --inbox" in prompt[3]


def _oversee_opt_in(value: str) -> None:
    _append_config(f"\n[oversee]\ninbox_pointer = {value}\n")


def _append_config(text: str) -> None:
    with divisions.config_path().open("a", encoding="utf-8") as config:
        _ = config.write(text)


def _oversee_notice(title: str, *, after: str = "") -> handoffs.Handoff:
    return handoffs.add_handoff(
        handoffs.HandoffInput(
            "oversee", title, "Inbox body", inbox=True, after_handoff=after
        )
    )


@pytest.mark.parametrize("value", [None, "false", '"true"'])
def test_oversee_pointer_requires_explicit_true(
    desk: Desk, capsys: pytest.CaptureFixture[str], value: str | None
) -> None:
    if value is not None:
        _oversee_opt_in(value)
    desk.set(name="oversee")
    _ = _oversee_notice("Existing inbox item")
    out = _deliver(capsys, "oversee")
    assert "Inbox newly queued: 0 notice(s)." in out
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
    desk: Desk,
    capsys: pytest.CaptureFixture[str],
    status: str,
    focused: bool,
    screen: str,
    ready: bool,
) -> None:
    _oversee_opt_in("true")
    desk.set(status, name="oversee", focused=focused, screen=screen, ready=ready)
    first = _oversee_notice("First")
    _ = _oversee_notice("Second")
    _ = _oversee_notice("Waiting on a dependency", after="missing")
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
    desk: Desk, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    _oversee_opt_in("true")
    desk.set(name="oversee")
    item = _oversee_notice("Existing inbox item")
    if mode == "journal":
        moving = {**item.to_dict(), "id": "migration-test"}
        divisions.write_json_list(
            handoffs.handoffs_dir() / inbox_cutover.JOURNAL, [moving]
        )
    else:
        _append_config(f'\n[inbox_cutover]\ndivision = "oversee"\nmode = "{mode}"\n')
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert desk.prompts() == []
