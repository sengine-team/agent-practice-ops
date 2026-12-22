"""Fake Herdr host, decision CLI fixtures, and approval-gate review arguments."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Protocol

from agent_ops import cli, decision_queue, decisions_cli
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest

OWNER_GATE_FIELDS = {
    "lead_review": "Lead's gate review brief",
    "authority": "The owner reservation covers this action",
    "equivalent_route": "No route preserving the required evidence avoids the owner",
    "disposition": "owner-required",
}
OWNER_GATE_ARGS = tuple(
    f"--{key.replace('_', '-')}={value}" for key, value in OWNER_GATE_FIELDS.items()
)


class Herdr:
    def __init__(self) -> None:
        self.panes = {
            "wA:p1": (
                "ovr-demo",
                "blocked",
                "demo:ovr",
                "\u276f 1. Reconcile the title as published\nEnter to select",
            ),
            "wA:p2": ("worker", "blocked", "demo:ao", "Sign in to continue"),
            "wA:p3": (
                "another",
                "blocked",
                "demo:ao",
                "\u276f 1. Push\nEnter to select",
            ),
            "wO:p1": ("oversee-live", "blocked", "oversee", ""),
        }
        self.revisions: dict[str, int] = {}
        self.completion_seq = 1
        self.prompts: list[str] = []

    def run(self, args: Sequence[str]) -> CommandResult:
        match list(args):
            case ["agent", "list"]:
                rows = [
                    {
                        "pane_id": pane,
                        "name": name,
                        "agent_status": status,
                        "workspace_id": label,
                        "revision": self.revisions.get(pane, 10),
                        "completion_seq": self.completion_seq,
                    }
                    for pane, (name, status, label, _) in self.panes.items()
                ]
                return CommandResult(0, json.dumps({"result": {"agents": rows}}))
            case ["workspace", "list"]:
                labels = sorted({data[2] for data in self.panes.values()})
                rows = [{"workspace_id": label, "label": label} for label in labels]
                return CommandResult(0, json.dumps({"result": {"workspaces": rows}}))
            case ["pane", "read", pane, "--source", "visible", "--lines", _]:
                return CommandResult(0, self.panes[pane][3])
            case ["agent", "prompt", name, _]:
                self.prompts.append(name)
                return CommandResult(0)
            case _:
                raise AssertionError(args)


class DecisionCommand(Protocol):
    def __call__(self, *args: str, now: float = 100, status: int = 0) -> str: ...


def fake_host(monkeypatch: pytest.MonkeyPatch) -> Herdr:
    herdr = Herdr()
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(decision_queue, "make_runner", lambda *_a, **_kw: herdr.run)
    monkeypatch.setattr(decisions_cli, "make_runner", lambda *_a, **_kw: herdr.run)
    return herdr


def decision_command(capsys: pytest.CaptureFixture[str]) -> DecisionCommand:
    def command(*args: str, now: float = 100, status: int = 0) -> str:
        assert cli.main(["decisions", *args], now=now) == status
        return capsys.readouterr().out

    return command


def config_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "config" / "agent-ops" / "config.toml"
    path.parent.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(path.parent.parent))
    return path
