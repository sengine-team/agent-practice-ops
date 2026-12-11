"""Tests for T0 dispatcher (tick), [tiers] config, consult gate, and wakes."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    claims,
    cli,
    cli_parallel,
    codex_fallback,
    config,
    dispatch,
    dispatch_batch,
    dispatch_cli,
    dispatch_wake,
    dispatch_worker,
    handoffs,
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
)
from agent_ops.codex_hook_gate import HookCheck
from agent_ops.commands import CommandResult
from agent_ops.declare import Run
from agent_ops.tiers import TierTarget

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


def _git_runner(argv: Sequence[str]) -> CommandResult:
    done = subprocess.run(["git", *argv], check=False, capture_output=True, text=True)
    return CommandResult(done.returncode, done.stdout, done.stderr)


def _fake_herdr(calls: list[list[str]], *, holder_status: str = ""):
    holder = {"agent_session": {"value": "worker"}, "agent_status": holder_status}
    responses: dict[str, dict[str, object]] = {
        "agent list": {
            "type": "agent_list",
            "agents": [holder] if holder_status else [],
        },
        "pane list": {"type": "pane_list", "panes": []},
        "workspace list": {"type": "workspace_list", "workspaces": []},
        "workspace create": {
            "type": "workspace_created",
            "workspace": {"workspace_id": "w1", "label": "x"},
            "tab": {"tab_id": "w1:t1", "workspace_id": "w1"},
            "root_pane": {
                "pane_id": "w1:p1",
                "workspace_id": "w1",
                "focused": False,
            },
        },
        "tab create": {
            "type": "tab_created",
            "tab": {"tab_id": "w1:t2", "workspace_id": "w1"},
            "root_pane": {
                "pane_id": "w1:p2",
                "workspace_id": "w1",
                "focused": False,
            },
        },
        "agent start": {"type": "agent_started"},
        "agent prompt": {"type": "agent_prompted"},
    }

    def run(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        calls.append(args)
        if args == ["agent", "list"] and holder_status == "unavailable":
            return CommandResult(1, "", "Herdr unavailable")
        if args[:2] == ["agent", "read"]:
            history = next(
                (c[3] for c in reversed(calls) if c[:2] == ["agent", "prompt"]), ""
            )
            return CommandResult(0, f"{history}\n╭───╮\n│ \u276f │\n╰───╯", "")
        payload = responses.get(" ".join(args[:2]), {})
        return CommandResult(0, json.dumps({"id": "cli:x", "result": payload}), "")

    return run


@pytest.mark.parametrize(
    ("caller", "mode", "existing", "expected"),
    [
        ("oversee", "investigate", True, "oversee:ao"),
        ("oversee", "review", False, "oversee:ao"),
        ("oversee", "build", True, ""),
        ("ap:ovr", "investigate", True, "ap:ao"),
    ],
)
def test_dispatch_routes_general_staff_workers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caller: str,
    mode: str,
    existing: bool,
    expected: str,
) -> None:
    from agent_ops import divisions

    monkeypatch.setattr(
        divisions,
        "load_divisions",
        lambda: {
            "agent-practice": divisions.Division(
                "agent-practice",
                short="ap",
                repos=(tmp_path,),
            )
        },
    )
    calls: list[list[str]] = []
    launch = _fake_herdr(calls)
    labels = ["oversee", "ap:ovr", "ap:ao", "unrelated"]
    if existing:
        labels.append("oversee:ao")

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["workspace", "list"]:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "workspaces": [
                                {"workspace_id": label, "label": label}
                                for label in labels
                            ]
                        }
                    }
                ),
            )
        return launch(args)

    opts = dispatch_worker.DispatchOptions(
        str(tmp_path),
        "Review the decision queue",
        dispatch_worker.parse_mode(mode),
        "claude",
    )
    env = {"AGENT_RUNS_MODE": "route", "HERDR_WORKSPACE_ID": caller}
    if caller != "oversee":
        env["AGENT_RUNS_DIVISION"] = "agent-practice"
    if not expected:
        with pytest.raises(ValueError, match="ap:ovr"):
            _ = dispatch_worker.dispatch_worker(opts, runner=herdr, environ=env)
        assert calls == []
        return
    result = dispatch_worker.dispatch_worker(opts, runner=herdr, environ=env)
    assert not result.error
    assert result.division == ("oversee" if caller == "oversee" else "agent-practice")
    opened = [
        call
        for call in calls
        if call[:2] in (["workspace", "create"], ["tab", "create"])
    ]
    assert len(opened) == 1
    action = "tab" if expected in labels else "workspace"
    assert opened[0][:2] == [action, "create"]
    assert expected in opened[0]
    assert "--no-focus" in opened[0]
    assert not any(
        call[:2] in (["pane", "close"], ["workspace", "rename"]) for call in calls
    )


@pytest.mark.parametrize(
    ("code", "ready_at"),
    [
        ("agent_pane_busy", 6.0),
        ("agent_pane_busy", None),
        ("agent_start_input_failed", None),
    ],
)
def test_dispatch_retries_only_busy_shells_within_startup_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, ready_at: float | None
) -> None:
    elapsed = 0.0

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(
        herdr_verify, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep)
    )
    calls: list[list[str]] = []
    run = _fake_herdr(calls)
    attempts: list[float] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        result = run(args)
        if list(args[:2]) == ["workspace", "list"]:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "workspaces": [{"workspace_id": "w1", "label": "repo:ao"}]
                        }
                    }
                ),
            )
        if list(args[:2]) != ["agent", "start"]:
            return result
        attempts.append(elapsed)
        if ready_at is not None and elapsed >= ready_at:
            return result
        busy = "agent target pane w1:p2 is not an available shell"
        if code == "agent_pane_busy":
            return CommandResult(
                1,
                json.dumps({"error": {"code": code, "message": busy}}),
                "Herdr diagnostic",
            )
        return CommandResult(
            1,
            "",
            json.dumps(
                {
                    "error": {
                        "code": code,
                        "message": "agent_pane_busy is mentioned here",
                    }
                }
            ),
        )

    opts = dispatch_worker.DispatchOptions(
        str(tmp_path / "repo"), "Check logs", "investigate", "claude"
    )
    (tmp_path / "repo").mkdir()
    result = dispatch_worker.dispatch_worker(opts, runner=herdr)
    starts = [cmd for cmd in calls if cmd[:2] == ["agent", "start"]]
    assert len({tuple(cmd) for cmd in starts}) == 1
    assert starts[0][6] == "w1:p2"
    assert sum(cmd[:2] == ["tab", "create"] for cmd in calls) == 1
    if ready_at is not None:
        assert result.error == ""
        assert elapsed == ready_at
        assert sum(cmd[:2] == ["agent", "prompt"] for cmd in calls) == 1
        assert ["pane", "close", "w1:p2"] not in calls
    else:
        assert result.error
        assert ["pane", "close", "w1:p2"] in calls
        assert not any(cmd[:2] == ["agent", "prompt"] for cmd in calls)
        if code == "agent_pane_busy":
            assert 6 < elapsed <= 15
            assert max(attempts) < 15
        else:
            assert attempts == [0.0]


def test_startup_dialog_leaves_dispatch_brief_in_workers_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = herdr_verify.VerifiedLaunch(
        ready=False, waiting_on_prompt=True, kind="claude"
    )
    monkeypatch.setattr(
        dispatch_worker, "start_agent_verified", lambda *_args, **_kwargs: waiting
    )
    calls: list[list[str]] = []
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Check logs", "investigate", "claude"
        ),
        runner=_fake_herdr(calls),
    )
    assert result.waiting_on_prompt
    assert not result.error
    (notice,) = handoffs.list_handoffs(inbox=True)
    assert notice.message == result.brief
    assert not any(call[:2] == ["agent", "prompt"] for call in calls)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "other")
    assert cli.main(["handoff", "ack", notice.id]) == 1
    monkeypatch.setenv(
        "AGENT_OPS_DISPATCH_ID", notice.division.removeprefix("dispatch:")
    )
    assert cli.main(["handoff", "ack", notice.id]) == 0


@pytest.mark.parametrize("kind", ["agy", "codex"])
def test_dispatch_prompt_waits_for_agy_background_checks(
    tmp_path: Path, kind: str
) -> None:
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(tmp_path), "Run checks", kind=kind),
        runner=_fake_herdr([]),
    )
    assert not result.error
    prompt = Path(
        result.brief.removeprefix("Read ").removesuffix(" and follow it.")
    ).read_text(encoding="utf-8")
    assert ("Run checks in the foreground" in prompt) == (kind == "agy")
    wait = "wait for it to finish and read its exit status before ending your turn"
    assert (wait in prompt) == (kind == "agy")


@pytest.mark.parametrize(
    ("configured", "models"),
    [
        (None, ("gpt-6.2-sol", "gpt-6.2-sol", "gpt-6.2-sol")),
        (" first,second ", ("first", "second", "first")),
        ("", (None, None, None)),
    ],
)
def test_dispatch_rotates_codex_models(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    configured: str | None,
    models: tuple[str | None, ...],
) -> None:
    if configured is not None:
        monkeypatch.setenv("AGENT_OPS_CODEX_MODELS", configured)
    calls: list[list[str]] = []
    herdr = _fake_herdr(calls)
    opts = dispatch_worker.DispatchOptions(
        str(tmp_path), "Read logs", "investigate", "codex"
    )
    for expected in models:
        result = dispatch_worker.dispatch_worker(opts, runner=herdr)
        assert not result.error
        assert result.model == expected
    starts = [args for args in calls if args[:2] == ["agent", "start"]]
    assert (
        tuple(args[args.index("-m") + 1] if "-m" in args else None for args in starts)
        == models
    )


def test_dispatch_warns_caller_about_investigate_file_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: _fake_herdr([]))
    task = "Write findings to /tmp/garden/lgs-audit-batch2.md and file an info brief."
    assert cli.main(["dispatch", str(tmp_path), task, "--mode", "investigate"]) == 0
    warning = capsys.readouterr().err
    assert "read-only" in warning
    assert "division brief" in warning
    assert "build mode" in warning


@pytest.mark.parametrize(
    ("task", "warn"),
    [
        ("Save the report as `audit.md`.", True),
        ("Save a Markdown report.", True),
        ("Create an output file for the results.", True),
        ("Read docs/audit.md and file a brief.", False),
        ("Write findings in the division brief.", False),
    ],
)
def test_dispatch_file_output_warning(task: str, warn: bool) -> None:
    assert bool(dispatch_worker.FILE_OUTPUT.search(task)) is warn


@pytest.mark.parametrize(
    ("kind", "flag"),
    [("codex", "-m"), ("claude", "--model"), ("grok", "--model"), ("agy", "--model")],
)
def test_dispatch_cli_sets_model_and_records_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    flag: str,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        dispatch_worker, "make_runner", lambda _name: _fake_herdr(calls)
    )
    assert (
        cli.main(
            [
                "dispatch",
                str(tmp_path),
                "Read logs",
                "--mode",
                "investigate",
                "--kind",
                kind,
                "--model",
                "chosen-model",
            ],
        )
        == 0
    )
    start = next(args for args in calls if args[:2] == ["agent", "start"])
    assert start[-2:] == [flag, "chosen-model"]
    assert start[3:5] == ["--kind", kind]
    assert "chosen-model" in capsys.readouterr().out
    (record,) = (paths.state_dir() / "dispatches").glob("*.json")
    event = json.loads(record.read_text())
    assert event["model"] == "chosen-model"
    assert event["agent_kind"] == kind


@pytest.mark.parametrize("override", [None, "gpt-6.2-sol"])
def test_start_route_uses_override_or_saved_codex_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: str | None
) -> None:
    from agent_ops import quota_select

    repo = _init_repo(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr(cli_parallel, "make_runner", lambda _name: _fake_herdr(calls))
    if override:
        monkeypatch.setattr(
            quota_select, "active_override", lambda _role: ("codex", ("-m", override))
        )

    assert (
        cli.main(
            [
                "start",
                "4h",
                "--spawn-route",
                "--kind",
                "codex",
                "--model",
                "gpt-6.1-sol",
            ],
            now=100.0,
            cwd=str(repo),
        )
        == 0
    )

    start = next(args for args in calls if args[:2] == ["agent", "start"])
    assert start[3:5] == ["--kind", "codex"]
    assert start[-2:] == ["-m", override or "gpt-6.1-sol"]


def test_start_route_override_cleans_up_a_blocked_pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import quota_select

    repo = _init_repo(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr(cli_parallel, "make_runner", lambda _name: _fake_herdr(calls))
    monkeypatch.setattr(
        quota_select, "active_override", lambda _role: ("codex", ("-m", "gpt-6.2-sol"))
    )
    monkeypatch.setattr(
        codex_fallback,
        "check_pane",
        lambda *_args: (HookCheck(untrusted=("project-hook",)), repo),
    )
    assert cli.main(["start", "4h", "--spawn-route"], now=100.0, cwd=str(repo)) == 1
    assert "Codex hooks need review: project-hook" in capsys.readouterr().err
    assert ["pane", "close", "w1:p1"] in calls
    assert not any(args[:2] == ["agent", "start"] for args in calls)


def _claude_composer_screen(prompt: str, *, pending: bool) -> str:
    border = "─" * 60
    wrapped = f"{prompt[:56]}\n  {prompt[56:]}"
    if pending:
        return f"{border}\n\u276f {wrapped}\n{border}"
    return f"\u276f {wrapped}\n{border}\n\u276f \n{border}"


@pytest.mark.parametrize("pending_reads", [0, 1, 2])
def test_claude_dispatch_checks_composer_after_folder_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pending_reads: int
) -> None:
    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _seconds: None)
    calls: list[list[str]] = []
    run = _fake_herdr(calls)
    prompt = ""
    reads = 0
    startup = iter(
        ("Quick safety check\n\u276f 1. Yes, I trust this folder", "\u276f ")
    )

    def herdr(args: Sequence[str]) -> CommandResult:
        nonlocal prompt, reads
        result = run(args)
        match tuple(args[:2]):
            case ("agent", "start"):
                return CommandResult(1, '{"error":{"code":"agent_not_ready"}}', "")
            case ("agent", "prompt"):
                prompt = args[3]
            case ("agent", "read"):
                if not prompt:
                    return CommandResult(0, next(startup), "")
                reads += 1
                text = _claude_composer_screen(prompt, pending=reads <= pending_reads)
                return CommandResult(0, text, "")
        return result

    opts = dispatch_worker.DispatchOptions(
        str(tmp_path), "Check logs", "investigate", "claude"
    )
    result = dispatch_worker.dispatch_worker(opts, runner=herdr)
    sent_at = next(i for i, args in enumerate(calls) if args[:2] == ["agent", "prompt"])
    retries = [
        args for args in calls[sent_at + 1 :] if args[:2] == ["agent", "send-keys"]
    ]
    assert result.trust_approved
    assert reads == 1
    assert retries == []
    assert ("still in" in result.error) == bool(pending_reads)


def _make_run(repo: Path, run_id: str) -> Run:
    run = Run(
        id=run_id,
        goal="backlog run",
        hours=4.0,
        deadline=5000.0,
        created=100.0,
        max_agents=50,
        report=str(repo / "report.md"),
        units_repo=str(repo),
        notify=["true"],
    )
    runs.create_run(run)
    return run


def test_config_parses_tiers_and_skips_invalid(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        "[tiers]\n"
        'T1 = ["claude:--model haiku", "agy:--model gemini-4-hydrogen-high"]\n'
        'T2-build = ["claude:--model opus", "grok"]\n'
        'T3 = ["codex:--model gpt-6.2-astra"]\n'
        'T9 = ["claude"]\n'
    )
    loaded = config.load_config(cfg_file)
    assert loaded.tiers["T1"] == (
        TierTarget("claude", ("--model", "haiku")),
        TierTarget("agy", ("--model", "gemini-4-hydrogen-high")),
    )
    assert loaded.tiers["T2-build"] == (
        TierTarget("claude", ("--model", "opus")),
        TierTarget("grok", ()),
    )
    assert loaded.tiers["T3"] == (TierTarget("codex", ("--model", "gpt-6.2-astra")),)


def test_spawn_enforces_consult_gate_and_forwards_extra_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0200-aaaa"
    _ = _make_run(repo, run_id)
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | tier | irreversibility |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| risky | Risky | unassigned | - | yes | `true` | T3 | 3 |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    calls: list[list[str]] = []
    with pytest.raises(spawn.SpawnError, match="consult approval"):
        _ = spawn.spawn(
            repo, run_id, "risky", "codex", _fake_herdr(calls), _git_runner, now=110.0
        )

    assert units.record_consult(
        repo, run_id, units.ConsultRuling("risky", "approve", "ce", 120.0)
    )
    _ = spawn.spawn(
        repo,
        run_id,
        "risky",
        "codex",
        _fake_herdr(calls),
        _git_runner,
        now=130.0,
        extra_args=("--model", "gpt-6.2-astra"),
    )
    start_cmd = next(c for c in calls if c[:2] == ["agent", "start"])
    assert start_cmd[-2:] == ["--model", "gpt-6.2-astra"]
    assert "--yolo" in start_cmd


def test_tick_dry_run_lock_skip_consult_gate_and_auto_refill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0201-bbbb"
    _ = _make_run(repo, run_id)
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Run policy\n\n- max_workers: 1\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | tier | irreversibility |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skel | unassigned | - | yes | `true` | T2-build | 1 |\n"
        "| hard | Hard | unassigned | - | yes | `true` | T3 | 3 |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)

    # Dry-run reports what would spawn without calling herdr.
    calls: list[list[str]] = []
    tiers = {"T2-build": (TierTarget("claude", ("--model", "opus")),)}
    dry = dispatch.tick(
        repo,
        run_id,
        110.0,
        dispatch.TickOptions(
            dry_run=True, tiers=tiers, herdr=_fake_herdr(calls), git=_git_runner
        ),
    )
    assert dry.spawned == ("skel",)
    assert dry.consult_needed == ("hard",)
    assert calls == []

    # Locked tick skips immediately without blocking.
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    fd = os.open(folder / dispatch.TICK_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        skipped = dispatch.tick(repo, run_id, 115.0)
        assert skipped.skipped_locked
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # Live tick spawns skel with tier model args and flags hard as consult_needed.
    live = dispatch.tick(
        repo,
        run_id,
        120.0,
        dispatch.TickOptions(tiers=tiers, herdr=_fake_herdr(calls), git=_git_runner),
    )
    assert live.spawned == ("skel",)
    assert live.consult_needed == ("hard",)
    start_cmd = next(c for c in calls if c[:2] == ["agent", "start"])
    assert start_cmd[8:10] == ["--dangerously-skip-permissions", "--disallowedTools"]
    assert start_cmd[-2:] == ["--model", "opus"]


@pytest.mark.parametrize(
    ("dry_run", "holder_status", "unblocked"),
    [
        (False, "done", False),
        (True, "done", True),
        (False, "working", False),
        (True, "unavailable", False),
    ],
)
def test_tick_refills_expired_claim_only_after_holder_finishes(
    tmp_path: Path, dry_run: bool, holder_status: str, unblocked: bool
) -> None:
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0201-bbbb"
    _ = _make_run(repo, run_id)
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skel | unassigned | - | yes | `true` |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    worktree = spawn.unit_worktree(repo, run_id, "skel")
    branch = spawn.unit_branch(run_id, "skel")
    _git(repo, "worktree", "add", "-b", branch, str(worktree))
    base = _git(repo, "rev-parse", "HEAD")
    first = claims.claim(
        repo, run_id, "skel", "worker", str(worktree), branch, 200.0, base=base
    )
    assert isinstance(first, claims.Claim)
    if unblocked:
        assert units.set_status(repo, run_id, "skel", "blocked")
        assert units.unblock(repo, run_id, "skel", "worker", 1300.0) == "blocked"
    renewed = claims.claim(
        repo, run_id, "skel", "worker", str(worktree), branch, 1301.0, base=base
    )
    assert isinstance(renewed, claims.Claim)
    assert renewed.renewed == 1301.0

    stored = units.load_units(repo, run_id)
    assert stored is not None
    assert stored.units[0].status == ("todo" if unblocked else "claimed")
    calls: list[list[str]] = []
    opts = dispatch.TickOptions(
        dry_run=dry_run,
        herdr=_fake_herdr(calls, holder_status=holder_status),
        git=_git_runner,
    )
    assert dispatch.tick(repo, run_id, 1301.0 + renewed.ttl_s, opts).spawned == ()
    assert calls == []
    expected = ("skel",) if holder_status == "done" else ()
    assert dispatch.tick(repo, run_id, 1302.0 + renewed.ttl_s, opts).spawned == expected
    started = any(args[:2] == ["agent", "start"] for args in calls)
    assert started == (bool(expected) and not dry_run)
    assert units.load_units(repo, run_id) == stored
    assert claims.held_by(repo, run_id, "worker") == renewed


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
        ("agy", True, True, None, "gpt-6.2-sol"),
        ("agy", True, True, None, "worker-cutoff"),
        ("claude", True, False, "haiku", "worker-cutoff"),
    ],
)
def test_tick_keeps_kind_from_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    configured_tier: bool,
    blocked: bool,
    model: str | None,
    override: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agent_ops import quota_select

    repo = _init_repo(tmp_path)
    if override == "worker-cutoff":
        state = paths.state_dir()
        state.mkdir(parents=True)
        (state / "worker-codex-until").write_text("2099-01-01T00:00:00+00:00")
        monkeypatch.setattr(worker_models, "_check_codex_worker_quota", lambda: None)
        override = "gpt-6.2-sol"
    elif override:
        monkeypatch.setattr(
            quota_select, "active_override", lambda _role: ("codex", ("-m", override))
        )
        monkeypatch.setenv("AGENT_OPS_CODEX_MODELS", "gpt-6.1-sol")
    if blocked:
        monkeypatch.setattr(
            codex_fallback,
            "check_pane",
            lambda *_args: (HookCheck(untrusted=("project-hook",)), repo),
        )
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | tier |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skel | unassigned | - | yes | `true` | T2-build |\n"
    )
    assert (
        cli.main(
            [
                "start",
                "4h",
                "--kind",
                kind,
                "--plan",
                str(plan),
                *(["--model", model] if model else []),
            ],
            now=100.0,
            cwd=str(repo),
        )
        == 0
    )
    (run,) = runs.all_runs()
    calls: list[list[str]] = []
    quota_calls: list[list[str]] = []

    def quota(args: Sequence[str]) -> CommandResult:
        quota_calls.append(list(args))
        return CommandResult(0, '{"kind":"codex"}', "")

    fallback_model = "sonnet" if configured_tier and kind == "claude" else None
    tier = (
        TierTarget("codex", ("--model=gpt-6.2-sol",)),
        TierTarget("claude", ("--model", "sonnet")),
    )
    opts = dispatch.TickOptions(
        tiers={"T2-build": tier} if configured_tier else None,
        herdr=_fake_herdr(calls),
        git=_git_runner,
        quota_runner=quota,
    )
    spawned = dispatch.tick(repo, run.id, 200.0, opts).spawned
    if blocked:
        assert not spawned
        assert not any(args[:2] == ["agent", "start"] for args in calls)
        assert ["pane", "close", "w1:p1"] in calls
        assert "Codex hooks need review" in paths.events_file().read_text()
        return
    assert spawned == ("skel",)
    start = next(args for args in calls if args[:2] == ["agent", "start"])
    effective_kind = "codex" if override else kind
    assert start[3:5] == ["--kind", effective_kind]
    assert quota_calls == []
    default_model = "gpt-6.2-sol" if kind == "codex" else fallback_model
    expected = override or model or default_model
    flag = "-m" if effective_kind == "codex" else "--model"
    if expected:
        assert start[-2:] == [flag, expected]
        assert not any(arg.startswith("--model=") for arg in start)
    folder = units.units_dir(repo, run.id)
    assert folder is not None
    (entry,) = [entry for entry in ledger.read(folder) if entry.kind == "spawn"]
    assert entry.fields["model"] == expected
    assert run.worker_model == model
    _ = capsys.readouterr()
    assert cli.main(["status", run.id, "--json"], now=200.0) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["worker_model"] == model
    assert status["worker_models"] == ({"skel": expected} if expected else {})
    assert cli.main(["status", run.id], now=200.0) == 0
    if expected:
        assert expected in capsys.readouterr().out


def test_tick_book_workbench_liveness_idle_queues_one_durable_wake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0202-cccc"
    _ = _make_run(repo, run_id)
    issues = repo / "docs" / "issues"
    issues.mkdir(parents=True)
    (issues / "01-proposed.md").write_text("Request state: Proposed\n")
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Run policy\n\n- backlog_paths: docs/issues\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skel | unassigned | - | yes | `true` |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    units.record_done(run_id, "skel", ["true"], 110.0)
    _ = units.set_status(repo, run_id, "skel", "done")
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    # Mark skel merged so 0 active workers, 0 ready units, open Proposed backlog remains.
    head = _git(repo, "rev-parse", "HEAD")
    _ = integration.ensure_integration(repo, run_id, _git_runner)
    ledger.append(folder, ledger.MERGED, 115.0, unit="skel", commit=head)

    def fail_runner(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "offline")

    ok_calls: list[list[str]] = []

    def ok_notify(argv: Sequence[str]) -> CommandResult:
        ok_calls.append(list(argv))
        return CommandResult(0, "ok", "")

    # The durable queue accepts the wake without invoking external transports.
    first = dispatch.tick(
        repo,
        run_id,
        120.0,
        dispatch.TickOptions(
            wake=True, git=_git_runner, collie=fail_runner, notify=fail_runner
        ),
    )
    assert first.liveness_idle
    assert first.wake_delivered
    assert (folder / dispatch.WAKE_FILE).is_file()

    # The receipt suppresses a repeat queue entry.
    second = dispatch.tick(
        repo,
        run_id,
        130.0,
        dispatch.TickOptions(
            wake=True, git=_git_runner, collie=fail_runner, notify=ok_notify
        ),
    )
    assert second.liveness_idle
    assert not second.wake_delivered
    assert not ok_calls
    assert (folder / dispatch.WAKE_FILE).is_file()

    # CLI dry-run tick exits 0 cleanly.
    assert cli.main(["tick", run_id, "--dry-run"], now=150.0) == 0


def test_backlog_fingerprint_paths_and_cmd(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    assert dispatch.backlog_fingerprint(repo, None) == ""
    empty_pol = run_policy.RunPolicy(backlog_paths=("missing",))
    assert dispatch.backlog_fingerprint(repo, empty_pol) == ""

    note = repo / "backlog.md"
    note.write_text("item 1\n")
    fp_file = dispatch.backlog_fingerprint(
        repo, run_policy.RunPolicy(backlog_paths=("backlog.md",))
    )
    assert len(fp_file) == 16

    cmd_ok = run_policy.RunPolicy(backlog_cmd=("echo", "open-1"))
    fp_cmd = dispatch.backlog_fingerprint(repo, cmd_ok)
    assert len(fp_cmd) == 16
    assert fp_cmd != fp_file

    cmd_blank = run_policy.RunPolicy(backlog_cmd=("echo", "   "))
    assert dispatch.backlog_fingerprint(repo, cmd_blank) == ""

    cmd_fail = run_policy.RunPolicy(backlog_cmd=("false",))
    assert dispatch.backlog_fingerprint(repo, cmd_fail) == ""


@pytest.mark.parametrize(
    ("mode", "expected_delivery"), [("hold", False), ("inbox", True)]
)
def test_tick_consult_respects_cutover_queue_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, expected_delivery: bool
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cfg = paths.config_file()
    cfg.parent.mkdir(parents=True)
    cfg.write_text(f'[inbox_cutover]\ndivision = "oversee"\nmode = "{mode}"\n')
    repo = _init_repo(tmp_path)
    run = _make_run(repo, "r-20261206-0303-dddd")
    folder = tmp_path / "folder"
    folder.mkdir()
    receipt = folder / dispatch.WAKE_FILE
    receipt.write_text(json.dumps({"fingerprint": "previous", "time": 150.0}))
    before = receipt.read_bytes()
    herdr_calls: list[list[str]] = []
    notify_calls: list[list[str]] = []
    agents = [
        {"name": "oversee", "agent_status": "idle", "focused": True},
    ]

    def herdr(args: Sequence[str]) -> CommandResult:
        herdr_calls.append(list(args))
        return CommandResult(0, json.dumps({"result": {"agents": agents}}), "")

    for allow_wake in (False, True):
        idle, delivered, _ = dispatch_wake.evaluate_wake(
            dispatch_wake.WakeRequest(
                repo=repo,
                run=run,
                folder=folder,
                now=205.0,
                active_writable=0,
                spawned=(),
                ready_count=0,
                consult_needed=("u1",),
                policy=None,
                wake=allow_wake,
                dry_run=False,
                herdr=herdr,
                notify=lambda args: (
                    notify_calls.append(list(args)) or CommandResult(0, "", "")
                ),
            )
        )
        assert idle
        assert delivered is (allow_wake and expected_delivery)
        assert not notify_calls
        if delivered:
            assert receipt.read_bytes() != before
        else:
            assert receipt.read_bytes() == before
    assert not herdr_calls
    assert '"liveness-idle"' in paths.events_file().read_text()


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((), ("--model", "grok-4.7", "--reasoning-effort", "high")),
        (("-m=grok-4.7", "--effort=medium"), ("-m=grok-4.7", "--effort=medium")),
        (("--model=grok-4.7-build-fast",), ("--model=grok-4.7-build-fast",)),
    ],
)
def test_resolve_grok_tier_args(
    args: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    tiers = {"T1": (TierTarget("grok", args),)}
    assert dispatch_batch.resolve_target("T1", tiers) == ("grok", expected)


def test_resolve_target_slots_readonly_exempt_and_spawn_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    tiers = {
        "T1": (TierTarget("bogus", ("--x",)), TierTarget("codex", ("--m", "a"))),
    }
    assert dispatch_batch.resolve_target("T1", tiers) == ("codex", ("--m", "a"))
    assert dispatch_batch.resolve_target("T3", tiers) == ("claude", ())
    assert dispatch_batch.resolve_target("T2-build", None) == ("claude", ())

    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0404-eeee"
    _ = _make_run(repo, run_id)
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | mode | tier |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| b1 | B1 | unassigned | - | no | `true` | build | T2-build |\n"
        "| b2 | B2 | unassigned | - | no | `true` | build | T2-build |\n"
        "| b3 | B3 | unassigned | - | no | `true` | build | T2-build |\n"
        "| r1 | R1 | unassigned | - | no | `true` | research | T1 |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    loaded = units.load_units(repo, run_id)
    assert loaded is not None

    # Live writable claim + recent writable spawn (at exact 180s boundary) count;
    # expired spawn (181s old) and read-only spawn do NOT count.
    _ = claims.claim(
        repo,
        run_id,
        "b1",
        "sess-1",
        str(repo / ".wt"),
        f"run/{run_id}/u/b1",
        now=200.0,
        base=_git(repo, "rev-parse", "HEAD"),
    )
    ledger.append(folder, "spawn", 120.0, unit="b2")  # now=300 -> 180s <= window
    ledger.append(folder, "spawn", 119.0, unit="b3")  # now=300 -> 181s > window
    ledger.append(folder, "spawn", 290.0, unit="r1")  # read-only -> exempt
    active = claims.live_units(repo, run_id, 300.0)
    assert dispatch_batch.active_writable_count(folder, 300.0, loaded, active) == 2

    # spawn_ready with slots=0 skips writable b2/b3 but still spawns read-only r1.
    dry = dispatch_batch.spawn_ready(
        dispatch_batch.BatchSpawn(
            repo=repo,
            run_id=run_id,
            ready=loaded.units,
            slots=0,
            now=300.0,
            dry_run=True,
            tiers=None,
            herdr=None,
            git=_git_runner,
        )
    )
    assert dry == ("r1",)

    # SpawnError is caught, logged as tick-spawn-failed, and does not raise.
    def broken_herdr(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "herdr down")

    failed = dispatch_batch.spawn_ready(
        dispatch_batch.BatchSpawn(
            repo=repo,
            run_id=run_id,
            ready=[loaded.units[1]],
            slots=1,
            now=300.0,
            dry_run=False,
            tiers=None,
            herdr=broken_herdr,
            git=_git_runner,
        )
    )
    assert failed == ()
    log_text = paths.events_file().read_text()
    assert '"tick-spawn-failed"' in log_text


def test_tick_guards_for_inactive_draining_deadline_and_unapproved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    # Unknown run
    assert dispatch.tick(repo, "r-missing", 100.0) == dispatch.TickResult()

    run_id = "r-20261206-0505-ffff"
    run = _make_run(repo, run_id)
    # Unapproved plan (no units.json)
    assert dispatch.tick(repo, run_id, 200.0) == dispatch.TickResult()

    # Exact deadline boundary now == run.deadline
    assert dispatch.tick(repo, run_id, run.deadline) == dispatch.TickResult()

    # Draining run
    with runs.locked_run(run_id) as locked:
        assert locked is not None
        locked.draining_since = 250.0
    assert dispatch.tick(repo, run_id, 260.0) == dispatch.TickResult()

    # Stopped run
    with runs.locked_run(run_id) as locked:
        assert locked is not None
        locked.draining_since = None
        locked.status = "stopped"
    assert dispatch.tick(repo, run_id, 260.0) == dispatch.TickResult()


def test_tick_integrates_done_unit_and_spawns_unlocked_dependent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0606-1111"
    _ = _make_run(repo, run_id)
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Run policy\n\n- max_workers: 1\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| u1 | First | unassigned | - | yes | `true` |\n"
        "| u2 | Second | unassigned | u1 | no | `true` |\n"
    )
    _git(repo, "add", "plan.md")
    _git(repo, "commit", "-m", "add plan")
    _ = units.init_units(plan, run_id, now=100.0)
    _ = integration.ensure_integration(repo, run_id, _git_runner)

    # Commit a change on u1's branch and mark u1 done.
    ubranch = integration.unit_branch(run_id, "u1")
    assert isinstance(
        claims.claim(
            repo, run_id, "u1", "s1", str(repo / "u1"), ubranch, 105.0, base="main"
        ),
        claims.Claim,
    )
    _git(repo, "checkout", "-b", ubranch, integration.integration_branch(run_id))
    (repo / "u1.txt").write_text("done\n")
    _git(repo, "add", "u1.txt")
    _git(repo, "commit", "-m", "u1 work")
    _git(repo, "checkout", "main")
    units.record_done(run_id, "u1", ["true"], 110.0)
    _ = units.set_status(repo, run_id, "u1", "done")

    herdr_calls: list[list[str]] = []
    # dry_run does NOT integrate u1.
    dry = dispatch.tick(
        repo,
        run_id,
        120.0,
        dispatch.TickOptions(
            dry_run=True, git=_git_runner, herdr=_fake_herdr(herdr_calls)
        ),
    )
    assert dry.integrated == ()
    assert dry.spawned == ()

    # Real tick integrates u1 and spawns u2 in the same pass!
    real = dispatch.tick(
        repo,
        run_id,
        130.0,
        dispatch.TickOptions(git=_git_runner, herdr=_fake_herdr(herdr_calls)),
    )
    assert real.integrated == ("u1",)
    assert real.spawned == ("u2",)
    assert claims.holder_of(repo, run_id, "u1") == "s1"
    assert isinstance(
        claims.claim(
            repo, run_id, "u2", "s2", str(repo / "u2"), "u2", 131.0, base="main"
        ),
        claims.Claim,
    )


@pytest.mark.parametrize(
    "policy", ["", "## Run policy\n\n- backlog_paths: backlog\n\n"]
)
def test_tick_closes_only_finished_finite_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run = _make_run(repo, "r-finished")
    plan = repo / "plan.md"
    plan.write_text(
        f"# Plan\n\n{policy}## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | mode |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| r1 | Review | unassigned | - | no | `true` | review |\n"
    )
    _ = units.init_units(plan, run.id, now=100.0)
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
    res = dispatch.tick(repo, run.id, 140.0)
    assert res.closed == (not policy)
    saved = runs.load_run(run.id)
    assert saved is not None
    assert saved.status == ("running" if policy else "ended")


@pytest.fixture
def writable_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Run, str, claims.Claim]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run = _make_run(repo, "r-awaiting-land")
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| u1 | Build | unassigned | - | yes | `true` |\n"
    )
    _ = units.init_units(plan, run.id, now=100.0)
    branch = integration.ensure_integration(repo, run.id, _git_runner).branch
    tree = tmp_path / "worker"
    _git(repo, "worktree", "add", "-b", "worker", str(tree))
    held = claims.claim(
        repo, run.id, "u1", "s1", str(tree), "worker", 105.0, base="main"
    )
    assert isinstance(held, claims.Claim)
    _git(repo, "checkout", branch)
    _git(repo, "commit", "--allow-empty", "-m", "work integrated")
    _git(repo, "checkout", "main")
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
    _record_merge(repo, run, _git(repo, "rev-parse", branch))
    assert not dispatch.tick(repo, run.id, 120.0).closed
    assert cli.main(["status", run.id], now=120.0) == 0
    assert "Status: complete, awaiting landing\n" in capsys.readouterr().out
    assert cli.main(["list"], now=120.0) == 0
    assert "complete, awaiting landing" in capsys.readouterr().out
    assert cli.main(["status", run.id, "--json"], now=120.0) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["status"] == "complete, awaiting landing"
    assert status["progress"]["merged"] == 1
    assert status["progress"]["todo"] == 0
    assert runs.load_run(run.id) == run
    _git(repo, "merge", "--no-ff", branch, "-m", "land build")
    assert cli.main(["status", run.id, "--json"], now=125.0) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "complete"
    assert dispatch.tick(repo, run.id, 130.0).closed
    assert claims.held_by(repo, run.id, held.holder) == held
    assert cli.main(["status", run.id, "--json"], now=131.0) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ended"


@pytest.mark.parametrize("merged", [False, True])
def test_live_claim_renewal_requires_unmerged_unit(
    writable_completion: tuple[Path, Run, str, claims.Claim], merged: bool
) -> None:
    repo, run, branch, held = writable_completion
    _record_merge(repo, run, _git(repo, "rev-parse", branch) if merged else "missing")
    now = held.renewed + claims.RENEW_SECONDS
    _ = hook.handle(
        "claude",
        "PreToolUse",
        {
            "session_id": held.holder,
            "cwd": held.worktree,
            "tool_name": "Read",
            "tool_input": {"file_path": f"{held.worktree}/README.md"},
        },
        environ={"AGENT_RUNS_RUN_ID": run.id},
        now=now,
    )
    expected = held if merged else replace(held, renewed=now)
    assert claims.held_by(repo, run.id, held.holder) == expected
    assert claims.renew(repo, run.id, held.unit, held.holder, now + 1) == (not merged)
    repeated = claims.claim(
        repo,
        run.id,
        held.unit,
        held.holder,
        held.worktree,
        held.branch,
        now + 2,
        base=held.base,
    )
    assert repeated == ("done" if merged else replace(held, renewed=now + 2))
    if merged:
        assert not claims.renew(repo, run.id, held.unit, held.holder, now + held.ttl_s)


def test_tick_consult_ruling_unlocks_and_stale_ruling_reblocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0707-2222"
    _ = _make_run(repo, run_id)
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Run policy\n\n- allow_proposed_up_to_rev: 2\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | tier | irreversibility |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| u1 | Hard | unassigned | - | no | `true` | T3 | 3 |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    state = units.plan_state(repo, run_id)
    assert state.approval is not None
    # Record consult approval for current plan_sha -> u1 becomes spawnable.
    units.record_consult(
        repo,
        run_id,
        units.ConsultRuling(
            unit_id="u1",
            verdict="approve",
            by="sess-consult",
            now=110.0,
        ),
    )
    ok = dispatch.tick(repo, run_id, 120.0, dispatch.TickOptions(dry_run=True))
    assert ok.spawned == ("u1",)
    assert ok.consult_needed == ()

    # Additive plan change gets a new plan_sha -> prior consult ruling for u1 is stale!
    plan.write_text(
        "# Plan\n\n## Run policy\n\n- allow_proposed_up_to_rev: 2\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | tier | irreversibility |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| u1 | Hard | unassigned | - | no | `true` | T3 | 3 |\n"
        "| u2 | Safe | unassigned | - | no | `true` | T1 | 1 |\n"
    )
    _ = units.init_units(plan, run_id, now=130.0)
    stale = dispatch.tick(repo, run_id, 140.0, dispatch.TickOptions(dry_run=True))
    assert stale.spawned == ()
    assert stale.consult_needed == ("u1", "u2")


def test_tick_respects_policy_max_workers_and_skips_integrate_for_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0808-3333"
    _ = _make_run(repo, run_id)
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Run policy\n\n- max_workers: 1\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | mode |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| r1 | Res | unassigned | - | no | `true` | research |\n"
        "| b1 | B1 | unassigned | - | no | `true` | build |\n"
        "| b2 | B2 | unassigned | - | no | `true` | build |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    units.record_done(run_id, "r1", ["true"], 110.0)
    _ = units.set_status(repo, run_id, "r1", "done")

    git_calls: list[list[str]] = []

    def spy_git(argv: Sequence[str]) -> CommandResult:
        git_calls.append(list(argv))
        return _git_runner(argv)

    herdr_calls: list[list[str]] = []
    res = dispatch.tick(
        repo,
        run_id,
        120.0,
        dispatch.TickOptions(git=spy_git, herdr=_fake_herdr(herdr_calls)),
    )
    # Only 1 writable unit spawns (policy.max_workers: 1), and read-only r1 does not integrate.
    assert res.integrated == ()
    assert res.spawned == ("b1",)
    assert not any("merge" in call for call in git_calls)


def test_periodic_tick_queues_each_live_run_and_dispatch_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Run("r-slow", "work", 1.0, 200.0, 0.0, 1, units_repo=str(tmp_path))
    monkeypatch.setattr(
        dispatch,
        "all_runs",
        lambda: [
            run,
            replace(run, id="r-fast"),
            replace(run, id="r-expired", deadline=100.0),
            replace(run, id="r-draining", draining_since=90.0),
            replace(run, id="r-paused", status="paused"),
            replace(run, id="r-no-units", units_repo=None),
        ],
    )

    def fail_inline(*_args: object) -> None:
        raise AssertionError("scheduled tick ran a job inline")

    calls: list[list[str]] = []

    def systemctl(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        return CommandResult(0)

    def runner(program: str, *, seconds: float) -> Runner:
        assert program == "systemctl"
        assert seconds < 120
        return systemctl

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
        ],
    ]


def test_periodic_dispatch_merges_skip_run_ticks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_inline(*_args: object) -> None:
        raise AssertionError("dispatch worktree merge ran a tick")

    merges: list[bool] = []
    monkeypatch.setattr(dispatch, "tick", fail_inline)
    monkeypatch.setattr(
        cli_parallel, "integrate_completed", lambda: merges.append(True) or []
    )
    assert cli.main(["tick-dispatches"], now=100.0) == 0
    assert merges == [True]


def test_manual_tick_integrates_dispatches_unless_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    merges: list[bool] = []
    monkeypatch.setattr(
        cli_parallel, "integrate_completed", lambda: merges.append(True) or []
    )
    assert cli_parallel.cmd_tick("", True, False, {}, 100.0) == 0
    assert merges == []
    assert cli_parallel.cmd_tick("", False, False, {}, 100.0) == 0
    assert merges == [True]


@pytest.mark.parametrize(
    ("year", "left"), [(2099, 27), (2000, 0), (2099, 0), (2099, None)]
)
def test_explicit_provider_bypasses_worker_cutoff_until_expiry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    year: int,
    left: int | None,
) -> None:
    from agent_ops import quota_select

    state = paths.state_dir()
    state.mkdir(parents=True)
    (state / "worker-codex-until").write_text(f"{year}-01-01T00:00:00+00:00")

    quota = tmp_path / "agent-quota"
    scores = json.dumps({"scores": [{"agent": "codex", "left_pct": left}]})
    quota.write_text(f"#!/bin/sh\nprintf '%s\\n' '{scores}'\n")
    quota.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    repo = tmp_path / "repo"
    repo.mkdir()
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Check route", kind="grok", model="grok-4.7"
    )
    ctx = quota_select.SelectContext("build", explicit_kind="grok")
    kind, flags, fallback = dispatch_worker._worker_host(opts, ctx)
    assert (kind, flags, fallback) == (
        "grok",
        ("--reasoning-effort", "high", "--model", "grok-4.7"),
        False,
    )
    if year == 2099:
        calls: list[list[str]] = []
        monkeypatch.setattr(
            dispatch_worker, "make_runner", lambda _name: _fake_herdr(calls)
        )
        monkeypatch.setattr(
            dispatch_cli.divisions, "require_orchestrator", lambda _env: None
        )
        assert dispatch_cli.cmd_dispatch(opts) == 0
        assert (
            "Explicit --kind grok overrides the temporary worker-codex-until pin."
            in capsys.readouterr().out
        )
        codex = dispatch_worker.DispatchOptions(str(repo), "Check route", kind="codex")
        if left:
            assert (
                dispatch_worker._worker_host(
                    codex, quota_select.SelectContext("build", explicit_kind="codex")
                )[0]
                == "codex"
            )
            parsed = cli._parser().parse_args(
                ["dispatch", "repo", "Check route", "--model", "gpt-6.2-astra"]
            )
            pinned = dispatch_worker.options_from_args(parsed, cli_parallel.perm_spec)
            host, flags, fallback = dispatch_worker._worker_host(
                pinned, quota_select.SelectContext("build")
            )
            assert (host, flags[1], fallback) == ("codex", "gpt-6.2-astra", False)
        else:
            reason = "unavailable" if left is None else "exhausted"
            with pytest.raises(
                worker_models.WorkerPolicyError, match=f"quota is {reason}"
            ):
                dispatch_worker._worker_host(
                    codex, quota_select.SelectContext("build", explicit_kind="codex")
                )


def test_explicit_host_can_dispatch_with_malformed_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = paths.state_dir()
    state.mkdir(parents=True)
    (state / "worker-codex-until").write_text("invalid timestamp")
    monkeypatch.setattr(worker_models, "_check_codex_worker_quota", pytest.fail)
    opts = dispatch_worker.DispatchOptions(
        str(tmp_path), "Read logs", "investigate", "grok"
    )
    result = dispatch_worker.dispatch_worker(opts, runner=_fake_herdr([]))
    assert not result.error
    assert result.kind == "grok"
    assert "Using explicit --kind grok" in result.policy_note
    with pytest.raises(
        worker_models.WorkerPolicyError, match="Cannot read worker Codex cutoff"
    ):
        dispatch_worker.dispatch_worker(replace(opts, kind=""), runner=_fake_herdr([]))
