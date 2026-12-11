from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import briefs, codex_hook_incidents
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

ERROR = "• Hook failed\n  └ plugin contents changed; hook approval required\n"


class Herdr:
    def __init__(self) -> None:
        self.screen = "> first turn\n"
        self.pid = 123
        self.available = True
        self.reads: list[str] = []

    def __call__(self, args: Sequence[str]) -> CommandResult:
        match list(args):
            case ["workspace", "list"]:
                if not self.available:
                    return CommandResult(1)
                data = {"workspaces": [{"workspace_id": "w1", "label": "oversee"}]}
            case ["agent", "list"]:
                data = {
                    "agents": [
                        {
                            "pane_id": f"w1:{pane}",
                            "workspace_id": workspace,
                            "terminal_id": pane,
                            "agent": agent,
                            "agent_status": status,
                            "agent_session": {"value": "saved-session"},
                        }
                        for pane, workspace, agent, status in (
                            ("p1", "w1", "codex", "working"),
                            ("p2", "w1", "claude", "idle"),
                            ("p3", "workers", "codex", "idle"),
                            ("p4", "w1", "codex", "exited"),
                        )
                    ]
                }
            case ["pane", "read", pane, *_]:
                self.reads.append(pane)
                return CommandResult(0, self.screen)
            case ["pane", "process-info", "--pane", "w1:p1"]:
                data = {"process_info": {"foreground_process_group_id": self.pid}}
            case _:
                raise AssertionError(args)
        return CommandResult(0, json.dumps({"result": data}))


def test_reports_exact_new_errors_once_per_process_and_generation(
    tmp_path: Path,
) -> None:
    herdr = Herdr()

    def tick(generation: str) -> list[briefs.Brief]:
        assert codex_hook_incidents.scan(herdr, {}, tmp_path, generation, now=120)
        return briefs.list_briefs(state_dir=tmp_path, include_resolved=True)

    herdr.screen += "• Hook failed\n  └ plugin contents changed; review required\n"
    assert tick("a") == []
    assert herdr.reads == ["w1:p1"]

    herdr.screen += ERROR * 2
    (first,) = tick("a")
    assert "w1:p1" in first.title
    assert "saved-session" in first.summary
    assert "generation a" in first.summary
    assert "codex --no-daemon resume" in first.summary
    assert tick("a") == [first]
    assert tick("b") == [first]

    herdr.screen += "> new turn\n" + ERROR
    assert len(tick("b")) == 2
    herdr.available = False
    assert not codex_hook_incidents.scan(herdr, {}, tmp_path, "b", now=240)
    herdr.available = True
    assert len(tick("b")) == 2

    herdr.pid = 456
    herdr.screen = "> after resume\n" + ERROR
    assert len(tick("b")) == 3


def test_resolved_brief_stays_deduplicated_when_error_scrolls_away(
    tmp_path: Path,
) -> None:
    herdr = Herdr()
    herdr.screen += ERROR
    assert codex_hook_incidents.scan(herdr, {}, tmp_path, "", now=120)
    (brief,) = briefs.list_briefs(state_dir=tmp_path)
    assert briefs.resolve_brief(brief.id, state_dir=tmp_path) is not None
    herdr.screen = "no errors in this snapshot"
    assert codex_hook_incidents.scan(herdr, {}, tmp_path, "", now=240)
    herdr.screen = "> later turn\n" + ERROR
    assert codex_hook_incidents.scan(herdr, {}, tmp_path, "", now=360)
    assert briefs.list_briefs(state_dir=tmp_path) == []
    assert len(briefs.list_briefs(state_dir=tmp_path, include_resolved=True)) == 1


def test_scan_ignores_old_process_errors_in_resumed_pane(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.pid = 456
    herdr.screen += ERROR + ">_ OpenAI Codex (v0.175.0)\n> resumed turn\n"

    assert codex_hook_incidents.scan(herdr, {}, tmp_path, "b", now=120)
    assert briefs.list_briefs(state_dir=tmp_path) == []

    herdr.screen += "> later turn\n" + ERROR
    assert codex_hook_incidents.scan(herdr, {}, tmp_path, "b", now=240)
    (brief,) = briefs.list_briefs(state_dir=tmp_path)
    assert "Process group 456" in brief.summary
