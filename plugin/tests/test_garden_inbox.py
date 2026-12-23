"""Regression coverage for unread inbox notices after worker pane closure."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    division_pause,
    divisions,
    garden,
    handoffs,
    message_delivery,
    message_screen,
    paths,
    wake,
)
from agent_ops.commands import CommandResult
from agent_ops.dispatch_worktree_store import (
    DispatchWorktree,
    finish_records,
    upsert_record,
)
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
        ("laptop", [], False),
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


def test_garden_counts_clean_nudge_only_until_dispatch_merges(tmp_path: Path) -> None:
    state = tmp_path / "state"
    did = "d-test"
    queue = f"dispatch:{did}"
    _write(
        state / f"dispatches/{did}.json",
        json.dumps({"dispatch_id": did, "pane": "w1:p1", "division": "media"}),
    )
    path = state / f"handoffs/inbox/{queue}.json"
    rows = json.dumps(
        [
            {"id": wake.receipt_id(queue, "", f"clean:{did}"), "created": 1.0},
            {"id": wake.receipt_id(queue, "", "unrelated"), "created": 1.0},
        ]
    )
    _write(path, rows)

    def closed(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(0, '{"result":{"panes":[]}}')

    prefix = f"comms: unread inbox for closed worker [media|{queue}]"
    assert scan_comms(state, {}, now=10_000, herdr=closed) == [f"{prefix} x2"]

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    record = DispatchWorktree(
        did, "media", str(repo), str(repo / "wt"), "branch", "base", "worker", 1.0
    )
    upsert_record(record, state)
    assert scan_comms(state, {}, now=10_000, herdr=closed) == [f"{prefix} x2"]
    finish_records(did, "failed", state)
    assert scan_comms(state, {}, now=10_000, herdr=closed) == [f"{prefix} x2"]

    upsert_record(record, state)
    finish_records(did, "merged", state)
    assert scan_comms(state, {}, now=10_000, herdr=closed) == [f"{prefix} x1"]
    assert path.read_text(encoding="utf-8") == rows


@pytest.mark.parametrize(
    ("leftover", "open_count"), [("untracked", 2), ("edited", 2), ("", 1)]
)
def test_garden_keeps_a_clean_nudge_while_the_merged_worktree_is_dirty(
    tmp_path: Path, leftover: str, open_count: int
) -> None:
    state, worktree = tmp_path / "state", tmp_path / "wt"
    did = "d-test"
    queue = f"dispatch:{did}"
    worktree.mkdir()

    def git(*args: str) -> None:
        _ = subprocess.run(["git", "-C", str(worktree), *args], check=True)

    git("init", "-q")
    _write(worktree / "tracked", "one")
    git("add", "tracked")
    git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    if leftover:
        _write(worktree / ("tracked" if leftover == "edited" else "new"), "two")
    _write(
        state / f"dispatches/{did}.json",
        json.dumps({"dispatch_id": did, "pane": "w1:p1", "division": "media"}),
    )
    _write(
        state / f"handoffs/inbox/{queue}.json",
        json.dumps(
            [
                {"id": wake.receipt_id(queue, "", f"clean:{did}"), "created": 1.0},
                {"id": wake.receipt_id(queue, "", "unrelated"), "created": 1.0},
            ]
        ),
    )
    upsert_record(
        DispatchWorktree(
            did, "media", str(tmp_path), str(worktree), "b", "base", "worker", 1.0
        ),
        state,
    )
    finish_records(did, "merged", state)

    assert scan_comms(state, {}, now=10_000) == [
        f"comms: unacked inbox >2h [{queue}] x{open_count}"
    ]


@pytest.mark.parametrize("suffix", [".pointer", ".oversee-owed"])
@pytest.mark.parametrize(
    ("sends", "age", "due"),
    [
        (1, 60.0, False),
        (1, 1860.0, True),
        (message_screen.SEND_LIMIT - 1, 60.0, False),
        (message_screen.SEND_LIMIT, 60.0, True),
    ],
)
def test_unconfirmed_pointer_raises_one_alert_from_its_first_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    suffix: str,
    sends: int,
    age: float,
    due: bool,
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    mark = wake.pointer_mark("oversee").with_suffix(suffix)
    _write(mark, "wake")
    first = mark.stat().st_mtime
    typing = message_screen.typing_before(("h-1",), "text", ({}, ""), prior=None, now=0)
    typing = replace(typing, sends=sends, first=first)
    message_screen.save_typing(mark.with_suffix(".typing"), typing)

    def alerts(now: float) -> list[str]:
        found = scan_comms(paths.state_dir(), {}, now=now)
        return [f for f in found if "pointer" in f]

    assert bool(alerts(first + age)) is due
    assert len(alerts(first + 3600)) == 1
    if due:
        assert alerts(first + age) == alerts(first + 3600)


def test_oversee_mark_with_nothing_typed_is_not_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    mark = wake.pointer_mark("oversee").with_suffix(".oversee-owed")
    _write(mark, "wake")
    later = mark.stat().st_mtime + 7200
    found = scan_comms(paths.state_dir(), {}, now=later)
    assert [f for f in found if "pointer" in f] == []


def test_stuck_desk_gives_one_finding_not_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    mark = wake.pointer_mark("media")
    _write(mark, "ovr-media")
    row = {"id": "h-1", "created": 1000.0, "message": "m"}
    _write(paths.state_dir() / "handoffs/inbox/media.json", json.dumps([row]))
    found = scan_comms(paths.state_dir(), {}, now=mark.stat().st_mtime + 7300)
    assert [f.split(" [")[0] for f in found if "[media]" in f] == [
        "comms: stale pointer >30m"
    ]


def test_work_held_by_a_pause_raises_no_stale_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = '[divisions.sysadmin]\nshort = "sys"\n'
    _write(tmp_path / "config/agent-ops/config.toml", config)
    store = divisions.state_path() / "paused-divisions.json"
    _write(store, json.dumps([{"division": "sysadmin", "since": 1.0}]))
    item = handoffs.HandoffInput("sysadmin", "Ordinary work", "m", inbox=True)
    _ = handoffs.add_handoff(item)
    mark = wake.pointer_mark("sysadmin")
    _write(mark, "ovr-sys")

    def held_pass() -> None:
        _ = message_delivery.flush_pointers(
            herdr=lambda _: CommandResult(1, ""),
            hold_paused=division_pause.TIMED_NOTICES,
        )

    def stale() -> list[str]:
        later = mark.stat().st_mtime + 7300
        found = scan_comms(paths.state_dir(), divisions.load_divisions(), now=later)
        return [line for line in found if "pointer" in line]

    held_pass()
    assert stale() == []
    # Garden may scan while a pass runs, or list a file that a pass then removes.
    during: list[list[str]] = []
    unread_batch = wake.unread_batch

    def scan_then_read(queue: str) -> tuple[tuple[str, ...], str]:
        during.append(stale())
        return unread_batch(queue)

    mark.with_name("gone.held").symlink_to("missing")
    monkeypatch.setattr(wake, "unread_batch", scan_then_read)
    held_pass()
    assert during
    assert not any(during)
    _write(store, "[]")
    [finding] = stale()
    assert "stale pointer" in finding
