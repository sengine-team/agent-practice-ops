"""Regression coverage for unread inbox notices after worker pane closure."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import divisions, garden, paths
from agent_ops.commands import CommandResult
from agent_ops.garden_comms import finding_owner, scan_comms

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(body, encoding="utf-8")


@pytest.mark.parametrize("queue", ["agent:worker", "dispatch:d-test"])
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
    queue: str,
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _write(tmp_path / "config/agent-ops/config.toml", "[divisions.media]\n")
    state = paths.state_dir()
    _write(
        state / "dispatches/d-test.json",
        json.dumps(
            {
                "agent": "worker",
                "dispatch_id": "d-test",
                "pane": "w1:p1",
                "machine": machine,
                "division": "media",
            }
        ),
    )
    _write(
        state / f"handoffs/inbox/{queue}.json",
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
    finding = f"comms: unread inbox for closed worker [media|{queue}] x1"
    assert (finding in digest.findings) is closed
    assert all("unacked inbox >2h" not in line for line in digest.findings)
    assert (
        finding_owner(finding, finding, "agent-practice", divisions.load_divisions())
        == "media"
    )


@pytest.mark.parametrize("other_owner", ["", "repo-division", "other"])
def test_garden_routes_unread_repo_inbox_to_unique_configured_owner(
    tmp_path: Path, other_owner: str
) -> None:
    repo = tmp_path / "books/repo-division"
    configured = {"ebooks": divisions.Division("ebooks", repos=(repo,))}
    if other_owner == repo.name:
        configured[other_owner] = divisions.Division(other_owner)
    elif other_owner:
        configured[other_owner] = divisions.Division(
            other_owner, repos=(tmp_path / "other" / repo.name,)
        )
    rows = json.dumps(
        [
            {"id": "unread", "created": 9999},
            {"id": "acked", "created": 9999, "delivered": 10000},
            {"id": "done", "created": 9999, "done": 10000},
        ]
    )
    path = tmp_path / "handoffs/inbox/repo-division.json"
    _write(path, rows)
    _write(path.with_name("ebooks.json"), rows)
    _write(path.with_name("agent:repo-division.json"), rows)
    findings = scan_comms(tmp_path, configured, now=10000)
    assert path.read_text(encoding="utf-8") == rows
    if not other_owner:
        (finding,) = findings
        assert finding == (
            "comms: unread repo inbox outside configured division "
            "[ebooks|repo-division] x1"
        )
        assert finding_owner(finding, finding, "agent-practice", configured) == "ebooks"
    else:
        assert all("unread repo inbox outside" not in finding for finding in findings)
