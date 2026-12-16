"""Regression coverage for unread inbox notices after worker pane closure."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import divisions, garden, paths
from agent_ops.commands import CommandResult
from agent_ops.garden_comms import finding_owner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(body, encoding="utf-8")


@pytest.mark.parametrize(
    ("machine", "panes", "closed"),
    [
        ("local", [], True),
        ("local", [{"pane_id": "w1:p1"}], False),
        ("local", [{}], False),
        ("local", None, False),
        ("legion", [], False),
    ],
)
def test_garden_finds_unread_inbox_for_closed_local_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: str,
    panes: list[dict[str, str]] | None,
    closed: bool,
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _write(
        tmp_path / "config/agent-ops/config.toml",
        '[divisions.media]\nshort = "media"\n',
    )
    state = paths.state_dir()
    _write(
        state / "dispatches/d-test.json",
        json.dumps(
            {
                "agent": "worker",
                "pane": "w1:p1",
                "machine": machine,
                "division": "media",
            }
        ),
    )
    _write(
        state / "handoffs/inbox/agent:worker.json",
        json.dumps(
            [
                {"id": "unread", "created": 999.0},
                {"id": "acked", "created": 999.0, "delivered": 1000.0},
                {"id": "done", "created": 999.0, "done": 1000.0},
            ]
        ),
    )

    def run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        if list(argv) == ["herdr", "pane", "list"] and panes is not None:
            return CommandResult(0, json.dumps({"result": {"panes": panes}}))
        return CommandResult(1)

    digest = garden.run_garden(
        garden.GardenOptions(repos=(), dry_run=True), now=1000.0, exec_fn=run
    )
    finding = "comms: unread inbox for closed worker [media|agent:worker] x1"
    assert (finding in digest.findings) is closed
    assert all("unacked inbox >2h" not in line for line in digest.findings)
    assert (
        finding_owner(finding, finding, "agent-practice", divisions.load_divisions())
        == "media"
    )
