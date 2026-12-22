"""Regression tests for the skeleton-stall tick guardrail."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

from _dispatch_helpers import fake_herdr, git_runner, init_plan, init_repo
from agent_ops import (
    claims,
    cli,
    dispatch,
    handoffs,
    integration,
    ledger,
    paths,
    run_policy,
    runs,
    units,
    wake,
)
from agent_ops.commands import CommandResult
from agent_ops.declare import Run

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest
    from agent_ops.commands import Runner

_ = cli  # register the CLI's inbox pointer adapter


def _make_run(repo: Path, run_id: str) -> Run:
    run = Run(
        run_id,
        "Data Workbench Intake Run C",
        4.0,
        5000.0,
        100.0,
        50,
        report=str(repo / "report.md"),
        units_repo=str(repo),
        notify=["true"],
    )
    runs.create_run(run)
    return run


def _stall_herdr(
    status: list[str], prompts: list[tuple[str, str]], name: str = "ovr-se"
) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        agent = {
            "name": name,
            "pane_id": "w1:p1",
            "workspace_id": "w1",
            "tab_id": "t1",
            "agent_status": status[0],
            "interactive_ready": True,
            "focused": False,
            "completion_seq": len(prompts),
        }
        if args[:2] == ["agent", "list"]:
            return CommandResult(0, json.dumps({"result": {"agents": [agent]}}))
        if args[:2] == ["agent", "get"] and args[2] in (name, "w1:p1"):
            return CommandResult(0, json.dumps({"result": {"agent": agent}}))
        if args == ["workspace", "get", "w1"]:
            return CommandResult(
                0,
                json.dumps(
                    {"result": {"workspace": {"workspace_id": "w1", "label": name}}}
                ),
            )
        if args[:2] == ["agent", "read"]:
            return CommandResult(0, "\u276f \n")
        if args[:2] == ["agent", "prompt"]:
            prompts.append((args[2], args[3]))
            return CommandResult(0, "{}")
        return CommandResult(1, "", "unexpected")

    return run


def _stall_events() -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in paths.events_file().read_text().splitlines()
        if '"skeleton-stall"' in line
    ]


def _division_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    cfg = tmp_path / "cfg" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    _ = (cfg / "config.toml").write_text(
        f'[divisions.data-engine]\nshort = "se"\nrepos = ["{repo}"]\n'
    )


def test_tick_skeleton_stall_wakes_flushes_and_repeats_until_acked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261216-0741-4c2a"
    _division_config(tmp_path, monkeypatch, repo)
    _ = _make_run(repo, rid)
    (repo / "docs" / "issues").mkdir(parents=True)
    _ = (repo / "docs" / "issues" / "01.md").write_text("open\n")
    rows = (
        "w1 | Cover | unassigned | - | yes | `true`",
        "w2 | Prep | unassigned | - | yes | `true`",
        "w3 | Layout | unassigned | w1 | no | `true`",
        "w4 | DepBlocked | unassigned | w2 | no | `true`",
    )
    _ = init_plan(repo, rows, run_id=rid, policy="- backlog_paths: docs/issues")
    folder = units.units_dir(repo, rid)
    assert folder is not None
    tip = integration.ensure_integration(repo, rid, git_runner).tip
    ledger.append(folder, ledger.MERGED, 110.0, unit="w1", commit=tip)
    assert units.set_status(repo, rid, "w2", "blocked")

    bfp = dispatch.backlog_fingerprint(
        repo, run_policy.RunPolicy(backlog_paths=("docs/issues",))
    )
    old_fp = {"fingerprint": bfp, "time": 115.0}
    _ = (folder / dispatch.WAKE_FILE).write_text(json.dumps(old_fp))
    older = handoffs.add_handoff(
        handoffs.HandoffInput("data-engine", "Old", "stale", inbox=True), now=50.0
    )
    _ = wake.record_notified("data-engine", (older.id,), (older.id,))

    status, prompts = ["idle"], []
    opts = dispatch.TickOptions(
        wake=True, git=git_runner, herdr=_stall_herdr(status, prompts)
    )
    assert not dispatch.tick(
        repo, rid, 118.0, replace(opts, dry_run=True)
    ).wake_delivered
    assert not dispatch.tick(repo, rid, 119.0, replace(opts, wake=False)).wake_delivered
    assert prompts == []

    first = dispatch.tick(repo, rid, 120.0, opts)
    assert (first.liveness_idle, first.wake_delivered) == (True, True)
    assert len(prompts) == 1
    assert "skeleton-stall: blocked w2; held w3" in prompts[0][1]
    assert "w4" not in prompts[0][1]
    assert not wake.pointer_mark("data-engine").exists()
    assert json.loads((folder / dispatch.WAKE_FILE).read_text()) == old_fp

    notices = [
        h for h in handoffs.list_handoffs("data-engine", inbox=True) if h.id != older.id
    ]
    assert len(notices) == 1
    msg = notices[0].message
    assert ("w2" in msg, "w3" in msg, "w4" in msg) == (True, True, False)

    ev1 = _stall_events()
    assert (len(ev1), ev1[0]["blocked_skeleton"], ev1[0]["held_units"]) == (
        1,
        ["w2"],
        ["w3"],
    )

    status[0] = "working"
    assert not dispatch.tick(repo, rid, 130.0, opts).wake_delivered
    assert (len(prompts), len(_stall_events())) == (1, 1)

    status[0] = "idle"
    assert dispatch.tick(repo, rid, 140.0, opts).wake_delivered
    assert (len(prompts), len(_stall_events())) == (2, 2)
    assert notices[0].id in prompts[1][1]
    assert len(handoffs.list_handoffs("data-engine", inbox=True)) == 2

    assert handoffs.acknowledge(notices[0], now=145.0) is not None
    assert not dispatch.tick(repo, rid, 150.0, opts).wake_delivered
    assert (len(prompts), len(_stall_events())) == (2, 2)
    assert '"liveness-idle"' not in paths.events_file().read_text()


def test_tick_skeleton_stall_skips_active_worker_spawn_or_deps_refusal(
    tmp_path: Path,
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261216-0742-aaaa"
    _ = _make_run(repo, rid)
    rows = (
        "s1 | Skel1 | unassigned | - | yes | `true`",
        "s2 | Skel2 | unassigned | - | yes | `true`",
        "u1 | NeedsDep | unassigned | s1 | no | `true`",
        "u2 | Held | unassigned | - | no | `true`",
    )
    _ = init_plan(repo, rows, run_id=rid)
    assert units.set_status(repo, rid, "s1", "blocked")
    hcalls: list[list[str]] = []
    opts = dispatch.TickOptions(wake=True, git=git_runner, herdr=fake_herdr(hcalls))
    res = dispatch.tick(repo, rid, 120.0, opts)
    assert (res.spawned, res.wake_delivered) == (("s2",), False)

    folder = units.units_dir(repo, rid)
    assert folder is not None
    tip = integration.ensure_integration(repo, rid, git_runner).tip
    held = claims.claim(
        repo, rid, "s2", "sess-s2", str(repo / ".wt"), f"run/{rid}/s2", 125.0, base=tip
    )
    assert isinstance(held, claims.Claim)
    assert not dispatch.tick(repo, rid, 126.0, opts).wake_delivered
    assert claims.release(repo, rid, "s2", "sess-s2", 127.0)
    ledger.append(folder, ledger.MERGED, 128.0, unit="s2", commit=tip)
    # Remove u2 by blocking it -> only u1 remains, refused on deps (not skeleton).
    assert units.set_status(repo, rid, "u2", "blocked")
    assert not dispatch.tick(repo, rid, 130.0, opts).wake_delivered
    assert not paths.events_file().exists() or (
        '"skeleton-stall"' not in paths.events_file().read_text()
    )


def test_tick_skeleton_stall_initial_busy_leader_flushes_when_resting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261216-0743-bbbb"
    _division_config(tmp_path, monkeypatch, repo)
    _ = _make_run(repo, rid)
    rows = (
        "s1 | Skel | unassigned | - | yes | `true`",
        "u1 | Held | unassigned | - | no | `true`",
    )
    _ = init_plan(repo, rows, run_id=rid)
    assert units.set_status(repo, rid, "s1", "blocked")

    status, prompts = ["working"], []
    opts = dispatch.TickOptions(
        wake=True, git=git_runner, herdr=_stall_herdr(status, prompts)
    )
    # Tick 1 while leader is working: queues notice, arms pointer, holds flush, logs stall.
    assert dispatch.tick(repo, rid, 120.0, opts).wake_delivered
    assert (
        len(prompts),
        len(_stall_events()),
        wake.pointer_mark("data-engine").exists(),
    ) == (
        0,
        1,
        True,
    )
    # Tick 2 still working: no repeat.
    assert not dispatch.tick(repo, rid, 130.0, opts).wake_delivered
    assert (len(prompts), len(_stall_events())) == (0, 1)
    # Tick 3 leader rests: flushes pointer from same tick and logs stall.
    status[0] = "done"
    assert dispatch.tick(repo, rid, 140.0, opts).wake_delivered
    assert (
        len(prompts),
        len(_stall_events()),
        wake.pointer_mark("data-engine").exists(),
    ) == (
        1,
        2,
        False,
    )
    assert "skeleton-stall: blocked s1; held u1" in prompts[0][1]


def test_tick_skeleton_stall_reblock_after_ack_and_same_tick_integrate_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import integrate

    repo, rid = init_repo(tmp_path), "r-20261216-0744-cccc"
    _division_config(tmp_path, monkeypatch, repo)
    _ = _make_run(repo, rid)
    rows = (
        "s1 | Skel | unassigned | - | yes | `true`",
        "u1 | Held | unassigned | - | no | `true`",
    )
    _ = init_plan(repo, rows, run_id=rid)
    units.record_done(rid, "s1", ["true"], 105.0)
    assert units.set_status(repo, rid, "s1", "done")

    def fake_integrate(
        r: Path, run_id: str, **_kw: object
    ) -> list[integrate.MergeResult]:
        _ = units.block_unit(
            r, run_id, units.BlockRequest("s1", "conflict", "int", 110.0)
        )
        return [integrate.MergeResult("s1", "blocked", reason="conflict")]

    monkeypatch.setattr(integrate, "integrate", fake_integrate)
    status, prompts = ["idle"], []
    opts = dispatch.TickOptions(
        wake=True, git=git_runner, herdr=_stall_herdr(status, prompts)
    )
    # Integrate blocks s1 and merges nothing -> same tick reloads state and fires stall.
    assert dispatch.tick(repo, rid, 110.0, opts).wake_delivered
    (first_notice,) = handoffs.list_handoffs("data-engine", inbox=True)
    assert handoffs.acknowledge(first_notice, now=115.0) is not None
    assert not dispatch.tick(repo, rid, 116.0, opts).wake_delivered

    # Unblock and re-block s1 -> new block episode fires a fresh notice and wake.
    assert units.unblock(repo, rid, "s1", "lead", 120.0) == "blocked"
    assert (
        units.block_unit(
            repo, rid, units.BlockRequest("s1", "still broken", "w", 125.0)
        )
        == "todo"
    )
    assert dispatch.tick(repo, rid, 130.0, opts).wake_delivered
    assert len(prompts) == 2
    unread = handoffs.list_handoffs("data-engine", inbox=True)
    assert len(unread) == 1
    assert unread[0].id != first_notice.id


def test_tick_skeleton_stall_standalone_flushes_and_realerts_only_its_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261216-0745-dddd"
    _ = _make_run(repo, rid)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    rows = (
        "s1 | Skel | unassigned | - | yes | `true`",
        "u1 | Held | unassigned | - | no | `true`",
    )
    _ = init_plan(repo, rows, run_id=rid)
    assert units.set_status(repo, rid, "s1", "blocked")
    older = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", "Older unrelated item", "old", inbox=True),
        now=110.0,
    )
    _ = wake.record_notified("oversee", (older.id,), (older.id,))
    status, prompts = ["working"], []
    opts = dispatch.TickOptions(
        wake=True, git=git_runner, herdr=_stall_herdr(status, prompts, "oversee")
    )
    mark = wake.pointer_mark("oversee").with_suffix(".oversee-owed")
    assert not dispatch.tick(repo, rid, 120.0, opts).wake_delivered
    assert mark.exists()
    assert prompts == []

    status[0] = "idle"
    for moment, count in ((130.0, 1), (140.0, 2)):
        assert dispatch.tick(repo, rid, moment, opts).wake_delivered
        assert len(prompts) == count
        assert not mark.exists()
        target, body = prompts[-1]
        assert target == "oversee"
        assert "skeleton-stall: blocked s1; held u1" in body
        assert older.id not in body
    stall = next(
        h for h in handoffs.list_handoffs("oversee", inbox=True) if h.id != older.id
    )

    cfg = paths.config_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    _ = cfg.write_text('[inbox_cutover]\ndivision = "oversee"\nmode = "inbox"\n')
    assert not dispatch.tick(repo, rid, 145.0, opts).wake_delivered
    cfg.unlink()
    assert handoffs.acknowledge(stall, now=148.0) is not None
    assert not dispatch.tick(repo, rid, 150.0, opts).wake_delivered
    assert len(prompts) == 2


def test_tick_skeleton_stall_keeps_consult_wakes_after_stall_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261216-0746-eeee"
    _ = _make_run(repo, rid)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    rows = (
        "s1 | Blocked | unassigned | - | yes | `true` | 1",
        "s2 | Risky | unassigned | - | yes | `true` | 3",
        "s3 | Also risky | unassigned | dep | yes | `true` | 3",
        "dep | Dependency | unassigned | - | no | `true` | 1",
        "u1 | Held | unassigned | - | no | `true` | 1",
    )
    _ = init_plan(repo, rows, run_id=rid, cols=" | irreversibility")
    assert units.set_status(repo, rid, "s1", "blocked")
    assert units.set_status(repo, rid, "dep", "blocked")
    prompts: list[tuple[str, str]] = []
    opts = dispatch.TickOptions(
        wake=True, git=git_runner, herdr=_stall_herdr(["idle"], prompts, "oversee")
    )
    first = dispatch.tick(repo, rid, 120.0, opts)
    assert (first.consult_needed, first.liveness_idle, first.wake_delivered) == (
        ("s2",),
        True,
        True,
    )
    inbox = handoffs.list_handoffs("oversee", inbox=True)
    consult = next(h for h in inbox if "consult needed for s2." in h.message)
    assert any(consult.id in body for _, body in prompts)
    stall = next(h for h in inbox if h.message.startswith("skeleton-stall"))
    assert handoffs.acknowledge(stall, now=125.0) is not None
    folder = units.units_dir(repo, rid)
    assert folder is not None
    tip = integration.ensure_integration(repo, rid, git_runner).tip
    ledger.append(folder, ledger.MERGED, 128.0, unit="dep", commit=tip)

    second = dispatch.tick(repo, rid, 130.0, opts)
    assert (second.consult_needed, second.liveness_idle, second.wake_delivered) == (
        ("s2", "s3"),
        True,
        True,
    )
    consult = next(
        h
        for h in handoffs.list_handoffs("oversee", inbox=True)
        if "consult needed for s2, s3." in h.message
    )
    assert consult.id in prompts[-1][1]
    assert sum("skeleton-stall" in body for _, body in prompts) == 1
