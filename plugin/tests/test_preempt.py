"""Tests for priority preemption: pause --below, safe checkpoints, auto-preempt, and resume."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    cli_parallel,
    dispatch_gate,
    dispatch_gate_checks,
    dispatch_launch,
    dispatch_queue,
    dispatch_worker,
    dispatch_worktree,
    dispatch_worktree_store,
    division_pause,
    divisions,
    herdr_launch,
    hook,
    offload,
    preempt,
    preempt_format,
    preempt_hook,
    preempt_store,
    priority,
    runs,
)
from agent_ops import dispatch_queue_store as queue_store
from agent_ops.commands import CommandResult
from agent_ops.declare import Run
from agent_ops.preempt_store import PreemptedDispatch, PreemptedRun, PreemptionRecord

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult


@pytest.fixture
def env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Configure divisions with high, normal, and low priorities under ``tmp_path``."""
    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    repos = tmp_path / "repos"
    for name in (
        "agent-practice-ops",
        "sys-host",
        "media-app",
        "books-app",
        "home-app",
    ):
        (repos / name).mkdir(parents=True)
    body = (
        f'[divisions.agent-practice]\nrepos = ["{repos / "agent-practice-ops"}"]\n'
        f'[divisions.sys]\nrepos = ["{repos / "sys-host"}"]\n'
        f'[divisions.media]\nrepos = ["{repos / "media-app"}"]\n'
        f'[divisions.books]\npriority = "low"\nrepos = ["{repos / "books-app"}"]\n'
        f'[divisions.homelab]\nrepos = ["{repos / "home-app"}"]\n'
    )
    _ = (cfg_dir / "config.toml").write_text(body, encoding="utf-8")
    host = tmp_path / "host.toml"
    _ = host.write_text(
        "[worker_admission]\nworker_ram_gib = 1.0\nfloor_gib = 2.0\npending_window_s = 180\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(offload, "host_file", lambda: host)
    return repos


def _set_mem_gib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gib: float) -> None:
    mem = tmp_path / "meminfo"
    _ = mem.write_text(f"MemAvailable: {int(gib * 1024 * 1024)} kB\n", encoding="utf-8")
    monkeypatch.setattr(dispatch_gate_checks, "MEMINFO", mem)


def _write_dispatch_record(
    dispatch_id: str,
    division: str,
    repo: Path,
    *,
    agent: str = "",
    pane: str = "w1:p2",
    machine: str = "local",
    mode: str = "build",
    agent_kind: str = "claude",
) -> None:
    path = divisions.state_path() / "dispatches" / f"{dispatch_id}.json"
    divisions.atomic_write(
        path,
        json.dumps(
            {
                "dispatch_id": dispatch_id,
                "division": division,
                "repo": str(repo),
                "mode": mode,
                "task": "Work",
                "agent": agent or f"ao-{dispatch_id}",
                "agent_kind": agent_kind,
                "pane": pane,
                "machine": machine,
            }
        )
        + "\n",
    )


def _perm(role: str, _rev: int, override: str | None) -> herdr_launch.PermSpec:
    return herdr_launch.PermSpec(override or "default", role)


def _make_result(
    opts: DispatchOptions,
    *,
    dispatch_id: str = "",
    error: str = "",
    machine: str = "local",
) -> DispatchResult:
    return dispatch_worker.DispatchResult(
        "ao-worker",
        dispatch_worker.resolve_repo(opts.repo),
        opts.division or "agent-practice",
        "ws1",
        "p1",
        opts.mode,
        opts.kind or "claude",
        error=error,
        dispatch_id=dispatch_id,
        machine=machine,
    )


def test_hook_enforces_safe_checkpoint_for_preempted_dispatch_and_lifts_on_resume(
    env_setup: Path,
) -> None:
    repo = env_setup / "books-app"
    _write_dispatch_record("d-books-2", "books", repo)
    _ = preempt.preempt_below(
        preempt.PreemptOptions(below="high", reason="sys hotfix", now=100.0)
    )

    worker_env = {
        "AGENT_OPS_DISPATCH_ID": "d-books-2",
        "AGENT_OPS_DIVISION": "books",
        "AGENT_OPS_REPO": "books-app",
        "AGENT_OPS_MODE": "build",
        "AGENT_OPS_PREBRIEF_AUDIT": "1",
    }
    # Editing a file is denied with a safe WIP checkpoint instruction.
    edit_reply = hook.handle(
        "claude",
        "PreToolUse",
        {
            "session_id": "s-worker",
            "cwd": str(repo),
            "tool_name": "Edit",
            "tool_input": {"file_path": str(repo / "app.py")},
        },
        environ=worker_env,
        now=101.0,
    )
    assert edit_reply
    assert "Commit your WIP" in edit_reply

    # Reads, git commit/add (save commands), and read-only/release agent-ops commands are allowed.
    for tool_name, tool_input in (
        ("Read", {"file_path": str(repo / "app.py")}),
        ("Bash", {"command": "git add -A && git commit -m 'wip'"}),
        ("Bash", {"command": "agent-ops status"}),
        ("Bash", {"command": "agent-ops pause --status"}),
        ("Bash", {"command": "agent-ops release"}),
    ):
        reply = hook.handle(
            "claude",
            "PreToolUse",
            {
                "session_id": "s-worker",
                "cwd": str(repo),
                "tool_name": tool_name,
                "tool_input": tool_input,
            },
            environ=worker_env,
            now=102.0,
        )
        assert reply == ""

    # Mutating agent-ops commands (brief add, resume --preempted, dispatch) are denied.
    for blocked_cmd in (
        "agent-ops brief add --division books --title 'gate: pass' --summary ok",
        "agent-ops resume --preempted",
        "agent-ops dispatch books-app 'more work'",
    ):
        blocked_reply = hook.handle(
            "claude",
            "PreToolUse",
            {
                "session_id": "s-worker",
                "cwd": str(repo),
                "tool_name": "Bash",
                "tool_input": {"command": blocked_cmd},
            },
            environ=worker_env,
            now=102.5,
        )
        assert blocked_reply
        assert "Commit your WIP" in blocked_reply

    # Stop succeeds cleanly without prebrief audit blocking or auto-briefing.
    stop_reply = hook.handle(
        "claude",
        "Stop",
        {"session_id": "s-worker", "cwd": str(repo)},
        environ=worker_env,
        now=103.0,
    )
    assert stop_reply == ""
    assert briefs.list_briefs("books") == []

    # Non-preempted worker is completely unaffected.
    other_reply = hook.handle(
        "claude",
        "PreToolUse",
        {
            "session_id": "s-other",
            "cwd": str(env_setup / "sys-host"),
            "tool_name": "Edit",
            "tool_input": {"file_path": str(env_setup / "sys-host" / "fix.py")},
        },
        environ={"AGENT_OPS_DISPATCH_ID": "d-sys-99", "AGENT_OPS_DIVISION": "sys"},
        now=103.0,
    )
    assert other_reply == ""

    # After resume, edits are allowed again.
    _ = preempt.resume_preempted(now=110.0)
    resumed_edit = hook.handle(
        "claude",
        "PreToolUse",
        {
            "session_id": "s-worker",
            "cwd": str(repo),
            "tool_name": "Edit",
            "tool_input": {"file_path": str(repo / "app.py")},
        },
        environ=worker_env,
        now=111.0,
    )
    assert resumed_edit == ""


def test_dispatch_auto_preempts_when_ram_short_and_auto_resumes_after_completion(
    env_setup: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mem_gib(tmp_path, monkeypatch, 1.0)
    lower_run = Run(
        "r-media-auto",
        "Media work",
        2.0,
        9e9,
        10.0,
        2,
        units_repo=str(env_setup / "media-app"),
    )
    runs.create_run(lower_run)

    # Normal-priority dispatch short of RAM queues without preempting.
    normal_opts = dispatch_worker.DispatchOptions(
        str(env_setup / "media-app"),
        "Media task",
        "build",
        "claude",
        scope="existing-module-fix",
        machine="local",
        division="media",
    )
    normal_res = dispatch_gate.dispatch(normal_opts)
    assert normal_res.queued
    assert preempt_store.load_records() == []
    assert division_pause.paused() == frozenset()

    # High-priority dispatch short of RAM queues AND automatically preempts lower priority.
    high_opts = dispatch_worker.DispatchOptions(
        str(env_setup / "agent-practice-ops"),
        "Hotfix",
        "build",
        "claude",
        scope="existing-module-fix",
        machine="local",
        division="agent-practice",
    )
    high_res = dispatch_gate.dispatch(high_opts)
    assert high_res.queued
    assert "preempted below high" in high_res.policy_note
    assert division_pause.paused() == frozenset({"books", "media", "homelab"})
    reloaded = runs.load_run("r-media-auto")
    assert reloaded is not None
    assert reloaded.status == "draining"

    # RAM frees up; drain launches the high-priority dispatch and skips paused media.
    _set_mem_gib(tmp_path, monkeypatch, 16.0)
    launched: list[str] = []

    def fake_launch(
        opts: DispatchOptions, entry: queue_store.QueuedDispatch
    ) -> DispatchResult:
        launched.append(entry.id)
        did = f"d-launched-{entry.id}"
        _write_dispatch_record(
            did, entry.division, dispatch_worker.resolve_repo(opts.repo)
        )
        return _make_result(opts, dispatch_id=did)

    drain_first = dispatch_queue.drain(_perm, now=200.0, launch=fake_launch)
    assert drain_first.started == (high_res.queued,)
    assert launched == [high_res.queued]

    # While the launched high-priority dispatch is running, lower-priority stays paused.
    (active_rec,) = preempt_store.load_records()
    assert active_rec.dispatch_id == f"d-launched-{high_res.queued}"
    assert division_pause.paused() == frozenset({"books", "media", "homelab"})

    # High-priority worker files its completion brief -> next drain auto-resumes and launches media!
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "gate: pass hotfix",
            "Fixed and tested",
            run_id=active_rec.dispatch_id,
        )
    )
    drain_second = dispatch_queue.drain(_perm, now=260.0, launch=fake_launch)
    assert drain_second.started == (normal_res.queued,)
    assert preempt_store.load_records() == []
    assert division_pause.paused() == frozenset()
    resumed_run = runs.load_run("r-media-auto")
    assert resumed_run is not None
    assert resumed_run.status == "running"


def test_auto_preempt_skips_when_offload_succeeds_and_resumes_on_cancel_or_failure(
    env_setup: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mem_gib(tmp_path, monkeypatch, 1.0)
    # 1. If auto dispatch offloads to a remote host, no preemption occurs.
    monkeypatch.setattr(
        dispatch_worker,
        "dispatch_worker",
        lambda opts, **_kw: _make_result(
            opts, dispatch_id="d-remote", machine="laptop"
        ),
    )
    auto_opts = dispatch_worker.DispatchOptions(
        str(env_setup / "sys-host"),
        "Sys offload",
        "build",
        "claude",
        scope="existing-module-fix",
        machine="auto",
        division="sys",
    )
    offloaded = dispatch_gate.dispatch(auto_opts)
    assert not offloaded.queued
    assert preempt_store.load_records() == []
    assert division_pause.paused() == frozenset()

    # 2. If auto dispatch has NO offload host AND short local RAM, it preempts; cancelling resumes.
    monkeypatch.setattr(
        dispatch_worker,
        "dispatch_worker",
        lambda opts, **_kw: _make_result(
            opts, error="no eligible offload host for build"
        ),
    )
    held = dispatch_gate.dispatch(auto_opts)
    assert held.queued
    assert division_pause.paused() == frozenset({"books", "media", "homelab"})
    assert cli.main(["dispatch-queue", "cancel", held.queued]) == 0
    assert preempt_store.load_records() == []
    assert division_pause.paused() == frozenset()

    # 3. Failed launch during drain also auto-resumes preemption.
    held_again = dispatch_gate.dispatch(auto_opts)
    assert held_again.queued
    assert division_pause.paused() == frozenset({"books", "media", "homelab"})
    res = dispatch_queue.drain(
        _perm,
        now=time.time(),
        launch=lambda opts, _e: _make_result(opts, error="herdr unavailable"),
    )
    assert res.failed == (held_again.queued,)
    assert preempt_store.load_records() == []
    assert division_pause.paused() == frozenset()


def test_overlapping_preemptions_priority_downgrade_and_tick_dispatches_reconcile(
    env_setup: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Two real overlapping preempt_below calls hold the same targets; lifting one keeps them paused.
    runs.create_run(
        Run(
            "r-media-ov",
            "Overlap media",
            2.0,
            9e9,
            10.0,
            2,
            units_repo=str(env_setup / "media-app"),
        )
    )
    runs.create_run(
        Run(
            "r-trigger-1",
            "High run",
            1.0,
            9e9,
            100.0,
            2,
            repos=[str(env_setup / "sys-host")],
        )
    )
    first = preempt.preempt_below(
        preempt.PreemptOptions(below="high", trigger_id="q-first", now=100.0)
    )
    second = preempt.preempt_below(
        preempt.PreemptOptions(below="high", trigger_id="r-trigger-1", now=101.0)
    )
    assert first.record is not None
    assert second.record is not None
    assert set(second.record.divisions) == {"books", "media", "homelab"}
    assert [r.run_id for r in second.record.runs] == ["r-media-ov"]

    # Duplicate trigger_id append is deduplicated under store lock.
    deduped, created = preempt_store.append_record(replace(first.record, id="p-dup-id"))
    assert not created
    assert deduped.id == first.record.id

    # Lifting q-first alone keeps divisions and r-media-ov paused because r-trigger-1 still holds them.
    lifted_one = preempt.resume_preempted(trigger_id="q-first", now=110.0)
    assert lifted_one.resumed_ids == (first.record.id,)
    assert lifted_one.divisions == ()
    assert lifted_one.runs == ()
    assert division_pause.paused() == frozenset({"books", "media", "homelab"})
    held_run = runs.load_run("r-media-ov")
    assert held_run is not None
    assert held_run.status == "draining"

    _ = division_pause.change(["books"], pause=True, now=115.0)
    assert cli.main(["divisions", "paused", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "paused": ["books", "homelab", "media"]
    }
    # Ending r-trigger-1 lets tick-dispatches auto-resume the remaining preemption.
    assert cli.main(["end", "r-trigger-1"], now=120.0) == 0
    monkeypatch.setattr(cli_parallel, "integrate_completed", list)
    monkeypatch.setattr(cli_parallel.offload_return_collect, "collect", list)
    monkeypatch.setattr(cli_parallel.desk_cli, "notify_outcomes", lambda _n: None)
    assert cli.main(["tick-dispatches"], now=125.0) == 0
    assert preempt_store.load_records() == []
    assert division_pause.paused() == frozenset({"books"})
    _ = division_pause.change(["books"], pause=False, now=126.0)
    resumed_ov = runs.load_run("r-media-ov")
    assert resumed_ov is not None
    assert resumed_ov.status == "running"

    # Downgrading a queued high-priority entry releases its preemption immediately.
    _set_mem_gib(tmp_path, monkeypatch, 1.0)
    opts = dispatch_worker.DispatchOptions(
        str(env_setup / "sys-host"),
        "Urgent",
        "build",
        "claude",
        scope="existing-module-fix",
        machine="local",
        priority="high",
    )
    queued = dispatch_gate.dispatch(opts)
    assert queued.queued
    assert division_pause.paused() == frozenset({"books", "media", "homelab"})
    assert cli.main(["dispatch-queue", "priority", queued.queued, "low"]) == 0
    assert preempt_store.load_records() == []
    assert division_pause.paused() == frozenset()


def test_high_priority_dispatch_in_low_division_does_not_pause_own_division(
    env_setup: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mem_gib(tmp_path, monkeypatch, 1.0)
    normal = dispatch_worker.DispatchOptions(
        str(env_setup / "books-app"),
        "Book task",
        "build",
        "claude",
        scope="existing-module-fix",
        machine="local",
        division="books",
    )
    waiting = dispatch_gate.dispatch(normal)
    assert waiting.queued
    urgent = dispatch_worker.DispatchOptions(
        str(env_setup / "books-app"),
        "Urgent book fix",
        "build",
        "claude",
        scope="existing-module-fix",
        machine="local",
        division="books",
        priority="high",
    )
    held = dispatch_gate.dispatch(urgent)
    assert held.queued
    # books is the triggering division so it stays unpaused; media and homelab pause.
    assert division_pause.paused() == frozenset({"media", "homelab"})

    # Drain launches the urgent books dispatch without deadlocking on division pause.
    _set_mem_gib(tmp_path, monkeypatch, 16.0)
    drained = dispatch_queue.drain(
        _perm,
        now=time.time() + 2 * priority.AGING_S,
        launch=lambda opts, _e: _make_result(opts, dispatch_id="d-urgent-book"),
    )
    assert drained.started == (held.queued,)
    assert drained.waiting == 1


def test_offloaded_trigger_uses_remote_agent_status(
    env_setup: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_dispatch_record(
        "d-hotfix-remote", "sys", env_setup / "sys-host", machine="laptop"
    )
    checked: list[str] = []

    def live_agents(
        machine: str, _runner: object, _cache: object, *, ignore_done: bool = False
    ) -> set[str]:
        assert ignore_done is True
        checked.append(machine)
        return {"ao-d-hotfix-remote"} if machine == "laptop" else set()

    monkeypatch.setattr(dispatch_launch, "live_agents", live_agents)
    _ = preempt_store.append_record(_sample_record(trigger_id="q-remote"))
    assert preempt_store.bind_dispatch_id("q-remote", "d-hotfix-remote")
    assert preempt.reconcile_completed(now=110.0, queued_ids=()).resumed_ids == ()
    assert checked == ["laptop"]

    _ = briefs.add_brief(
        briefs.BriefInput("sys", "gate: pass", "Done", run_id="d-hotfix-remote")
    )
    assert preempt.reconcile_completed(now=120.0).resumed_ids


def test_dispatch_trigger_and_herdr_disappearance_auto_resume(
    env_setup: Path,
) -> None:
    _write_dispatch_record(
        "d-hotfix-1", "sys", env_setup / "sys-host", agent="ao-hotfix"
    )

    def herdr_alive(_argv: Sequence[str]) -> CommandResult:
        payload = {
            "result": {"agents": [{"name": "ao-hotfix", "agent_status": "working"}]}
        }
        return CommandResult(0, json.dumps(payload), "")

    def herdr_empty(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(0, json.dumps({"result": {"agents": []}}), "")

    res = preempt.preempt_below(
        preempt.PreemptOptions(
            below="high", trigger_id="d-hotfix-1", now=100.0, herdr=herdr_alive
        )
    )
    assert res.record is not None
    # While ao-hotfix is alive in Herdr, preemption stays active.
    assert preempt.reconcile_completed(now=110.0, herdr=herdr_alive).resumed_ids == ()
    assert division_pause.paused() == frozenset({"books", "media", "homelab"})
    # Once ao-hotfix exits Herdr (even without a brief), reconcile auto-resumes.
    lifted = preempt.reconcile_completed(now=120.0, herdr=herdr_empty)
    assert lifted.resumed_ids == (res.record.id,)
    assert division_pause.paused() == frozenset()


def test_live_herdr_filtering_and_worktree_completion(env_setup: Path) -> None:
    _write_dispatch_record(
        "d-alive", "books", env_setup / "books-app", agent="ao-alive"
    )
    _write_dispatch_record("d-dead", "books", env_setup / "books-app", agent="ao-dead")

    def fake_herdr(argv: Sequence[str]) -> CommandResult:
        assert argv == ["agent", "list"]
        payload = {
            "result": {"agents": [{"name": "ao-alive", "agent_status": "working"}]}
        }
        return CommandResult(0, json.dumps(payload), "")

    res = preempt.preempt_below(
        preempt.PreemptOptions(
            below="high", trigger_id="q-live", now=100.0, herdr=fake_herdr
        )
    )
    assert res.record is not None
    assert [d.dispatch_id for d in res.record.dispatches] == ["d-alive"]

    # Bind a dispatch whose worktree transitions to merged -> reconcile auto-resumes.
    _write_dispatch_record("d-high-wt", "sys", env_setup / "sys-host", agent="ao-high")
    dispatch_worktree_store.upsert_record(
        dispatch_worktree.DispatchWorktree(
            "d-high-wt",
            "sys",
            str(env_setup / "sys-host"),
            str(env_setup / "sys-host"),
            "dispatch/d-high-wt",
            "abc123",
            "ao-high",
            100.0,
            status="merged",
        )
    )
    assert preempt_store.bind_dispatch_id("q-live", "d-high-wt")
    reconciled = preempt.reconcile_completed(now=150.0, queued_ids=())
    assert reconciled.resumed_ids == (res.record.id,)
    assert preempt_store.load_records() == []
    assert priority.LEVELS["high"] == 0


def _sample_record(
    pid: str = "p-20261215-1500-a1b2", *, trigger_id: str = "q-1"
) -> PreemptionRecord:
    return PreemptionRecord(
        id=pid,
        below="high",
        cutoff_rank=0,
        reason="high-priority fix",
        created_at=100.0,
        trigger_id=trigger_id,
        divisions=("books", "media"),
        runs=(PreemptedRun("r-media-1", "draining"),),
        dispatches=(
            PreemptedDispatch(
                "d-books-1", "books", "/srv/books", "ao-books-1", "w1:p2"
            ),
        ),
    )


def test_store_round_trip_dedup_bind_and_atomic_pop() -> None:
    assert preempt_store.load_records() == []
    rec = _sample_record()
    saved, created = preempt_store.append_record(rec)
    assert created
    assert saved == rec
    assert preempt_store.load_records() == [rec]

    # Duplicate trigger_id is deduplicated under the store lock.
    dup, created_dup = preempt_store.append_record(replace(rec, id="p-duplicate"))
    assert not created_dup
    assert dup.id == rec.id

    # Manual preemptions with empty trigger_id are allowed alongside triggered ones.
    manual = _sample_record("p-manual-1", trigger_id="")
    _, created_manual = preempt_store.append_record(manual)
    assert created_manual
    assert len(preempt_store.load_records()) == 2

    # Binding a launched dispatch_id updates the matching trigger record.
    assert preempt_store.bind_dispatch_id("q-1", "d-hotfix-1")
    assert not preempt_store.bind_dispatch_id("q-1", "d-hotfix-1")
    loaded = {r.id: r for r in preempt_store.load_records()}
    assert loaded[rec.id].dispatch_id == "d-hotfix-1"

    # Atomic pop_matching removes only selected IDs.
    removed, remaining = preempt_store.pop_matching(
        lambda rows: [r.id for r in rows if r.trigger_id == "q-1"]
    )
    assert [r.id for r in removed] == [rec.id]
    assert [r.id for r in remaining] == [manual.id]
    assert [r.id for r in preempt_store.load_records()] == [manual.id]


def test_store_handles_corrupt_or_missing_files_gracefully(tmp_path: Path) -> None:
    del tmp_path
    path = preempt_store.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("{not valid json", encoding="utf-8")
    assert preempt_store.load_records() == []
    _ = path.write_text('[{"id": "", "below": "high"}, "bad"]', encoding="utf-8")
    assert preempt_store.load_records() == []


def test_checkpoint_hook_allows_safe_subcommands_and_denies_mutating_ones() -> None:
    rec = _sample_record()
    _, _ = preempt_store.append_record(rec)

    env = {"AGENT_OPS_DISPATCH_ID": "d-books-1"}
    assert preempt_hook.is_dispatch_preempted(env)
    assert not preempt_hook.is_dispatch_preempted({"AGENT_OPS_DISPATCH_ID": "d-other"})
    assert not preempt_hook.is_dispatch_preempted({})

    assert preempt_hook.dispatch_checkpoint_reason(env, may_checkpoint=True) == ""
    reason = preempt_hook.dispatch_checkpoint_reason(env, may_checkpoint=False)
    assert "d-books-1" in reason
    assert "Commit your WIP" in reason

    for allowed in (
        "agent-ops status",
        "agent-ops list",
        "agent-ops events",
        "agent-ops release",
        "agent-ops pause --status",
        "/usr/local/bin/agent-ops pause --status --json",
    ):
        assert preempt_hook.checkpoint_agent_ops(allowed)

    for denied in (
        "",
        "agent-ops brief add --division books --title 'gate: pass' --summary ok",
        "agent-ops resume --preempted",
        "agent-ops dispatch books 'more work'",
        "agent-ops pause --below high --status",
        "agent-ops status && rm -rf /",
        "pytest",
    ):
        assert not preempt_hook.checkpoint_agent_ops(denied)


def test_format_summary_and_status() -> None:
    assert preempt_format.format_status([]) == ["No active preemptions."]
    rec = replace(_sample_record(), dispatch_id="d-hotfix-1")
    line = preempt_format.summary_line(rec, prefix="Preempted")
    assert "Preempted below high (p-20261215-1500-a1b2):" in line
    assert "divisions=books,media" in line
    assert "runs=r-media-1(draining)" in line
    assert "dispatches=d-books-1" in line
    status = preempt_format.format_status([rec])
    assert status == [
        "Active below high (p-20261215-1500-a1b2): divisions=books,media runs=r-media-1(draining) dispatches=d-books-1 trigger=q-1 dispatch=d-hotfix-1"
    ]


def test_reconcile_ignores_done_status_pane_agents(env_setup: Path) -> None:
    _write_dispatch_record(
        "d-high-done", "sys", env_setup / "sys-host", agent="ao-high-done"
    )
    res = preempt.preempt_below(
        preempt.PreemptOptions(below="high", trigger_id="d-high-done", now=100.0)
    )
    assert res.record is not None

    def done_herdr(_argv: Sequence[str]) -> CommandResult:
        payload = {
            "result": {
                "agents": [
                    {"name": "ao-high-done", "agent_status": "done"},
                    {"name": "ao-other", "agent_status": "running"},
                ]
            }
        }
        return CommandResult(0, json.dumps(payload), "")

    reconciled = preempt.reconcile_completed(now=150.0, queued_ids=(), herdr=done_herdr)
    assert reconciled.resumed_ids == (res.record.id,)
    assert preempt_store.load_records() == []
