"""Tests for T0 dispatcher (tick), [tiers] config, consult gate, and wakes."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, git, git_runner, init_plan, init_repo
from agent_ops import (
    claims,
    cli,
    cli_parallel,
    codex_fallback,
    config,
    dispatch,
    dispatch_batch,
    dispatch_hosts,
    dispatch_wake,
    herdr_prompt,
    herdr_verify,
    hook,
    integration,
    ledger,
    paths,
    run_policy,
    runs,
    spawn,
    units,
    worker_models,
    worker_slot_identity,
    worker_slot_store,
    worker_slots,
)
from agent_ops.codex_hook_gate import HookCheck
from agent_ops.commands import CommandResult
from agent_ops.declare import Run
from agent_ops.tiers import TierTarget

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import Runner


@pytest.fixture(autouse=True)
def _live_worker_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make pytest the worker process that admission identifies.

    Admission reads the leader of the parent's process group. Under pytest that
    is whatever launched the suite, and a background launcher may have exited.
    """
    real = os.getpgid
    monkeypatch.setattr(
        os, "getpgid", lambda pid: os.getpid() if pid == os.getppid() else real(pid)
    )
    monkeypatch.setattr(os, "getpgrp", os.getpid)


def _make_run(repo: Path, run_id: str) -> Run:
    run = Run(
        run_id,
        "backlog run",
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


def test_config_parses_tiers_and_skips_invalid(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "[tiers]\n"
        'T1 = ["claude:--model haiku", "agy:--model gemini-4-hydrogen-high"]\n'
        'T2-build = ["claude:--model opus", "grok"]\n'
        'T3 = ["codex:--model gpt-6.2-astra"]\nT9 = ["claude"]\n'
    )
    loaded = config.load_config(cfg).tiers
    assert loaded["T1"] == (
        TierTarget("claude", ("--model", "haiku")),
        TierTarget("agy", ("--model", "gemini-4-hydrogen-high")),
    )
    assert loaded["T2-build"] == (
        TierTarget("claude", ("--model", "opus")),
        TierTarget("grok", ()),
    )
    assert loaded["T3"] == (TierTarget("codex", ("--model", "gpt-6.2-astra")),)


def test_spawn_enforces_consult_gate_and_forwards_extra_args(tmp_path: Path) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0200-aaaa"
    _ = _make_run(repo, rid)
    row = ("risky | Risky | unassigned | - | yes | `true` | T3 | 3",)
    _ = init_plan(repo, row, run_id=rid, cols=" | tier | irreversibility")
    calls: list[list[str]] = []
    with pytest.raises(spawn.SpawnError, match="consult approval"):
        _ = spawn.spawn(
            repo, rid, "risky", "codex", fake_herdr(calls), git_runner, now=110.0
        )
    assert units.record_consult(
        repo, rid, units.ConsultRuling("risky", "approve", "ce", 120.0)
    )
    _ = spawn.spawn(
        repo,
        rid,
        "risky",
        "codex",
        fake_herdr(calls),
        git_runner,
        now=130.0,
        extra_args=("--model", "gpt-6.2-astra"),
    )
    start = next(c for c in calls if c[:2] == ["agent", "start"])
    assert (start[-2:], "--yolo" in start) == (["--model", "gpt-6.2-astra"], True)


def test_tick_dry_run_lock_skip_consult_gate_and_auto_refill(tmp_path: Path) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0201-bbbb"
    _ = _make_run(repo, rid)
    rows = (
        "skel | Skel | unassigned | - | yes | `true` | T2-build | 1",
        "hard | Hard | unassigned | - | yes | `true` | T3 | 3",
    )
    _ = init_plan(
        repo,
        rows,
        run_id=rid,
        cols=" | tier | irreversibility",
        policy="- max_workers: 1",
    )
    calls: list[list[str]] = []
    tiers = {"T2-build": (TierTarget("claude", ("--model", "opus")),)}
    opts = dispatch.TickOptions(
        dry_run=True, tiers=tiers, herdr=fake_herdr(calls), git=git_runner
    )
    dry = dispatch.tick(repo, rid, 110.0, opts)
    assert (dry.spawned, dry.consult_needed, calls) == (("skel",), ("hard",), [])

    folder = units.units_dir(repo, rid)
    assert folder is not None
    fd = os.open(folder / dispatch.TICK_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert dispatch.tick(repo, rid, 115.0).skipped_locked
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    live = dispatch.tick(repo, rid, 120.0, replace(opts, dry_run=False))
    assert (live.spawned, live.consult_needed) == (("skel",), ("hard",))
    start = next(c for c in calls if c[:2] == ["agent", "start"])
    assert start[8:10] == ["--dangerously-skip-permissions", "--disallowedTools"]
    assert start[-4:] == ["--model", "opus", "--effort", "low"]


@pytest.mark.parametrize(
    ("dry_run", "holder_status", "unblocked"),
    [
        (False, "done", False),
        (True, "done", True),
        (False, "working", False),
        (False, "blocked", False),
        (False, "", False),
        (True, "unavailable", False),
    ],
)
def test_tick_recovers_expired_claim_only_when_holder_is_inactive(
    tmp_path: Path, dry_run: bool, holder_status: str, unblocked: bool
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0201-bbbb"
    _ = _make_run(repo, rid)
    _ = init_plan(repo, ("skel | Skel | unassigned | - | yes | `true`",), run_id=rid)
    wt = spawn.unit_worktree(repo, rid, "skel")
    br = spawn.unit_branch(rid, "skel")
    git(repo, "worktree", "add", "-b", br, str(wt))
    base = git(repo, "rev-parse", "HEAD")
    first = claims.claim(repo, rid, "skel", "worker", str(wt), br, 200.0, base=base)
    assert isinstance(first, claims.Claim)
    if unblocked:
        assert units.set_status(repo, rid, "skel", "blocked")
        assert units.unblock(repo, rid, "skel", "worker", 1300.0) == "blocked"
    ren = claims.claim(repo, rid, "skel", "worker", str(wt), br, 1301.0, base=base)
    assert isinstance(ren, claims.Claim)
    assert ren.renewed == 1301.0

    stored = units.load_units(repo, rid)
    assert stored is not None
    assert stored.units[0].status == ("todo" if unblocked else "claimed")
    calls: list[list[str]] = []
    opts = dispatch.TickOptions(
        dry_run=dry_run,
        herdr=fake_herdr(calls, holder_status=holder_status),
        git=git_runner,
    )
    exp = ("skel",) if holder_status in {"done", ""} else ()
    assert dispatch.tick(repo, rid, 1302.0 + ren.ttl_s, opts).spawned == exp
    started = any(a[:2] == ["agent", "start"] for a in calls)
    assert started == (bool(exp) and not dry_run)
    if holder_status == "done" and not dry_run:
        assert claims.held_by(repo, rid, "worker") is None
        after = units.load_units(repo, rid)
        assert after is not None
        assert after.units[0].status == "todo"
    else:
        assert (units.load_units(repo, rid), claims.held_by(repo, rid, "worker")) == (
            stored,
            ren,
        )


@pytest.mark.parametrize("status", ["done", "idle", "working", "unavailable"])
@pytest.mark.parametrize("consult", [False, True])
def test_tick_reconciles_unexpired_claim(
    tmp_path: Path, status: str, consult: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0201-bbbb"
    _ = _make_run(repo, rid)
    tier, risk = ("T3", 3) if consult else ("T2-build", 1)
    _ = init_plan(
        repo,
        (f"skel | Skel | unassigned | - | yes | `true` | {tier} | {risk}",),
        run_id=rid,
        cols=" | tier | irreversibility",
        policy="- max_workers: 1",
    )
    wt = spawn.unit_worktree(repo, rid, "skel")
    br = spawn.unit_branch(rid, "skel")
    git(repo, "worktree", "add", "-b", br, str(wt))
    folder = units.units_dir(repo, rid)
    assert folder is not None
    with runs.locked_run(rid) as run:
        assert run
        run.sessions.append("worker")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    first = claims.claim(
        repo,
        rid,
        "skel",
        "worker",
        str(wt),
        br,
        200.0,
        base=git(repo, "rev-parse", "HEAD"),
    )
    assert isinstance(first, claims.Claim)
    # Launch verification can record the spawn after the worker has claimed.
    ledger.append(folder, "spawn", 200.5, unit="skel", prompted=True)
    calls: list[list[str]] = []
    opts = dispatch.TickOptions(
        herdr=fake_herdr(calls, holder_status=status), git=git_runner
    )
    stopped = status in {"done", "idle"}
    expected_spawn = ("skel",) if stopped and not consult else ()
    preview = dispatch.tick(repo, rid, 201.0, replace(opts, dry_run=True))
    # The holder has not yet exited, even if Herdr reports idle.
    assert (preview.spawned, preview.liveness_idle) == ((), False)
    assert claims.held_by(repo, rid, "worker") == first
    monkeypatch.setattr(worker_slot_store, "exited", lambda _: stopped)
    result = dispatch.tick(repo, rid, 202.0, opts)
    assert (result.spawned, result.liveness_idle) == (
        expected_spawn,
        stopped and consult,
    )
    assert claims.held_by(repo, rid, "worker") == (None if stopped else first)
    if stopped:
        assert not claims.renew(repo, rid, "skel", "worker", 265.0)
        if consult:
            assert dispatch.tick(repo, rid, 266.0, opts).liveness_idle


def _setup_override(monkeypatch: pytest.MonkeyPatch, override: str | None) -> None:
    from agent_ops import quota_select

    if override == "worker-cutoff":
        state = paths.state_dir()
        state.mkdir(parents=True)
        (state / "worker-codex-until").write_text("2099-01-01T00:00:00+00:00")
        monkeypatch.setattr(worker_models, "_check_codex_worker_quota", lambda: None)
    elif override:
        monkeypatch.setattr(
            quota_select,
            "active_override",
            lambda _r: ("codex", quota_select.model_args_for("codex", override)),
        )
        monkeypatch.setenv("AGENT_OPS_CODEX_MODELS", "gpt-6.1-sol")


@pytest.mark.parametrize(
    ("kind", "configured_tier", "blocked", "model", "override"),
    [
        ("claude", False, False, None, None),
        ("claude", True, False, None, None),
        ("codex", False, True, None, None),
        ("codex", False, False, None, None),
        ("claude", True, False, "haiku", None),
        ("codex", True, False, "gpt-6.1-sol", None),
        ("claude", True, False, "haiku", "gpt-6.2-sol"),
        ("agy", True, False, None, "gpt-6.2-sol"),
        ("agy", True, False, None, "worker-cutoff"),
        ("claude", True, False, "haiku", "worker-cutoff"),
        ("codex", True, False, "gpt-6.1-sol", "gpt-6.2-sol"),
        ("codex", True, False, "gpt-6.1-sol", "worker-cutoff"),
        (None, True, True, None, "gpt-6.2-sol"),
        (None, True, True, None, "worker-cutoff"),
        (None, True, False, None, "gpt-6.2-sol"),
        (None, True, False, None, "worker-cutoff"),
    ],
)
def test_tick_keeps_kind_from_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str | None,
    configured_tier: bool,
    blocked: bool,
    model: str | None,
    override: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import quota_select

    repo = init_repo(tmp_path)
    _setup_override(monkeypatch, override)
    if blocked:
        monkeypatch.setattr(
            codex_fallback,
            "check_pane",
            lambda *_a: (HookCheck(untrusted=("project-hook",)), repo),
        )
    plan = init_plan(
        repo,
        ("skel | Skel | unassigned | - | yes | `true` | T2-build",),
        cols=" | tier",
    )
    argv = ["start", "4h", "--plan", str(plan)]
    if kind:
        argv += ["--kind", kind]
    if model:
        argv += ["--model", model]
    assert cli.main(argv, now=100.0, cwd=str(repo)) == 0
    (run,) = runs.all_runs()
    calls: list[list[str]] = []
    qcalls: list[list[str]] = []

    def quota(args: Sequence[str]) -> CommandResult:
        qcalls.append(list(args))
        return CommandResult(0, '{"kind":"codex"}', "")

    tier = (
        TierTarget("codex", ("--model=gpt-6.2-sol",)),
        TierTarget("claude", ("--model", "sonnet")),
    )
    opts = dispatch.TickOptions(
        tiers={"T2-build": tier} if configured_tier else None,
        herdr=fake_herdr(calls),
        git=git_runner,
        quota_runner=quota,
    )
    spawned = dispatch.tick(repo, run.id, 200.0, opts).spawned
    if blocked:
        assert not spawned
        assert not any(a[:2] == ["agent", "start"] for a in calls)
        assert ["pane", "close", "w1:p1"] in calls
        assert "Codex hooks need review" in paths.events_file().read_text()
        return
    assert spawned == ("skel",)
    start = next(a for a in calls if a[:2] == ["agent", "start"])
    eff = kind or ("codex" if override else "claude")
    assert start[3:5] == ["--kind", eff]
    assert all(call[:1] == ["status"] for call in qcalls)
    fb = "sonnet" if configured_tier else "claude-opus-5-6"
    exp = model or {
        "codex": "gpt-6.2-sol",
        "agy": quota_select.WORKER_AGY_MODEL,
        "claude": fb,
    }.get(eff)
    flag = "-m" if eff == "codex" else "--model"
    if exp:
        assert start[start.index(flag) + 1] == exp
        assert not any(a.startswith("--model=") for a in start)
    if eff == "codex":
        assert "model_reasoning_effort=low" in start
    folder = units.units_dir(repo, run.id)
    assert folder is not None
    (entry,) = [e for e in ledger.read(folder) if e.kind == "spawn"]
    assert (entry.fields["model"], run.worker_model) == (exp, model)
    _ = capsys.readouterr()
    assert cli.main(["status", run.id, "--json"], now=200.0) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["worker_model"] == model
    assert st["worker_models"] == ({"skel": exp} if exp else {})
    assert cli.main(["status", run.id], now=200.0) == 0
    if exp:
        assert exp in capsys.readouterr().out


def test_tick_book_workbench_liveness_idle_queues_one_durable_wake(
    tmp_path: Path,
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0202-cccc"
    _ = _make_run(repo, rid)
    (repo / "docs" / "issues").mkdir(parents=True)
    (repo / "docs" / "issues" / "01-proposed.md").write_text(
        "Request state: Proposed\n"
    )
    _ = init_plan(
        repo,
        ("skel | Skel | unassigned | - | yes | `true`",),
        run_id=rid,
        policy="- backlog_paths: docs/issues",
    )
    units.record_done(rid, "skel", ["true"], 110.0)
    _ = units.set_status(repo, rid, "skel", "done")
    folder = units.units_dir(repo, rid)
    assert folder is not None
    _ = integration.ensure_integration(repo, rid, git_runner)
    ledger.append(
        folder, ledger.MERGED, 115.0, unit="skel", commit=git(repo, "rev-parse", "HEAD")
    )

    def fail_r(_a: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "offline")

    ok_calls: list[list[str]] = []

    def ok_n(argv: Sequence[str]) -> CommandResult:
        ok_calls.append(list(argv))
        return CommandResult(0, "ok", "")

    wf = folder / dispatch.WAKE_FILE
    opts = dispatch.TickOptions(wake=True, git=git_runner, collie=fail_r, notify=fail_r)
    first = dispatch.tick(repo, rid, 120.0, opts)
    assert (first.liveness_idle, first.wake_delivered, wf.is_file()) == (
        True,
        True,
        True,
    )
    second = dispatch.tick(repo, rid, 130.0, replace(opts, notify=ok_n))
    assert (second.liveness_idle, second.wake_delivered, ok_calls) == (True, False, [])
    assert wf.is_file()
    assert cli.main(["tick", rid, "--dry-run"], now=150.0) == 0


def test_backlog_fingerprint_paths_and_cmd(tmp_path: Path) -> None:
    repo, fp, pol = (
        init_repo(tmp_path),
        dispatch.backlog_fingerprint,
        run_policy.RunPolicy,
    )
    assert (fp(repo, None), fp(repo, pol(backlog_paths=("missing",)))) == ("", "")
    (repo / "backlog.md").write_text("item 1\n")
    fp_file = fp(repo, pol(backlog_paths=("backlog.md",)))
    fp_cmd = fp(repo, pol(backlog_cmd=("echo", "open-1")))
    assert (len(fp_file), len(fp_cmd), fp_cmd != fp_file) == (16, 16, True)
    assert fp(repo, pol(backlog_cmd=("echo", "   "))) == ""
    assert fp(repo, pol(backlog_cmd=("false",))) == ""


@pytest.mark.parametrize(
    ("mode", "expected_delivery"), [("hold", False), ("inbox", True)]
)
def test_tick_consult_respects_cutover_queue_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, expected_delivery: bool
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cfg = paths.config_file()
    cfg.parent.mkdir(parents=True)
    cfg.write_text(f'[inbox_cutover]\ndivision = "oversee"\nmode = "{mode}"\n')
    repo = init_repo(tmp_path)
    run = _make_run(repo, "r-20261206-0303-dddd")
    folder = tmp_path / "folder"
    folder.mkdir()
    receipt = folder / dispatch.WAKE_FILE
    receipt.write_text(json.dumps({"fingerprint": "previous", "time": 150.0}))
    before = receipt.read_bytes()
    hcalls: list[list[str]] = []
    ncalls: list[list[str]] = []
    agents = [{"name": "oversee", "agent_status": "idle", "focused": True}]

    def herdr(args: Sequence[str]) -> CommandResult:
        hcalls.append(list(args))
        return CommandResult(0, json.dumps({"result": {"agents": agents}}), "")

    def notify(args: Sequence[str]) -> CommandResult:
        ncalls.append(list(args))
        return CommandResult(0, "", "")

    for allow in (False, True):
        req = dispatch_wake.WakeRequest(
            repo,
            run,
            folder,
            205.0,
            0,
            (),
            0,
            ("u1",),
            None,
            allow,
            False,
            herdr=herdr,
            notify=notify,
        )
        idle, dlv, _ = dispatch_wake.evaluate_wake(req)
        assert (idle, dlv, ncalls) == (True, allow and expected_delivery, [])
        assert (receipt.read_bytes() != before) is dlv
    assert not hcalls
    assert '"liveness-idle"' in paths.events_file().read_text()


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (
            (),
            (
                "--model",
                "grok-4.7[fast=false,context=500k]",
                "--reasoning-effort",
                "medium",
            ),
        ),
        (("-m=grok-4.7", "--effort=medium"), ("-m=grok-4.7", "--effort=medium")),
        (
            ("--model=grok-4.7-build-fast",),
            ("--model=grok-4.7-build-fast", "--reasoning-effort", "medium"),
        ),
    ],
)
def test_resolve_grok_tier_args(
    args: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    tiers = {"T1": (TierTarget("grok", args),)}
    assert dispatch_batch.resolve_target("T1", tiers) == ("grok", expected)


def test_resolve_target_slots_readonly_exempt_and_spawn_error(tmp_path: Path) -> None:
    rt = dispatch_batch.resolve_target
    tiers = {"T1": (TierTarget("bogus", ("--x",)), TierTarget("codex", ("-m", "a")))}
    assert (rt("T1", tiers), rt("T3", tiers), rt("T2-build", None)) == (
        ("codex", ("-m", "a", "-c", "model_reasoning_effort=medium")),
        ("claude", ()),
        ("claude", ()),
    )
    repo, rid = init_repo(tmp_path), "r-20261206-0404-eeee"
    _ = _make_run(repo, rid)
    rows = (
        "b1 | B1 | unassigned | - | no | `true` | build | T2-build",
        "b2 | B2 | unassigned | - | no | `true` | build | T2-build",
        "b3 | B3 | unassigned | - | no | `true` | build | T2-build",
        "r1 | R1 | unassigned | - | no | `true` | research | T1",
    )
    _ = init_plan(repo, rows, run_id=rid, cols=" | mode | tier")
    folder, loaded = units.units_dir(repo, rid), units.load_units(repo, rid)
    assert folder is not None
    assert loaded is not None

    base = git(repo, "rev-parse", "HEAD")
    _ = claims.claim(
        repo,
        rid,
        "b1",
        "sess-1",
        str(repo / ".wt"),
        f"run/{rid}/u/b1",
        now=200.0,
        base=base,
    )
    ledger.append(folder, "spawn", 120.0, unit="b2")
    ledger.append(folder, "spawn", 119.0, unit="b3")
    ledger.append(folder, "spawn", 290.0, unit="r1")
    active = claims.live_units(repo, rid, 300.0)
    assert dispatch_batch.active_writable_count(folder, 300.0, loaded, active) == 2

    bs = dispatch_batch.BatchSpawn
    assert dispatch_batch.spawn_ready(
        bs(repo, rid, loaded.units, 0, 300.0, True, None, None, git_runner)
    ) == ("r1",)

    def broken(_a: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "herdr down")

    failed = dispatch_batch.spawn_ready(
        bs(repo, rid, [loaded.units[1]], 1, 300.0, False, None, broken, git_runner)
    )
    assert (failed, '"tick-spawn-pending"' in paths.events_file().read_text()) == (
        (),
        True,
    )


def test_tick_guards_for_inactive_draining_deadline_and_unapproved(
    tmp_path: Path,
) -> None:
    repo, empty, rid = (
        init_repo(tmp_path),
        dispatch.TickResult(),
        "r-20261206-0505-ffff",
    )
    assert dispatch.tick(repo, "r-missing", 100.0) == empty
    run = _make_run(repo, rid)
    held = dispatch.tick(repo, rid, 200.0)  # unapproved: nothing but the reason
    assert held == dispatch.TickResult(held=held.held)
    assert held.held
    assert dispatch.tick(repo, rid, run.deadline) == empty
    with runs.locked_run(rid) as locked:
        assert locked is not None
        locked.draining_since = 250.0
    assert dispatch.tick(repo, rid, 260.0) == empty
    with runs.locked_run(rid) as locked:
        assert locked is not None
        locked.draining_since, locked.status = None, "stopped"
    assert dispatch.tick(repo, rid, 260.0) == empty


def test_tick_integrates_done_unit_and_spawns_unlocked_dependent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0606-1111"
    _ = _make_run(repo, rid)
    rows = (
        "u1 | First | unassigned | - | yes | `true`",
        "u2 | Second | unassigned | u1 | no | `true`",
    )
    _ = init_plan(repo, rows, run_id=rid, policy="- max_workers: 1", commit=True)
    _ = integration.ensure_integration(repo, rid, git_runner)

    with runs.locked_run(rid) as run:
        assert run
        run.sessions.extend(["s1", "s2"])
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    ubr = integration.unit_branch(rid, "u1")
    assert isinstance(
        claims.claim(repo, rid, "u1", "s1", str(repo / "u1"), ubr, 105.0, base="main"),
        claims.Claim,
    )
    git(repo, "checkout", "-b", ubr, integration.integration_branch(rid))
    (repo / "u1.txt").write_text("done\n")
    git(repo, "add", "u1.txt")
    git(repo, "commit", "-m", "u1 work")
    git(repo, "checkout", "main")
    units.record_done(rid, "u1", ["true"], 110.0)
    _ = units.set_status(repo, rid, "u1", "done")

    hcalls: list[list[str]] = []
    opts = dispatch.TickOptions(dry_run=True, git=git_runner, herdr=fake_herdr(hcalls))
    dry = dispatch.tick(repo, rid, 120.0, opts)
    assert (dry.integrated, dry.spawned) == ((), ())
    assert claims.release(repo, rid, "u1", "s1", 125)
    assert not dispatch.tick(repo, rid, 126, replace(opts, dry_run=False)).spawned
    monkeypatch.setattr(worker_slot_store, "exited", lambda _: True)
    for module in (worker_slots, worker_slot_identity):
        monkeypatch.setattr(module, "process_identity", lambda _: "replacement-process")
    real = dispatch.tick(repo, rid, 130.0, replace(opts, dry_run=False))
    assert (real.integrated, real.spawned, claims.holder_of(repo, rid, "u1")) == (
        (),
        ("u2",),
        "",
    )
    monkeypatch.setattr(worker_slot_store, "exited", lambda _: False)
    token = next(v for c in hcalls for v in c if v.startswith(worker_slots.TOKEN + "="))
    monkeypatch.setenv(worker_slots.TOKEN, token.split("=", 1)[1])
    assert isinstance(
        claims.claim(
            repo,
            rid,
            "u2",
            "s2",
            str(spawn.unit_worktree(repo, rid, "u2")),
            integration.unit_branch(rid, "u2"),
            131.0,
            base="main",
        ),
        claims.Claim,
    )


@pytest.mark.parametrize("policy", ["", "- backlog_paths: backlog"])
def test_tick_closes_only_finished_finite_runs(tmp_path: Path, policy: str) -> None:
    repo = init_repo(tmp_path)
    run = _make_run(repo, "r-finished")
    _ = init_plan(
        repo,
        ("r1 | Review | unassigned | - | no | `true` | review",),
        run_id=run.id,
        cols=" | mode",
        policy=policy,
    )
    assert isinstance(
        claims.claim(repo, run.id, "r1", "s1", str(repo), "main", 105.0, base="main"),
        claims.Claim,
    )
    units.record_done(run.id, "r1", ["true"], 110.0)
    _ = units.set_status(repo, run.id, "r1", "done")
    assert not dispatch.tick(repo, run.id, 120.0).closed
    if not policy:
        assert (
            "waiting for active claims: r1"
            in cli.summary_format.format_blockers_line(run, 120.0)
        )
    assert claims.release(repo, run.id, "r1", "s1", 121.0)
    assert dispatch.tick(
        repo, run.id, 130.0, dispatch.TickOptions(dry_run=True)
    ).closed == (not policy)
    assert runs.load_run(run.id) == run
    assert dispatch.tick(repo, run.id, 140.0).closed == (not policy)
    saved = runs.load_run(run.id)
    assert saved is not None
    assert saved.status == ("running" if policy else "ended")


@pytest.fixture
def writable_completion(tmp_path: Path) -> tuple[Path, Run, str, claims.Claim]:
    repo = init_repo(tmp_path)
    run = _make_run(repo, "r-awaiting-land")
    _ = init_plan(repo, ("u1 | Build | unassigned | - | yes | `true`",), run_id=run.id)
    branch = integration.ensure_integration(repo, run.id, git_runner).branch
    tree = tmp_path / "worker"
    git(repo, "worktree", "add", "-b", "worker", str(tree))
    held = claims.claim(
        repo, run.id, "u1", "s1", str(tree), "worker", 105.0, base="main"
    )
    assert isinstance(held, claims.Claim)
    git(repo, "checkout", branch)
    git(repo, "commit", "--allow-empty", "-m", "work integrated")
    git(repo, "checkout", "main")
    units.record_done(run.id, "u1", ["true"], 110.0)
    _ = units.set_status(repo, run.id, "u1", "done")
    return repo, run, branch, held


def _record_merge(repo: Path, run: Run, commit: str) -> None:
    folder = units.units_dir(repo, run.id)
    assert folder is not None
    ledger.append(folder, ledger.MERGED, 110.0, unit="u1", commit=commit)


def test_tick_waits_for_writable_work_to_land(
    writable_completion: tuple[Path, Run, str, claims.Claim],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, run, branch, held = writable_completion
    _record_merge(repo, run, git(repo, "rev-parse", branch))
    assert not dispatch.tick(repo, run.id, 120.0).closed
    assert cli.main(["status", run.id], now=120.0) == 0
    assert "Status: complete, awaiting landing\n" in capsys.readouterr().out
    assert cli.main(["list"], now=120.0) == 0
    assert "complete, awaiting landing" in capsys.readouterr().out

    def jstatus(now: float) -> dict[str, object]:
        assert cli.main(["status", run.id, "--json"], now=now) == 0
        return json.loads(capsys.readouterr().out)

    st = jstatus(120.0)
    prog = st["progress"]
    assert isinstance(prog, dict)
    assert (st["status"], prog["merged"], prog["todo"]) == (
        "complete, awaiting landing",
        1,
        0,
    )
    assert runs.load_run(run.id) == run
    git(repo, "merge", "--no-ff", branch, "-m", "land build")
    assert jstatus(125.0)["status"] == "complete"
    assert dispatch.tick(repo, run.id, 130.0).closed
    assert claims.held_by(repo, run.id, held.holder) == held
    assert jstatus(131.0)["status"] == "ended"


@pytest.mark.parametrize("merged", [False, True])
def test_live_claim_renewal_requires_unmerged_unit(
    writable_completion: tuple[Path, Run, str, claims.Claim], merged: bool
) -> None:
    repo, run, branch, held = writable_completion
    _record_merge(repo, run, git(repo, "rev-parse", branch) if merged else "missing")
    now = held.renewed + claims.RENEW_SECONDS
    payload = {
        "session_id": held.holder,
        "cwd": held.worktree,
        "tool_name": "Read",
        "tool_input": {"file_path": f"{held.worktree}/README.md"},
    }
    _ = hook.handle(
        "claude", "PreToolUse", payload, environ={"AGENT_RUNS_RUN_ID": run.id}, now=now
    )
    exp = held if merged else replace(held, renewed=now)
    assert claims.held_by(repo, run.id, held.holder) == exp
    assert claims.renew(repo, run.id, held.unit, held.holder, now + 1) == (not merged)
    rep = claims.claim(
        repo,
        run.id,
        held.unit,
        held.holder,
        held.worktree,
        held.branch,
        now + 2,
        base=held.base,
    )
    assert rep == ("done" if merged else replace(held, renewed=now + 2))
    if merged:
        assert not claims.renew(repo, run.id, held.unit, held.holder, now + held.ttl_s)


def test_tick_consult_ruling_unlocks_and_stale_ruling_reblocks(tmp_path: Path) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0707-2222"
    _ = _make_run(repo, rid)
    rows = ("u1 | Hard | unassigned | - | no | `true` | T3 | 3",)
    cols, pol = " | tier | irreversibility", "- allow_proposed_up_to_rev: 2"
    _ = init_plan(repo, rows, run_id=rid, cols=cols, policy=pol)
    assert units.plan_state(repo, rid).approval is not None
    units.record_consult(
        repo, rid, units.ConsultRuling("u1", "approve", "sess-consult", 110.0)
    )
    ok = dispatch.tick(repo, rid, 120.0, dispatch.TickOptions(dry_run=True))
    assert (ok.spawned, ok.consult_needed) == (("u1",), ())
    _ = init_plan(
        repo,
        (*rows, "u2 | Safe | unassigned | - | no | `true` | T1 | 1"),
        run_id=rid,
        cols=cols,
        policy=pol,
        now=130.0,
    )
    stale = dispatch.tick(repo, rid, 140.0, dispatch.TickOptions(dry_run=True))
    assert (stale.spawned, stale.consult_needed) == ((), ("u1", "u2"))


@pytest.mark.parametrize(
    "blocked", ["", "old idle", "Hooks need review", "\u276f draft", "unreadable"]
)
def test_tick_respects_policy_max_workers_and_skips_integrate_for_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    repo, rid = init_repo(tmp_path), "r-20261206-0808-3333"
    _ = _make_run(repo, rid)
    rows = (
        "r1 | Res | unassigned | - | no | `true` | research",
        "b1 | B1 | unassigned | - | no | `true` | build",
        "b2 | B2 | unassigned | - | no | `true` | build",
    )
    _ = init_plan(repo, rows, run_id=rid, cols=" | mode", policy="- max_workers: 1")
    units.record_done(rid, "r1", ["true"], 110.0)
    _ = units.set_status(repo, rid, "r1", "done")

    gcalls: list[list[str]] = []

    def spy_git(argv: Sequence[str]) -> CommandResult:
        gcalls.append(list(argv))
        return git_runner(argv)

    hcalls: list[list[str]] = []
    monkeypatch.setattr(
        herdr_verify,
        "start_agent_verified",
        lambda *args: herdr_verify.VerifiedLaunch(False, waiting_on_prompt=True),
    )
    res = dispatch.tick(
        repo, rid, 120.0, dispatch.TickOptions(git=spy_git, herdr=fake_herdr(hcalls))
    )
    assert (res.integrated, res.spawned) == ((), ("b1",))
    assert not any("merge" in call for call in gcalls)

    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _: None)
    folder = units.units_dir(repo, rid)
    assert folder is not None
    fields = ledger.read(folder)[-1].fields
    assert fields["prompted"] is False
    row = {"pane_id": fields["pane"], "agent": "claude", "agent_status": "idle"}
    del hcalls[:]
    runner = fake_herdr(hcalls)

    def herdr(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "get"]:
            return CommandResult(0, json.dumps({"result": {"agent": row}}), "")
        if args[:2] == ["agent", "read"] and blocked not in {"", "old idle"}:
            return CommandResult(0, blocked, "")
        return runner(args)

    opts = dispatch.TickOptions(herdr=herdr, git=spy_git)
    exp = ("b1",) if blocked in {"", "old idle"} else ()
    now = 1400 if blocked else 122
    assert dispatch.tick(repo, rid, now, opts).spawned == exp
    assert not dispatch.tick(repo, rid, now + 1, opts).spawned
    assert sum(c[:2] == ["agent", "prompt"] for c in hcalls) == len(exp)
    assert not any(c[:2] == ["agent", "start"] for c in hcalls)


def test_periodic_tick_queues_each_live_run_and_dispatch_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Run("r-slow", "work", 1.0, 200.0, 0.0, 1, units_repo=str(tmp_path))
    live = [
        run,
        replace(run, id="r-fast"),
        replace(run, id="r-expired", deadline=100.0),
        replace(run, id="r-draining", draining_since=90.0),
        replace(run, id="r-paused", status="paused"),
        replace(run, id="r-no-units", units_repo=None),
    ]
    monkeypatch.setattr(dispatch, "all_runs", lambda: live)

    def fail_inline(*_a: object) -> None:
        raise AssertionError("scheduled tick ran a job inline")

    calls: list[list[str]] = []

    def runner(program: str, *, seconds: float) -> Runner:
        assert (program, seconds < 120) == ("systemctl", True)
        return lambda a: calls.append(list(a)) or CommandResult(0)

    monkeypatch.setattr(dispatch, "tick", fail_inline)
    monkeypatch.setattr(cli_parallel, "integrate_completed", fail_inline)
    monkeypatch.setattr(dispatch, "make_runner", runner)
    assert cli.main(["tick-schedule"], now=100.0) == 0
    assert calls == [
        [
            "--user",
            "start",
            "--no-block",
            "agent-ops-tick-run@r-slow.service",
            "agent-ops-tick-run@r-fast.service",
            "agent-ops-tick-dispatches.service",
        ]
    ]


def test_periodic_dispatch_merges_skip_run_ticks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_inline(*_a: object) -> None:
        raise AssertionError("dispatch worktree merge ran a tick")

    merges: list[bool] = []
    monkeypatch.setattr(dispatch, "tick", fail_inline)
    monkeypatch.setattr(
        cli_parallel, "integrate_completed", lambda: merges.append(True) or []
    )
    assert (cli.main(["tick-dispatches"], now=100.0), merges) == (0, [True])


def test_manual_tick_integrates_dispatches_unless_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    merges: list[bool] = []
    monkeypatch.setattr(
        cli_parallel, "integrate_completed", lambda: merges.append(True) or []
    )
    assert (cli_parallel.cmd_tick("", True, False, {}, 100.0), merges) == (0, [])
    assert (cli_parallel.cmd_tick("", False, False, {}, 100.0), merges) == (0, [True])


def test_unit_host_and_worker_pin_honor_explicit_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import quota_select, unit_rows

    def fail_pin() -> bool:
        raise worker_models.WorkerPolicyError("codex pin checked")

    def fail_ovr(_r: str) -> tuple[dispatch_batch.Kind, tuple[str, ...]] | None:
        raise quota_select.OverrideError("override checked")

    monkeypatch.setattr(worker_models, "codex_workers_only", fail_pin)
    monkeypatch.setattr(quota_select, "active_override", fail_ovr)
    row = unit_rows.Unit("u1", "Unit", ("m",), (), False, "true")
    req = dispatch_batch.BatchSpawn(
        tmp_path, "r-1", (row,), 1, 100.0, False, None, None, git_runner
    )
    uh, wp, herdr = dispatch_hosts.unit_host, dispatch_batch._worker_pin, fake_herdr([])
    run = Run("r-1", "goal", 1.0, 200.0, 100.0, 1, worker_kind="agy")
    agy_def = ("agy", ("--model", quota_select.WORKER_AGY_MODEL), True)
    unp = replace(run, worker_kind=None)
    cust = replace(run, worker_model="gemini-4-hydrogen-high")

    assert wp(replace(req, worker_kind="agy"), row) is None
    assert uh(run, None, "build", {}, herdr) == agy_def
    assert uh(cust, None, "build", {}, herdr) == (
        "agy",
        ("--model", "gemini-4-hydrogen-high"),
        False,
    )
    assert uh(unp, "agy", "build", {}, herdr) == agy_def
    assert uh(unp, "bogus", "build", {}, herdr) is None

    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: False)
    c_run = replace(run, worker_kind="codex", worker_model="gpt-6.1-sol")
    low = ("-c", "model_reasoning_effort=low")
    assert wp(replace(req, worker_kind="codex"), row) is None
    assert uh(c_run, None, "build", {}, herdr) == (
        "codex",
        ("-m", "gpt-6.1-sol", *low),
        False,
    )
    monkeypatch.setattr(
        quota_select, "active_override", lambda _r: ("codex", ("-m", "gpt-6.2-sol"))
    )
    assert wp(req, row) == ("codex", ("-m", "gpt-6.2-sol"))
    assert uh(unp, None, "build", {}, herdr) == ("codex", ("-m", "gpt-6.2-sol"), False)
    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: True)
    assert wp(req, row) == ("codex", ("-m", "gpt-6.2-sol", *low))
    assert uh(unp, None, "build", {}, herdr) == (
        "codex",
        ("-m", "gpt-6.2-sol", *low),
        False,
    )
    assert uh(c_run, None, "build", {}, herdr) == (
        "codex",
        ("-m", "gpt-6.1-sol", *low),
        False,
    )


def test_resume_and_recover_honor_explicit_non_codex_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_pin() -> bool:
        raise worker_models.WorkerPolicyError("codex pin unreadable")

    def fail_res(*_a: object, **_k: object) -> spawn.ResumeResult:
        raise worker_models.WorkerPolicyError("quota exhausted")

    runs.create_run(Run("r-agy", "goal", 1.0, 200.0, 100.0, 1, worker_kind="agy"))
    runs.create_run(Run("r-auto", "goal", 1.0, 200.0, 100.0, 1))
    payload = json.dumps({"result": {"agent": {"pane_id": "w1:p1", "agent": "agy"}}})

    def herdr(_args: Sequence[str]) -> CommandResult:
        return CommandResult(0, payload, "")

    monkeypatch.setattr(worker_models, "codex_workers_only", fail_pin)
    assert spawn._check_agent_pane(herdr, "w-agy", "w1:p1", "r-agy")["agent"] == "agy"
    with pytest.raises(worker_models.WorkerPolicyError, match="unreadable"):
        _ = spawn._check_agent_pane(herdr, "w-agy", "w1:p1", "r-auto")

    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: True)
    assert spawn._check_agent_pane(herdr, "w-agy", "w1:p1", "r-agy")["agent"] == "agy"
    with pytest.raises(spawn.SpawnError, match="not Codex"):
        _ = spawn._check_agent_pane(herdr, "w-agy", "w1:p1", "r-auto")

    entry = ledger.Entry(10.0, "spawn", {"prompted": False})
    monkeypatch.setattr(dispatch_batch, "latest_spawn", lambda *_a: entry)
    monkeypatch.setattr(dispatch_batch.units, "units_dir", lambda *_a: tmp_path)
    monkeypatch.setattr(dispatch_batch, "resume", fail_res)
    req = dispatch_batch.BatchSpawn(
        tmp_path, "r-auto", (), 1, 50.0, False, None, None, git_runner
    )
    assert dispatch_batch._recover(req, "u1", herdr) == (False, False)


def test_tick_wake_writes_pointer_for_division_lead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "cfg" / "agent-ops"
    cfg.mkdir(parents=True)
    repo = init_repo(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    _ = (cfg / "config.toml").write_text(
        f'[divisions.agent-practice]\nshort = "ap"\nrepos = ["{repo}"]\n'
    )
    run = _make_run(repo, "r-20261215-0101-abcd")
    req = dispatch_wake.WakeRequest(
        repo, run, tmp_path, 205.0, 0, (), 0, ("u1",), None, True, False
    )
    assert dispatch_wake.evaluate_wake(req) == (True, True, "")
    mark = dispatch_wake.wake.pointer_mark("agent-practice")
    assert mark.read_text(encoding="utf-8").strip() == "ovr-ap"


def test_pending_slots_direct_claim_drain_and_generation_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, rid = init_repo(tmp_path), "r-slots"
    _ = _make_run(repo, rid)
    with runs.locked_run(rid) as run:
        assert run
        run.sessions.extend(["worker", "late"])
    rows = tuple(f"{key} | Build | unassigned | - | yes | `true`" for key in "abcde")
    _ = init_plan(repo, rows, run_id=rid, policy="- max_workers: 4")
    for key in "abc":
        assert worker_slots.transition(
            worker_slots.SlotRequest(repo, rid, key, str(repo / key), 100), "launch"
        )
    env = {"HERDR_PANE_ID": "w1:p1"}
    current = claims.claim(
        repo, rid, "d", "worker", str(repo / "d"), "d", 200, base="main", environ=env
    )
    assert isinstance(current, claims.Claim)
    assert claims.renew(repo, rid, "d", "worker", 300, environ=env)
    assert not claims.renew(
        repo, rid, "d", "worker", 301, environ={"HERDR_PANE_ID": "wrong"}
    )
    with pytest.raises(ValueError, match="limit"):
        _ = worker_slots.transition(
            worker_slots.SlotRequest(repo, rid, "e", str(repo / "e"), 1600), "launch"
        )
    assert claims.tool_slot(repo, rid, current, 320, claims.ToolCheck(env, "call-1"))
    assert claims.release(repo, rid, "d", "worker", 330)
    monkeypatch.setattr(worker_slot_store, "exited", lambda _: True)
    with pytest.raises(ValueError, match="limit"):
        _ = worker_slots.transition(
            worker_slots.SlotRequest(repo, rid, "e", str(repo / "e"), 1700), "launch"
        )
    worker_slots.finish_tool(repo, rid, "worker", env, "call-1")
    assert (
        claims.claim(
            repo,
            rid,
            "d",
            "worker",
            str(repo / "d"),
            "d",
            1710,
            base="main",
            environ=env,
        )
        == "workers"
    )
    generation = worker_slots.transition(
        worker_slots.SlotRequest(repo, rid, "e", str(repo / "e"), 1750), "launch"
    )
    with pytest.raises(ValueError, match="stale"):
        _ = worker_slots.transition(
            worker_slots.SlotRequest(repo, rid, "e", str(repo / "e"), 1751),
            "prompt",
            generation=generation + "x",
            pane="w1:p2",
        )
    (paths.run_dir(rid) / worker_slots.SLOTS).unlink()
    with pytest.raises(ValueError, match="missing"):
        _ = worker_slots.transition(
            worker_slots.SlotRequest(repo, rid, "e", str(repo / "e"), 1800), "launch"
        )


def test_slot_tests_pass_after_their_launcher_exits(tmp_path: Path) -> None:
    """The process group leader is gone, as when a script backgrounds the suite."""
    nodes = (
        "test_pending_slots_direct_claim_drain_and_generation_fence",
        "test_tick_dry_run_lock_skip_consult_gate_and_auto_refill",
    )
    pytest_run = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    # Its own temp root: a nested run would otherwise clean up this run's folders.
    pytest_run += [f"--basetemp={tmp_path / 'nested'}"]
    pytest_run += [f"{__file__}::{node}" for node in nodes]
    with subprocess.Popen(
        ["sh", "-c", '"$@" 2>&1 & exit 0', "sh", *pytest_run],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as launcher:
        # Reap the leader first: a zombie still has the /proc entry admission reads.
        assert launcher.wait(timeout=30) == 0
        output, _ = launcher.communicate(timeout=60)
    assert "2 passed" in output, output


def test_claim_is_refused_when_the_worker_process_cannot_be_identified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, rid = init_repo(tmp_path), "r-unidentified"
    _ = _make_run(repo, rid)
    with runs.locked_run(rid) as run:
        assert run
        run.sessions.append("worker")
    row = ("a | Build | unassigned | - | yes | `true`",)
    _ = init_plan(repo, row, run_id=rid, policy="- max_workers: 1")
    with subprocess.Popen(["true"]) as gone:
        _ = gone.wait(timeout=30)
    monkeypatch.setattr(os, "getpgid", lambda _pid: gone.pid)
    env = {"HERDR_PANE_ID": "w1:p1"}
    refused = claims.claim(
        repo, rid, "a", "worker", str(repo / "a"), "a", 200, base="main", environ=env
    )
    assert refused == "workers"
    assert claims.live_claims(repo, rid, 200) == []
