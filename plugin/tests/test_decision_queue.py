"""Repeated ticks, desk rotation, and owner answer routing."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import cli, handoffs, handoffs_deliver
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


class Herdr:
    def __init__(self) -> None:
        self.panes = {
            "wA:p1": (
                "ovr-demo",
                "blocked",
                "demo:ovr",
                "\u276f 1. Yes\nEnter to select",
            ),
            "wA:p2": ("worker", "blocked", "demo:ao", "Sign in to continue"),
            "wA:p3": ("another", "blocked", "demo:ao", "\u276f 1. Go\nEnter to select"),
            "wO:p1": ("oversee-live", "idle", "oversee", ""),
        }
        self.prompts: list[str] = []

    def run(self, args: Sequence[str]) -> CommandResult:
        match list(args):
            case ["agent", "list"]:
                return CommandResult(
                    0,
                    json.dumps(
                        {
                            "result": {
                                "agents": [
                                    {
                                        "pane_id": pane,
                                        "name": name,
                                        "agent_status": status,
                                        "workspace_id": label,
                                        "revision": 10,
                                        "completion_seq": 1,
                                    }
                                    for pane, (
                                        name,
                                        status,
                                        label,
                                        _,
                                    ) in self.panes.items()
                                ]
                            }
                        }
                    ),
                )
            case ["workspace", "list"]:
                rows = [
                    {"workspace_id": label, "label": label}
                    for label in sorted({data[2] for data in self.panes.values()})
                ]
                return CommandResult(0, json.dumps({"result": {"workspaces": rows}}))
            case ["pane", "read", pane, "--source", "visible", "--lines", _]:
                return CommandResult(0, self.panes[pane][3])
            case ["agent", "prompt", name, _]:
                self.prompts.append(name)
                return CommandResult(0)
            case _:
                raise AssertionError(args)


def test_tick_reopens_and_routes_two_questions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import decision_queue, decisions_cli

    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    (config / "config.toml").write_text('[divisions.demo]\nshort = "demo"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    host = Herdr()
    monkeypatch.setattr(decision_queue, "make_runner", lambda *_a, **_kw: host.run)
    monkeypatch.setattr(decisions_cli, "make_runner", lambda *_a, **_kw: host.run)

    def tick(now: float) -> None:
        assert cli.main(["decisions", "tick"], now=now) == 0
        _ = capsys.readouterr()

    def current() -> dict[str, object]:
        assert cli.main(["decisions", "next"]) == 0
        return json.loads(capsys.readouterr().out)

    tick(100)
    first = current()
    assert first["pane"] == "wA:p1"
    assert cli.main(["decisions", "verify", str(first["id"])]) == 0
    _ = capsys.readouterr()
    assert sorted(h.division for h in handoffs.list_handoffs()) == ["demo", "oversee"]
    tick(101)
    assert host.prompts == ["oversee-live"]
    assert current() == first

    del host.panes["wO:p1"]
    host.panes["wO:p2"] = ("oversee-replacement", "idle", "oversee", "")
    tick(102)
    assert current()["id"] == first["id"]
    assert host.prompts[-1] == "oversee-replacement"

    original = host.panes["wA:p1"]
    host.panes["wA:p1"] = (*original[:3], "A different scope?\nEnter to select")
    assert cli.main(["decisions", "answer", str(first["id"]), "Yes"]) == 1
    _ = capsys.readouterr()
    host.panes["wA:p1"] = original
    assert cli.main(["decisions", "answer", str(first["id"]), "Yes"]) == 0
    _ = capsys.readouterr()
    tick(103)
    second = current()
    assert second["id"] != first["id"]
    assert second["pane"] == "wA:p3"
    assert cli.main(["decisions", "answer", str(second["id"]), "Go"]) == 0
    _ = capsys.readouterr()
    tick(104)
    assert cli.main(["decisions", "next"]) == 0
    assert json.loads(capsys.readouterr().out) is None
    answer_routes = [h for h in handoffs.list_handoffs() if "Owner answer" in h.title]
    assert len(answer_routes) == 2

    first_route = next(h for h in answer_routes if str(first["id"]) in h.title)
    assert cli.main(["handoff", "done", first_route.id], now=105) == 1
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    assert cli.main(["handoff", "done", first_route.id], now=105) == 0
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    _ = capsys.readouterr()
    first_source = host.panes["wA:p1"]
    host.panes["wA:p1"] = ("ovr-demo-7104", "idle", "demo:ovr", "")
    tick(106)
    tick(107)
    assert (
        len(
            [
                h
                for h in handoffs.list_handoffs(include_done=True)
                if "Owner answer" in h.title
            ]
        )
        == 2
    )
    assert cli.main(["decisions", "list"]) == 0
    results = {row["id"]: row for row in json.loads(capsys.readouterr().out)}
    assert results[first["id"]]["acknowledged"] == 105
    assert results[first["id"]]["cleared"] == 106
    assert results[second["id"]]["answer"] == "Go"

    host.panes["wA:p1"] = first_source
    tick(108)
    tick(109)
    stale = [h for h in handoffs.list_handoffs() if "stale owner dialog" in h.title]
    assert len(stale) == 1
    assert str(first["id"]) in stale[0].title
    assert cli.main(["decisions", "next"]) == 0
    assert json.loads(capsys.readouterr().out) is None

    host.panes["wA:p1"] = (*first_source[:3], "A different scope?\nEnter to select")
    tick(110)
    assert current()["id"] not in {first["id"], second["id"]}
    assert (
        len([h for h in handoffs.list_handoffs() if "stale owner dialog" in h.title])
        == 1
    )

    host.panes["wA:p1"] = ("ovr-demo-7104", "idle", "demo:ovr", "")
    delivered, failed = handoffs_deliver.deliver_pending(
        division="demo", now=111, herdr=host.run, ops_runner=host.run
    )
    assert delivered
    assert not failed
    assert host.prompts[-1] == "ovr-demo-7104"
