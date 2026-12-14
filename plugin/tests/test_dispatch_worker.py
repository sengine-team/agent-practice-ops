"""Tests for one-command worker dispatch, model rotation, and provider cutoffs."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr as _fake_herdr
from _dispatch_helpers import init_repo as _init_repo
from agent_ops import (
    cli,
    cli_parallel,
    codex_fallback,
    dispatch_cli,
    dispatch_worker,
    dispatch_worktree,
    handoffs,
    herdr_prompt,
    herdr_verify,
    merge_holds,
    paths,
    prompts,
    worker_models,
)
from agent_ops.codex_hook_gate import HookCheck
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence


def _record_dispatch(repo: Path, ident: str, task: str) -> None:
    folder = paths.state_dir() / "dispatches"
    folder.mkdir(parents=True)
    row = {"repo": str(repo), "mode": "build", "machine": "local", "task": task}
    _ = (folder / f"{ident}.json").write_text(json.dumps(row), encoding="utf-8")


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

    div = divisions.Division("agent-practice", short="ap", repos=(tmp_path,))
    monkeypatch.setattr(divisions, "load_divisions", lambda: {"agent-practice": div})
    calls: list[list[str]] = []
    launch = _fake_herdr(calls)
    labels = ["oversee", "ap:ovr", "ap:ao", "unrelated"]
    if existing:
        labels.append("oversee:ao")

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["workspace", "list"]:
            ws = [{"workspace_id": label, "label": label} for label in labels]
            return CommandResult(0, json.dumps({"result": {"workspaces": ws}}))
        return launch(args)

    parsed_mode = dispatch_worker.parse_mode(mode)
    opts = dispatch_worker.DispatchOptions(
        str(tmp_path), "Review the decision queue", parsed_mode, "claude"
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
    create_cmds = (["workspace", "create"], ["tab", "create"])
    opened = [call for call in calls if call[:2] in create_cmds]
    action = "tab" if expected in labels else "workspace"
    assert (len(opened), opened[0][:2]) == (1, [action, "create"])
    assert {expected, "--no-focus"} <= set(opened[0])
    assert not any(c[:2] in (["pane", "close"], ["workspace", "rename"]) for c in calls)


def test_supersession_refuses_duplicates_and_holds_only_started_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, task, old = _init_repo(tmp_path), "Fix b-20261214-0400-abcd", "d-old"
    _record_dispatch(repo, old, task)
    assert dispatch_worktree.prepare_build_worktree(repo, old, "", "old-worker")
    refuse = dispatch_worker.duplicate_error(
        dispatch_worker.DispatchOptions(str(repo), task), repo
    )
    assert f"Overlapping dispatch: {old}" in refuse
    with monkeypatch.context() as start:
        start.setattr(
            dispatch_worker,
            "start_agent_verified",
            lambda *_args: herdr_verify.VerifiedLaunch(
                ready=False, error="agent start failed"
            ),
        )
        failed = dispatch_worker.dispatch_worker(
            dispatch_worker.DispatchOptions(
                str(repo), task, mode="garden", supersedes=old
            ),
            runner=_fake_herdr([]),
        )
    assert failed.error == "agent start failed"
    assert merge_holds.load_holds() == []
    _ = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(repo), task, supersedes=old),
        runner=_fake_herdr([]),
    )
    assert [hold.key for hold in merge_holds.load_holds()] == [old]


def test_legacy_prompt_bounds_a_commit_abbreviation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    body = "Dispatched `x`. Task: abc1234. Work in isolated worktree x."
    _ = prompts.write_prompt("dispatch-d-old", body)
    assert prompts.dispatch_task("d-old", None) == "abc1234"


def test_stale_incomplete_record_skips_when_agent_absent_on_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from agent_ops import offload

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, ident = _init_repo(tmp_path), "d-20261213-1632-2b39"
    folder = paths.state_dir() / "dispatches"
    folder.mkdir(parents=True)
    row = {"repo": str(repo), "mode": "build", "machine": "legion", "agent": "ao-push"}
    _ = (folder / f"{ident}.json").write_text(json.dumps(row), encoding="utf-8")
    row2 = {**row, "task": "Fix b-20261214-1040-1a5d", "agent_kind": "claude"}
    _ = (folder / "d-dead-2.json").write_text(json.dumps(row2), encoding="utf-8")
    host = offload.OffloadHost("legion", "legion-ssh", herdr_machine="l-legion")
    monkeypatch.setattr(offload, "load_hosts", lambda *_a, **_k: (host,))
    agents: list[dict[str, str]] = []
    rc, base = [0], _fake_herdr([])

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["--machine", "l-legion", "agent", "list"]:
            return CommandResult(rc[0], json.dumps({"result": {"agents": agents}}), "")
        return base(args)

    opts = dispatch_worker.DispatchOptions(str(repo), row2["task"], machine="local")
    dry = dispatch_worker.dispatch_worker(replace(opts, dry_run=True), runner=herdr)
    assert (dry.error, all(k in dry.policy_note for k in (ident, "d-dead-2"))) == (
        "",
        True,
    )
    wt = dispatch_worktree.prepare_build_worktree(repo, ident, "", "push")
    assert wt is not None
    for step in ("wt", "rm_wt", "live", "err"):
        if step == "rm_wt":
            shutil.rmtree(wt.worktree)
        agents[:], rc[0] = (
            ([{"name": "ao-push"}] if step == "live" else []),
            int(step == "err"),
        )
        res = dispatch_worker.dispatch_worker(replace(opts, dry_run=True), runner=herdr)
        assert (
            (not res.error)
            if step == "rm_wt"
            else (f"Cannot verify dispatch {ident}" in res.error)
        )
    agents[:], rc[0] = [], 0
    live = dispatch_worker.dispatch_worker(opts, runner=herdr)
    assert (live.error, ident in live.policy_note) == ("", True)


def test_finished_dispatch_with_landed_leftover_worktree_is_inactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from _dispatch_helpers import git
    from agent_ops import briefs, dispatch_context, offload_return

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, ident = _init_repo(tmp_path), "d-20261213-2342-f5a9"
    task = "Fix b-20261213-2344-b470"
    folder = paths.state_dir() / "dispatches"
    folder.mkdir(parents=True)
    row = {
        "repo": str(repo),
        "mode": "build",
        "machine": "local",
        "agent": "ao-dev",
        "agent_kind": "codex",
        "task": task,
    }
    _ = (folder / f"{ident}.json").write_text(json.dumps(row), encoding="utf-8")
    wt = dispatch_worktree.prepare_build_worktree(repo, ident, "omarchy", "ao-dev")
    assert wt is not None
    _ = briefs.add_brief(
        briefs.BriefInput("omarchy", "landed", "done", "info", str(repo), ident)
    )
    opts = dispatch_worker.DispatchOptions(
        str(repo), task, machine="local", dry_run=True
    )
    ok = dispatch_worker.dispatch_worker(opts, runner=_fake_herdr([]))
    assert (ok.error, ident in ok.policy_note) == ("", True)
    # Live agent or unreachable Herdr on landed leftover worktree still overlaps
    live_h = _fake_herdr([])

    def live_runner(args: Sequence[str]) -> CommandResult:
        if list(args) == ["agent", "list"]:
            return CommandResult(
                0, json.dumps({"result": {"agents": [{"name": "ao-dev"}]}}), ""
            )
        return live_h(args)

    assert (
        f"Overlapping dispatch: {ident}"
        in dispatch_worker.dispatch_worker(opts, runner=live_runner).error
    )
    assert (
        f"Overlapping dispatch: {ident}"
        in dispatch_worker.dispatch_worker(
            opts, runner=_fake_herdr([], holder_status="unavailable")
        ).error
    )
    # Dirty and clean unmerged leftover worktrees still overlap
    wt_dir = Path(wt.worktree)
    _ = (wt_dir / "unmerged.txt").write_text("x\n", encoding="utf-8")
    assert (
        f"Overlapping dispatch: {ident}"
        in dispatch_worker.dispatch_worker(opts, runner=_fake_herdr([])).error
    )
    _ = git(wt_dir, "add", "unmerged.txt")
    _ = git(wt_dir, "commit", "-m", "unmerged")
    assert (
        f"Overlapping dispatch: {ident}"
        in dispatch_worker.dispatch_worker(opts, runner=_fake_herdr([])).error
    )
    # Missing machine or active remote offload fails closed; finished() handles reaped & local vs remote release
    _ = (folder / "d-nomach.json").write_text(
        json.dumps({"repo": str(repo), "mode": "build", "agent": "ao-x"}),
        encoding="utf-8",
    )
    assert (
        "Cannot verify dispatch d-nomach"
        in dispatch_worker.dispatch_worker(opts, runner=_fake_herdr([])).error
    )
    (folder / "d-nomach.json").unlink()
    _ = (folder / "d-rem.json").write_text(
        json.dumps(
            {"repo": str(repo), "mode": "build", "machine": "local", "agent": "ao-r"}
        ),
        encoding="utf-8",
    )
    offload_return.remember(
        offload_return.RemoteDispatch(
            "d-rem", "", str(repo), "build", "legion", "ssh", "p"
        )
    )
    assert (
        "Cannot verify dispatch d-rem"
        in dispatch_worker.dispatch_worker(opts, runner=_fake_herdr([])).error
    )
    assert dispatch_context.finished({}, replace(wt, status="reaped"), False)
    assert dispatch_context.finished(
        {"mode": "release", "machine": "local"}, None, True
    )
    assert not dispatch_context.finished(
        {"mode": "release", "machine": "legion"}, None, True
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
            ws = [{"workspace_id": "w1", "label": "repo:ao"}]
            return CommandResult(0, json.dumps({"result": {"workspaces": ws}}))
        if list(args[:2]) != ["agent", "start"]:
            return result
        attempts.append(elapsed)
        if ready_at is not None and elapsed >= ready_at:
            return result
        if code == "agent_pane_busy":
            msg = "agent target pane w1:p2 is not an available shell"
            err = json.dumps({"error": {"code": code, "message": msg}})
            return CommandResult(1, err, "Herdr diagnostic")
        msg = "agent_pane_busy is mentioned here"
        return CommandResult(
            1, "", json.dumps({"error": {"code": code, "message": msg}})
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
    argv = ["dispatch", str(tmp_path), "Read logs", "--mode", "investigate"]
    assert cli.main([*argv, "--kind", kind, "--model", "chosen-model"]) == 0
    start = next(args for args in calls if args[:2] == ["agent", "start"])
    assert (start[-2:], start[3:5]) == ([flag, "chosen-model"], ["--kind", kind])
    assert "chosen-model" in capsys.readouterr().out
    (record,) = (paths.state_dir() / "dispatches").glob("*.json")
    event = json.loads(record.read_text())
    assert (event["model"], event["agent_kind"]) == ("chosen-model", kind)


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

    argv = ["start", "4h", "--spawn-route", "--kind", "codex", "--model", "gpt-6.1-sol"]
    assert cli.main(argv, now=100.0, cwd=str(repo)) == 0
    start = next(args for args in calls if args[:2] == ["agent", "start"])
    assert (start[3:5], start[-2:]) == (
        ["--kind", "codex"],
        ["-m", override or "gpt-6.1-sol"],
    )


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


@pytest.mark.parametrize("delivery", ["sent", "pending", "dropped", "working", "lost"])
def test_claude_dispatch_checks_composer_after_folder_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _seconds: None)
    calls: list[list[str]] = []
    run = _fake_herdr(calls)
    prompt = ""
    reads = 0
    startup = iter(
        (
            "Quick safety check\n\u276f 1. Yes, I trust this folder",
            "──────\n\u276f\n──────",
        )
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
                    return CommandResult(0, next(startup, "──────\n\u276f\n──────"), "")
                reads += 1
                if (
                    delivery == "lost"
                    or (delivery == "dropped" and reads <= 5)
                    or delivery == "working"
                ):
                    return CommandResult(0, "──────\n\u276f\n──────", "")
                text = _claude_composer_screen(
                    prompt, pending=delivery == "pending" and reads <= 5
                )
                return CommandResult(0, text, "")
            case ("agent", "get") if delivery == "working":
                return CommandResult(
                    0, '{"result":{"agent":{"agent_status":"working"}}}', ""
                )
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
    assert len(retries) == (delivery == "pending")
    assert sum(c[:2] == ["agent", "prompt"] for c in calls) == 1 + (
        delivery in {"dropped", "lost"}
    )
    assert bool(result.error) == (delivery == "lost")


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
    kind, flags, fallback = dispatch_worker.worker_host(opts, ctx)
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
                dispatch_worker.worker_host(
                    codex, quota_select.SelectContext("build", explicit_kind="codex")
                )[0]
                == "codex"
            )
            parsed = cli._parser().parse_args(
                ["dispatch", "repo", "Check route", "--model", "gpt-6.2-astra"]
            )
            pinned = dispatch_worker.options_from_args(parsed, cli_parallel.perm_spec)
            host, flags, fallback = dispatch_worker.worker_host(
                pinned, quota_select.SelectContext("build")
            )
            assert (host, flags[1], fallback) == ("codex", "gpt-6.2-astra", False)
        else:
            reason = "unavailable" if left is None else "exhausted"
            with pytest.raises(
                worker_models.WorkerPolicyError, match=f"quota is {reason}"
            ):
                dispatch_worker.worker_host(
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


def test_workspace_prefix_surfaces_match_live_label(tmp_path: Path) -> None:
    from agent_ops import brief_list_view, divisions, rotate_policy, route_spawn

    div = divisions.Division(
        "standard-ebooks", short="seb", workspace_prefix="std-ebooks"
    )
    cfg = {"standard-ebooks": div}
    assert "std-ebooks:ovr" in brief_list_view._division_heading("standard-ebooks", cfg)
    spec = route_spawn.RouteSpec("r-1", "Check", "", tmp_path, "claude")
    assert "std-ebooks:ovr" in route_spawn._route_brief(spec, div)
    for live in ("seb:ovr", "std-ebooks:ovr"):
        found = rotate_policy.find_leader(
            cfg, [], {live: ("w", "idle")}, "seb", "seb:ovr"
        )
        assert found is not None
        assert found.ws_label == live


@pytest.mark.parametrize(
    ("pinned", "effort", "expected"),
    [
        (True, "high", "model_reasoning_effort=high"),
        (True, "", "model_reasoning_effort=medium"),
        (False, "high", "model_reasoning_effort=high"),
        (False, "", "model_reasoning_effort=medium"),
    ],
)
def test_worker_host_preserves_explicit_codex_effort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pinned: bool,
    effort: str,
    expected: str,
) -> None:
    from agent_ops import quota_select

    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: pinned)
    opts = dispatch_worker.DispatchOptions(
        str(tmp_path), "Check effort", kind="codex", effort=effort
    )
    ctx = quota_select.SelectContext("build", explicit_kind="codex", effort=effort)
    kind, flags, _fallback = dispatch_worker.worker_host(opts, ctx)
    assert kind == "codex"
    assert ("-c", expected) == (flags[flags.index("-c")], flags[flags.index("-c") + 1])
