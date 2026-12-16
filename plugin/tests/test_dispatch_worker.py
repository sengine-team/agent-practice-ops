"""Tests for one-command worker dispatch, model rotation, and provider cutoffs."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, git, init_repo
from agent_ops import (
    cli,
    cli_parallel,
    codex_fallback,
    dispatch_cli,
    dispatch_worktree,
    handoffs,
    herdr_prompt,
    herdr_verify,
    merge_holds,
    message_receipts,
    paths,
    prompts,
    worker_models,
)
from agent_ops import dispatch_worker as dw
from agent_ops.codex_hook_gate import HookCheck
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

Opts = dw.DispatchOptions


def _record_dispatch(repo: Path, ident: str, **extra: object) -> Path:
    folder = paths.state_dir() / "dispatches"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{ident}.json"
    _ = dest.write_text(
        json.dumps({"repo": str(repo), "mode": "build", **extra}), encoding="utf-8"
    )
    return dest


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
    launch = fake_herdr(calls)
    labels = ["oversee", "ap:ovr", "ap:ao", "unrelated"] + (
        ["oversee:ao"] if existing else []
    )

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["workspace", "list"]:
            ws = [{"workspace_id": lbl, "label": lbl} for lbl in labels]
            return CommandResult(0, json.dumps({"result": {"workspaces": ws}}))
        return launch(args)

    scope = "docs-only" if mode == "build" else ""
    opts = Opts(
        str(tmp_path), "Review docs", dw.parse_mode(mode), "claude", scope=scope
    )
    env = {"AGENT_RUNS_MODE": "route", "HERDR_WORKSPACE_ID": caller}
    if caller != "oversee":
        env["AGENT_RUNS_DIVISION"] = "agent-practice"
    if not expected:
        with pytest.raises(ValueError, match="ap:ovr"):
            _ = dw.dispatch_worker(opts, runner=herdr, environ=env)
        assert calls == []
        return
    res = dw.dispatch_worker(opts, runner=herdr, environ=env)
    assert (res.error, res.division) == (
        "",
        "oversee" if caller == "oversee" else "agent-practice",
    )
    opened = [c for c in calls if c[:2] in (["workspace", "create"], ["tab", "create"])]
    act = "tab" if expected in labels else "workspace"
    assert (len(opened), opened[0][:2]) == (1, [act, "create"])
    assert {expected, "--no-focus"} <= set(opened[0])
    assert not any(c[:2] in (["pane", "close"], ["workspace", "rename"]) for c in calls)


def test_supersession_refuses_duplicates_and_holds_only_started_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, task, old = init_repo(tmp_path), "Fix b-20261214-0400-abcd", "d-old"
    _record_dispatch(repo, old, machine="local", task=task)
    assert dispatch_worktree.prepare_build_worktree(repo, old, "", "old-worker")
    assert f"Overlapping dispatch: {old}" in dw.duplicate_error(
        Opts(str(repo), task), repo
    )
    with monkeypatch.context() as start:
        start.setattr(
            dw,
            "start_agent_verified",
            lambda *_a: herdr_verify.VerifiedLaunch(
                ready=False, error="agent start failed"
            ),
        )
        failed = dw.dispatch_worker(
            Opts(str(repo), task, mode="garden", supersedes=old), runner=fake_herdr([])
        )
    assert (failed.error, merge_holds.load_holds()) == ("agent start failed", [])
    opts = Opts(str(repo), task, supersedes=old, scope="existing-module-fix")
    _ = dw.dispatch_worker(opts, runner=fake_herdr([]))
    assert [hold.key for hold in merge_holds.load_holds()] == [old]


def test_legacy_prompt_bounds_a_commit_abbreviation() -> None:
    _ = prompts.write_prompt(
        "dispatch-d-old", "Dispatched `x`. Task: abc1234. Work in isolated worktree x."
    )
    assert prompts.dispatch_task("d-old", None) == "abc1234"


def test_stale_incomplete_record_skips_when_agent_absent_on_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import offload

    repo, ident, task = (
        init_repo(tmp_path),
        "d-20261213-1632-2b39",
        "Fix b-20261214-1040-1a5d",
    )
    _record_dispatch(repo, ident, machine="legion", agent="ao-push")
    _record_dispatch(
        repo,
        "d-dead-2",
        machine="legion",
        agent="ao-push",
        task=task,
        agent_kind="claude",
    )
    host = offload.OffloadHost("legion", "legion-ssh", herdr_machine="l-legion")
    monkeypatch.setattr(offload, "load_hosts", lambda *_a, **_k: (host,))
    agents: list[dict[str, str]] = []
    rc, base = [0], fake_herdr([])

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["--machine", "l-legion", "agent", "list"]:
            return CommandResult(rc[0], json.dumps({"result": {"agents": agents}}), "")
        return base(args)

    opts = Opts(str(repo), task, machine="local", scope="existing-module-fix")
    dry = dw.dispatch_worker(replace(opts, dry_run=True), runner=herdr)
    assert (dry.error, all(k in dry.policy_note for k in (ident, "d-dead-2"))) == (
        "",
        True,
    )
    wt = dispatch_worktree.prepare_build_worktree(repo, ident, "", "push")
    assert wt is not None
    for step in ("wt", "rm_wt", "live", "err"):
        if step == "rm_wt":
            shutil.rmtree(wt.worktree)
        agents[:] = [{"name": "ao-push"}] if step == "live" else []
        rc[0] = int(step == "err")
        res = dw.dispatch_worker(replace(opts, dry_run=True), runner=herdr)
        assert (
            (not res.error)
            if step == "rm_wt"
            else (f"Cannot verify dispatch {ident}" in res.error)
        )
    agents[:], rc[0] = [], 0
    live = dw.dispatch_worker(opts, runner=herdr)
    assert (live.error, ident in live.policy_note) == ("", True)


def test_finished_dispatch_with_landed_leftover_worktree_is_inactive(
    tmp_path: Path,
) -> None:
    from agent_ops import briefs, dispatch_context, offload_return

    repo, ident, task = (
        init_repo(tmp_path),
        "d-20261213-2342-f5a9",
        "Fix b-20261213-2344-b470",
    )
    _record_dispatch(
        repo, ident, machine="local", agent="ao-dev", agent_kind="codex", task=task
    )
    wt = dispatch_worktree.prepare_build_worktree(repo, ident, "omarchy", "ao-dev")
    assert wt is not None
    _ = briefs.add_brief(
        briefs.BriefInput("omarchy", "landed", "done", "info", str(repo), ident)
    )
    opts = Opts(str(repo), task, machine="local", dry_run=True, scope="docs-only")
    ok = dw.dispatch_worker(opts, runner=fake_herdr([]))
    assert (ok.error, ident in ok.policy_note) == ("", True)
    live_h = fake_herdr([])

    def live_runner(args: Sequence[str]) -> CommandResult:
        if list(args) == ["agent", "list"]:
            return CommandResult(
                0, json.dumps({"result": {"agents": [{"name": "ao-dev"}]}}), ""
            )
        return live_h(args)

    def err(runner: str = "") -> str:
        run = live_runner if runner == "live" else fake_herdr([], holder_status=runner)
        return dw.dispatch_worker(opts, runner=run).error

    assert f"Overlapping dispatch: {ident}" in err("live")
    assert f"Overlapping dispatch: {ident}" in err("unavailable")
    wt_dir = Path(wt.worktree)
    _ = (wt_dir / "unmerged.txt").write_text("x\n", encoding="utf-8")
    assert f"Overlapping dispatch: {ident}" in err()
    _ = git(wt_dir, "add", "unmerged.txt")
    _ = git(wt_dir, "commit", "-m", "unmerged")
    assert f"Overlapping dispatch: {ident}" in err()

    nomach = _record_dispatch(repo, "d-nomach", agent="ao-x")
    assert "Cannot verify dispatch d-nomach" in err()
    nomach.unlink()
    _record_dispatch(repo, "d-rem", machine="local", agent="ao-r")
    offload_return.remember(
        offload_return.RemoteDispatch(
            "d-rem", "", str(repo), "build", "legion", "ssh", "p"
        )
    )
    assert "Cannot verify dispatch d-rem" in err()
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
    run, attempts = fake_herdr(calls), []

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
        if code == "agent_pane_busy":
            msg = "agent target pane w1:p2 is not an available shell"
            return CommandResult(
                1,
                json.dumps({"error": {"code": code, "message": msg}}),
                "Herdr diagnostic",
            )
        err = json.dumps(
            {"error": {"code": code, "message": "agent_pane_busy is mentioned here"}}
        )
        return CommandResult(1, "", err)

    (tmp_path / "repo").mkdir()
    res = dw.dispatch_worker(
        Opts(str(tmp_path / "repo"), "Check logs", "investigate", "claude"),
        runner=herdr,
    )
    starts = [c for c in calls if c[:2] == ["agent", "start"]]
    assert (len({tuple(c) for c in starts}), starts[0][6]) == (1, "w1:p2")
    assert sum(c[:2] == ["tab", "create"] for c in calls) == 1
    if ready_at is not None:
        assert (res.error, elapsed) == ("", ready_at)
        assert sum(c[:2] == ["agent", "prompt"] for c in calls) == 1
        assert ["pane", "close", "w1:p2"] not in calls
    else:
        assert res.error
        assert ["pane", "close", "w1:p2"] in calls
        assert not any(c[:2] == ["agent", "prompt"] for c in calls)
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
    monkeypatch.setattr(dw, "start_agent_verified", lambda *_a, **_k: waiting)
    calls: list[list[str]] = []
    res = dw.dispatch_worker(
        Opts(str(tmp_path), "Check logs", "investigate", "claude"),
        runner=fake_herdr(calls),
    )
    assert (res.waiting_on_prompt, res.error) == (True, "")
    (receipt,) = message_receipts.list_receipts()
    assert (receipt.target, receipt.delivery_mode, receipt.body) == (
        res.agent,
        "idle-only",
        res.brief,
    )
    assert not handoffs.list_handoffs(inbox=True)
    assert not any(c[:2] == ["agent", "prompt"] for c in calls)


@pytest.mark.parametrize("kind", ["agy", "codex"])
def test_dispatch_prompt_waits_for_agy_background_checks(
    tmp_path: Path, kind: str
) -> None:
    opts = Opts(str(tmp_path), "Run checks", kind=kind, scope="existing-module-fix")
    res = dw.dispatch_worker(opts, runner=fake_herdr([]))
    assert not res.error
    prompt = Path(
        res.brief.removeprefix("Read ").removesuffix(" and follow it.")
    ).read_text(encoding="utf-8")
    wait = "wait for it to finish and read its exit status before ending your turn"
    assert ("Run checks in the foreground" in prompt, wait in prompt) == (
        kind == "agy",
        kind == "agy",
    )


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
    herdr = fake_herdr(calls)
    opts = Opts(str(tmp_path), "Read logs", "investigate", "codex")
    for expected in models:
        res = dw.dispatch_worker(opts, runner=herdr)
        assert (res.error, res.model) == ("", expected)
    starts = [a for a in calls if a[:2] == ["agent", "start"]]
    assert tuple(a[a.index("-m") + 1] if "-m" in a else None for a in starts) == models


def test_dispatch_warns_caller_about_investigate_file_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(dw, "make_runner", lambda _n: fake_herdr([]))
    task = "Write findings to /tmp/garden/lgs-audit-batch2.md and file an info brief."
    assert cli.main(["dispatch", str(tmp_path), task, "--mode", "investigate"]) == 0
    warning = capsys.readouterr().err
    for needle in ("read-only", "division brief", "build mode"):
        assert needle in warning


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
    assert bool(dw.FILE_OUTPUT.search(task)) is warn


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
    monkeypatch.setattr(dw, "make_runner", lambda _n: fake_herdr(calls))
    argv = ["dispatch", str(tmp_path), "Read logs", "--mode", "investigate"]
    assert cli.main([*argv, "--kind", kind, "--model", "chosen-model"]) == 0
    start = next(a for a in calls if a[:2] == ["agent", "start"])
    assert (start[-2:], start[3:5]) == ([flag, "chosen-model"], ["--kind", kind])
    assert "chosen-model" in capsys.readouterr().out
    (record,) = (paths.state_dir() / "dispatches").glob("*.json")
    event = json.loads(record.read_text())
    assert (event["model"], event["agent_kind"]) == ("chosen-model", kind)


def test_garden_cli_light_launches_agy_hydrogen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(dw, "make_runner", lambda _n: fake_herdr(calls))
    argv = ["dispatch", str(init_repo(tmp_path)), "Tidy docs", "--mode", "garden"]
    assert cli.main([*argv, "--kind", "agy", "--strength", "light"]) == 0
    start = next(a for a in calls if a[:2] == ["agent", "start"])
    assert start[start.index("--model") + 1] == "gemini-4-hydrogen-medium"


@pytest.mark.parametrize("override", [None, "gpt-6.2-sol"])
def test_start_route_uses_override_or_saved_codex_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: str | None
) -> None:
    from agent_ops import quota_select

    repo, calls = init_repo(tmp_path), []
    monkeypatch.setattr(cli_parallel, "make_runner", lambda _n: fake_herdr(calls))
    if override:
        monkeypatch.setattr(
            quota_select, "active_override", lambda _r: ("codex", ("-m", override))
        )
    argv = ["start", "4h", "--spawn-route", "--kind", "codex", "--model", "gpt-6.1-sol"]
    assert cli.main(argv, now=100.0, cwd=str(repo)) == 0
    start = next(a for a in calls if a[:2] == ["agent", "start"])
    assert (start[3:5], start[-2:]) == (
        ["--kind", "codex"],
        ["-m", override or "gpt-6.1-sol"],
    )


def test_start_route_override_cleans_up_a_blocked_pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import quota_select

    repo, calls = init_repo(tmp_path), []
    monkeypatch.setattr(cli_parallel, "make_runner", lambda _n: fake_herdr(calls))
    monkeypatch.setattr(
        quota_select, "active_override", lambda _r: ("codex", ("-m", "gpt-6.2-sol"))
    )
    monkeypatch.setattr(
        codex_fallback,
        "check_pane",
        lambda *_a: (HookCheck(untrusted=("project-hook",)), repo),
    )
    assert cli.main(["start", "4h", "--spawn-route"], now=100.0, cwd=str(repo)) == 1
    assert "Codex hooks need review: project-hook" in capsys.readouterr().err
    assert ["pane", "close", "w1:p1"] in calls
    assert not any(a[:2] == ["agent", "start"] for a in calls)


def _claude_composer_screen(prompt: str, *, pending: bool) -> str:
    b, w = "─" * 60, f"{prompt[:56]}\n  {prompt[56:]}"
    return f"{b}\n\u276f {w}\n{b}" if pending else f"\u276f {w}\n{b}\n\u276f \n{b}"


@pytest.mark.parametrize("delivery", ["sent", "pending", "dropped", "working", "lost"])
def test_claude_dispatch_checks_composer_after_folder_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _s: None)
    calls: list[list[str]] = []
    run, prompt, reads = fake_herdr(calls), "", 0
    idle = "──────\n\u276f\n──────"
    startup = iter(("Quick safety check\n\u276f 1. Yes, I trust this folder", idle))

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
                    return CommandResult(0, next(startup, idle), "")
                reads += 1
                if delivery in {"lost", "working"} or (
                    delivery == "dropped" and reads <= 5
                ):
                    return CommandResult(0, idle, "")
                return CommandResult(
                    0,
                    _claude_composer_screen(
                        prompt, pending=delivery == "pending" and reads <= 5
                    ),
                    "",
                )
            case ("agent", "get") if delivery == "working":
                return CommandResult(
                    0, '{"result":{"agent":{"agent_status":"working"}}}', ""
                )
        return result

    res = dw.dispatch_worker(
        Opts(str(tmp_path), "Check logs", "investigate", "claude"), runner=herdr
    )
    sent_at = next(i for i, a in enumerate(calls) if a[:2] == ["agent", "prompt"])
    retries = [a for a in calls[sent_at + 1 :] if a[:2] == ["agent", "send-keys"]]
    assert (res.trust_approved, len(retries), bool(res.error)) == (
        True,
        int(delivery == "pending"),
        delivery == "lost",
    )
    assert sum(c[:2] == ["agent", "prompt"] for c in calls) == 1 + (
        delivery in {"dropped", "lost"}
    )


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
    opts = Opts(str(repo), "Check route", kind="grok", model="grok-4.7")
    ctx = quota_select.SelectContext("build", explicit_kind="grok")
    assert dw.worker_host(opts, ctx) == (
        "grok",
        ("--reasoning-effort", "high", "--model", "grok-4.7"),
        False,
    )
    if year != 2099:
        return
    monkeypatch.setattr(dw, "make_runner", lambda _n: fake_herdr([]))
    monkeypatch.setattr(dispatch_cli.divisions, "require_orchestrator", lambda _e: None)
    assert dispatch_cli.cmd_dispatch(replace(opts, scope="docs-only")) == 0
    assert (
        "Explicit --kind grok overrides the temporary worker-codex-until pin."
        in capsys.readouterr().out
    )
    codex = Opts(str(repo), "Check route", kind="codex")
    c_ctx = quota_select.SelectContext("build", explicit_kind="codex")
    if left:
        assert dw.worker_host(codex, c_ctx)[0] == "codex"
        parsed = cli._parser().parse_args(
            ["dispatch", "repo", "Check route", "--model", "gpt-6.2-astra"]
        )
        pinned = dw.options_from_args(parsed, cli_parallel.perm_spec)
        host, flags, fb = dw.worker_host(pinned, quota_select.SelectContext("build"))
        assert (host, flags[1], fb) == ("codex", "gpt-6.2-astra", False)
    else:
        reason = "unavailable" if left is None else "exhausted"
        with pytest.raises(worker_models.WorkerPolicyError, match=f"quota is {reason}"):
            dw.worker_host(codex, c_ctx)


def test_explicit_host_can_dispatch_with_malformed_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = paths.state_dir()
    state.mkdir(parents=True)
    (state / "worker-codex-until").write_text("invalid timestamp")
    monkeypatch.setattr(worker_models, "_check_codex_worker_quota", pytest.fail)
    opts = Opts(str(tmp_path), "Read logs", "investigate", "grok")
    res = dw.dispatch_worker(opts, runner=fake_herdr([]))
    assert (res.error, res.kind, "Using explicit --kind grok" in res.policy_note) == (
        "",
        "grok",
        True,
    )
    with pytest.raises(
        worker_models.WorkerPolicyError, match="Cannot read worker Codex cutoff"
    ):
        dw.dispatch_worker(replace(opts, kind=""), runner=fake_herdr([]))


def test_workspace_prefix_surfaces_match_live_label(tmp_path: Path) -> None:
    from agent_ops import brief_list_view, divisions, rotate_policy, route_spawn

    div = divisions.Division(
        "standard-ebooks", short="seb", workspace_prefix="std-ebooks"
    )
    cfg = {"standard-ebooks": div}
    assert "std-ebooks:ovr" in brief_list_view._division_heading("standard-ebooks", cfg)
    assert "std-ebooks:ovr" in route_spawn._route_brief(
        route_spawn.RouteSpec("r-1", "Check", "", tmp_path, "claude"), div
    )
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
    opts = Opts(str(tmp_path), "Check effort", kind="codex", effort=effort)
    ctx = quota_select.SelectContext("build", explicit_kind="codex", effort=effort)
    kind, flags, _fb = dw.worker_host(opts, ctx)
    assert (kind, flags[flags.index("-c") : flags.index("-c") + 2]) == (
        "codex",
        ("-c", expected),
    )


def test_chat_cli_accepts_model_and_overrides_active_quota_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import chat_cli, quota_select

    ovr = ("agy", ("--model", "gemini-4-neon-high"))
    monkeypatch.setattr(quota_select, "active_override", lambda _r, **_kw: ovr)
    calls: list[list[str]] = []
    herdr = fake_herdr(calls)
    cases = (
        (
            "neon-chat",
            ["--kind", "agy", "--model", "gemini-4-neon-low"],
            "gemini-4-neon-low",
        ),
        ("neon-ovr", ["--model", " gemini-4-neon-low "], "gemini-4-neon-low"),
        ("neon-blank", ["--model", "   "], "gemini-4-neon-high"),
    )
    for topic, extra, want in cases:
        args = cli._parser().parse_args(["chat", topic, *extra, "--no-focus"])
        assert chat_cli.cmd_args(args, cli_parallel.perm_spec, herdr) == 0
        start = [c for c in calls if c[:2] == ["agent", "start"]][-1]
        got = (start[start.index("--kind") + 1], start[start.index("--model") + 1])
        assert (got, start.count("--model")) == (("agy", want), 1)
