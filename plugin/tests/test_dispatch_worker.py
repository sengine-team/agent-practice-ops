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
    ("caller", "mode", "existing", "oversee_scope", "standalone", "expected", "match"),
    [
        ("oversee", "investigate", True, "", False, "", "handoff add ap"),
        ("oversee", "review", False, "", False, "", "ap:ovr"),
        ("oversee", "build", True, "", False, "", "ap:ovr"),
        ("oversee", "investigate", True, "cross-division", False, "oversee:ao", ""),
        ("oversee", "review", False, "triage", False, "oversee:ao", ""),
        ("oversee", "investigate", True, "", True, "oversee:ao", ""),
        ("ap:ovr", "investigate", True, "", False, "ap:ao", ""),
        (
            "ap:ovr",
            "investigate",
            True,
            "triage",
            False,
            "",
            "only valid from General Staff",
        ),
        (
            "oversee",
            "build",
            True,
            "cross-division",
            False,
            "",
            "non-interactive investigate or review",
        ),
    ],
)
def test_dispatch_routes_general_staff_workers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caller: str,
    mode: str,
    existing: bool,
    oversee_scope: str,
    standalone: bool,
    expected: str,
    match: str,
) -> None:
    from agent_ops import divisions

    div = divisions.Division(
        "agent-practice", short="ap", repos=(tmp_path,), standalone=standalone
    )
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
        str(tmp_path),
        "Review docs",
        dw.parse_mode(mode),
        "claude",
        scope=scope,
        oversee_scope=oversee_scope,
    )
    env = {"AGENT_RUNS_MODE": "route", "HERDR_WORKSPACE_ID": caller}
    if caller != "oversee":
        env["AGENT_RUNS_DIVISION"] = "agent-practice"
    if not expected:
        with pytest.raises(ValueError, match=match):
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


def test_oversee_boundary_guardrail_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from agent_ops import divisions

    div = divisions.Division("agent-practice", short="ap", repos=(tmp_path,))
    monkeypatch.setattr(divisions, "load_divisions", lambda: {"agent-practice": div})
    ws = [{"workspace_id": "oversee", "label": "oversee"}]

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["workspace", "list"]:
            return CommandResult(0, json.dumps({"result": {"workspaces": ws}}))
        return fake_herdr([])(args)

    env = {"AGENT_RUNS_MODE": "route", "HERDR_WORKSPACE_ID": "oversee"}
    # Fail closed when HERDR_WORKSPACE_ID is unset in route mode
    with pytest.raises(ValueError, match="HERDR_WORKSPACE_ID is unset"):
        _ = dw.dispatch_worker(
            Opts(str(tmp_path), "Check logs", "investigate", "claude"),
            runner=herdr,
            environ={"AGENT_RUNS_MODE": "route"},
        )
    # Dry-run enforces boundary
    with pytest.raises(ValueError, match="handoff add ap"):
        _ = dw.dispatch_worker(
            Opts(str(tmp_path), "Check logs", "investigate", "claude", dry_run=True),
            runner=herdr,
            environ=env,
        )
    # approval-evidence requires decision/brief ID
    with pytest.raises(ValueError, match="decision or brief ID"):
        _ = dw.dispatch_worker(
            Opts(
                str(tmp_path),
                "Check logs",
                "investigate",
                "claude",
                oversee_scope="approval-evidence",
            ),
            runner=herdr,
            environ=env,
        )
    # Interactive with oversee_scope is refused
    with pytest.raises(ValueError, match="non-interactive"):
        _ = dw.dispatch_worker(
            Opts(
                str(tmp_path),
                "Check b-20261214-1104-27c2",
                "investigate",
                "claude",
                interactive=True,
                oversee_scope="approval-evidence",
            ),
            runner=herdr,
            environ=env,
        )
    # approval-evidence with brief ID passes dry-run
    ok = dw.dispatch_worker(
        Opts(
            str(tmp_path),
            "Verify b-20261214-1104-27c2",
            "investigate",
            "claude",
            dry_run=True,
            oversee_scope="approval-evidence",
        ),
        runner=herdr,
        environ=env,
    )
    assert ok.error == ""
    # CLI flag + task prefix persistence
    parser = argparse.ArgumentParser()
    dispatch_cli.configure_dispatch_parser(parser, ("claude", "codex"))
    parsed = parser.parse_args(
        [
            str(tmp_path),
            "Verify q-1234",
            "--mode",
            "investigate",
            "--oversee-scope",
            "approval-evidence",
        ]
    )
    opts = dw.options_from_args(parsed, lambda *_a: "default")
    assert opts.oversee_scope == "approval-evidence"
    assert opts.task == "[oversee-scope: approval-evidence] Verify q-1234"


def test_supersession_refuses_duplicates_and_holds_interrupted_replacement(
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
            Opts(str(repo), task, mode="garden", supersedes=(old,)),
            runner=fake_herdr([]),
        )
    assert failed.error == "agent start failed"
    [interrupted] = merge_holds.load_holds()
    assert interrupted.key == old
    assert interrupted.detail.startswith("retirement_tip=")
    assert interrupted.released is None
    opts = Opts(str(repo), task, supersedes=(old,), scope="existing-module-fix")
    _ = dw.dispatch_worker(opts, runner=fake_herdr([]))
    assert [hold.key for hold in merge_holds.load_holds()] == [old, old]


def test_repeated_supersedes_requires_every_overlap(tmp_path: Path) -> None:
    repo, task = init_repo(tmp_path), "Fix b-20261214-0400-abcd"
    olds = ("d-first", "d-second", "d-third")
    for old in olds:
        _record_dispatch(repo, old, machine="local", task=task)
        assert dispatch_worktree.prepare_build_worktree(repo, old, "", f"worker-{old}")
    opts = Opts(str(repo), task, scope="existing-module-fix")
    for incomplete in ((), olds[:2], (*olds, "d-unknown")):
        assert dw.duplicate_error(
            replace(opts, supersedes=incomplete), repo
        ).startswith("Overlapping dispatch: d-first, d-second, d-third")
    args = ["dispatch", str(repo), task, "--scope", "existing-module-fix"]
    for old in reversed(olds):
        args.extend(("--supersedes", old))
    parsed = dw.options_from_args(
        cli._parser().parse_args(args), cli_parallel.perm_spec
    )
    result = dw.dispatch_worker(parsed, runner=fake_herdr([]))
    assert result.error == ""
    assert {hold.key for hold in merge_holds.load_holds()} == set(olds)


def test_legacy_prompt_bounds_a_commit_abbreviation() -> None:
    _ = prompts.write_prompt(
        "dispatch-d-old", "Dispatched `x`. Task: abc1234. Work in isolated worktree x."
    )
    assert prompts.dispatch_task("d-old", None) == "abc1234"


@pytest.mark.parametrize("old_task", [None, "Push b-20261220-0113-9e74"])
@pytest.mark.parametrize("machine", ["local", "laptop"])
def test_never_launched_record_does_not_block_dispatch(
    tmp_path: Path, old_task: str | None, machine: str
) -> None:
    repo = init_repo(tmp_path)
    _record_dispatch(
        repo,
        "d-20261219-1536-b58d",
        mode="release",
        task=old_task,
        machine=machine,
        agent="",
        agent_kind="",
        pane="",
    )
    opts = Opts(
        str(repo),
        "Fix b-20261220-0113-9e74",
        machine="local",
        dry_run=True,
        scope="existing-module-fix",
    )
    result = dw.dispatch_worker(opts, runner=fake_herdr([]))
    if machine == "local":
        assert result.error == ""
    else:
        assert "Cannot verify dispatch d-20261219-1536-b58d" in result.error


@pytest.mark.parametrize("binding", ["", "pane", "prompt", "worktree", "offload"])
def test_dispatch_archive_requires_unbound_local_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], binding: str
) -> None:
    from agent_ops import briefs, offload_return

    repo, ident = init_repo(tmp_path), "d-20261219-1536-b58d"
    source = _record_dispatch(
        repo,
        ident,
        dispatch_id=ident,
        division="agent-practice",
        mode="release",
        machine="local",
        agent="",
        agent_kind="",
        pane="p-old" if binding == "pane" else "",
    )
    if binding == "prompt":
        _ = prompts.write_prompt(f"dispatch-{ident}", "Recorded prompt")
    if binding == "worktree":
        assert dispatch_worktree.prepare_build_worktree(repo, ident, "", "ao-worker")
    if binding == "offload":
        offload_return.remember(
            offload_return.RemoteDispatch(
                ident, "", str(repo), "release", "laptop", "ssh", "p"
            )
        )
    record = source.read_bytes()
    evidence = "Launch transcript ends before pane creation"
    status = cli.main(["dispatch-archive", ident, "--evidence", evidence])
    archive = paths.state_dir() / "dispatch-archive" / source.name
    filed = briefs.list_briefs("agent-practice")
    if binding:
        assert status == 1
        assert source.read_bytes() == record
        assert not archive.exists()
        assert not filed
    else:
        assert status == 0
        assert not source.exists()
        assert archive.read_bytes() == record
        (brief,) = filed
        assert (brief.run_id, brief.severity) == (ident, "info")
        assert evidence in brief.summary
        assert brief.id in capsys.readouterr().out


def test_dispatch_archive_retry_reuses_evidence(tmp_path: Path) -> None:
    from agent_ops import briefs

    repo, ident = init_repo(tmp_path), "d-20261219-1536-b58d"
    source = _record_dispatch(
        repo,
        ident,
        dispatch_id=ident,
        division="agent-practice",
        machine="local",
        agent="",
        agent_kind="",
        pane="",
    )
    destination = paths.state_dir() / "dispatch-archive"
    destination.touch()
    args = [
        "dispatch-archive",
        ident,
        "--evidence",
        "Launch ended before pane creation",
    ]
    assert cli.main(args) == 1
    assert source.is_file()
    (brief,) = briefs.list_briefs("agent-practice")
    assert "Requested archive destination" in brief.summary

    destination.unlink()
    assert cli.main(args) == 0
    assert (destination / source.name).is_file()
    assert briefs.list_briefs("agent-practice") == [brief]


@pytest.mark.parametrize(
    ("remote_status", "agent_kind", "launching", "expect_ok"),
    [
        ("closed", "agy", False, True),
        (None, "", False, True),
        (None, "failed", False, True),
        ("active", "agy", False, False),
        ("closed", "agy", True, False),
        (None, "agy", False, False),
    ],
)
def test_dispatch_archive_remote_records(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    remote_status: str | None,
    agent_kind: str,
    launching: bool,
    expect_ok: bool,
) -> None:
    from agent_ops import briefs, offload_return

    repo, ident = init_repo(tmp_path), "d-20261226-1842-688f"
    source = _record_dispatch(
        repo,
        ident,
        dispatch_id=ident,
        division="books",
        mode="build",
        machine="remote-a",
        agent="ao-build-demo-64b5",
        agent_kind=agent_kind,
        pane="w4Z:p2",
        launching=launching,
    )
    _ = prompts.write_prompt(f"dispatch-{ident}", "Remote U2 prompt")
    if remote_status is not None:
        offload_return.remember(
            offload_return.RemoteDispatch(
                ident,
                "books",
                str(repo),
                "build",
                "remote-a",
                "remote-a-ssh",
                "/mnt/data/offload/dispatch-d-20261226-1842-688f",
                status=remote_status,
            )
        )
    record = source.read_bytes()
    evidence = "Remote U2 failed in b-20261226-1844-a756 and landed locally at 7db0f54"
    status = cli.main(["dispatch-archive", ident, "--evidence", evidence])
    archive = paths.state_dir() / "dispatch-archive" / source.name
    filed = briefs.list_briefs("books")
    if expect_ok:
        assert status == 0
        assert not source.exists()
        assert archive.read_bytes() == record
        (brief,) = filed
        assert (brief.run_id, brief.severity) == (ident, "info")
        assert evidence in brief.summary
        assert brief.id in capsys.readouterr().out
    else:
        assert status == 1
        assert source.read_bytes() == record
        assert not archive.exists()
        assert not filed


def test_stale_incomplete_record_skips_when_agent_absent_on_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import offload

    repo, ident, task = (
        init_repo(tmp_path),
        "d-20261213-1632-2b39",
        "Fix b-20261214-1040-1a5d",
    )
    _record_dispatch(repo, ident, machine="laptop", agent="ao-push")
    _record_dispatch(
        repo,
        "d-dead-2",
        machine="laptop",
        agent="ao-push",
        task=task,
        agent_kind="claude",
    )
    host = offload.OffloadHost("laptop", "laptop-ssh", herdr_machine="l-laptop")
    monkeypatch.setattr(offload, "load_hosts", lambda *_a, **_k: (host,))
    agents: list[dict[str, str]] = []
    rc, base = [0], fake_herdr([])

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["--machine", "l-laptop", "agent", "list"]:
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
    stray = Path(wt.worktree) / "stray.txt"
    for step in ("wt", "dirty", "rm_wt", "live", "err"):
        if step == "dirty":
            _ = stray.write_text("x\n", encoding="utf-8")
        if step == "rm_wt":
            shutil.rmtree(wt.worktree)
        agents[:] = [{"name": "ao-push"}] if step == "live" else []
        rc[0] = int(step == "err")
        res = dw.dispatch_worker(replace(opts, dry_run=True), runner=herdr)
        assert (
            (not res.error)
            if step in ("wt", "rm_wt")
            else (f"Cannot verify dispatch {ident}" in res.error)
        )
    agents[:], rc[0] = [], 0
    live = dw.dispatch_worker(opts, runner=herdr)
    assert (live.error, ident in live.policy_note) == ("", True)


@pytest.mark.parametrize(
    ("return_status", "agent_status", "has_worktree", "blocked"),
    [
        ("closed", "done", False, False),
        ("closed", "running", False, True),
        ("closed", "", False, True),
        ("closed", "done", True, True),
        ("active", "done", False, True),
    ],
)
def test_overlap_with_closed_remote_dispatch_and_listed_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    return_status: str,
    agent_status: str,
    has_worktree: bool,
    blocked: bool,
) -> None:
    from agent_ops import offload, offload_return

    repo = init_repo(tmp_path)
    ident, task = "d-closed", "Fix b-20261221-0113-2dfc"
    _record_dispatch(
        repo, ident, machine="laptop", agent="ao-old", agent_kind="codex", task=task
    )
    rec = offload_return.RemoteDispatch(
        ident,
        "",
        str(repo),
        "build",
        "laptop",
        "ssh",
        "p",
        "ao-old",
        status=return_status,
    )
    offload_return.remember(rec)
    host = offload.OffloadHost("laptop", "ssh", herdr_machine="l-laptop")
    monkeypatch.setattr(offload, "load_hosts", lambda *_a, **_k: (host,))
    hold = merge_holds.add_hold(merge_holds.new_hold(ident, "keep candidate", "lead"))
    branch = f"dispatch/{ident}"
    if has_worktree:
        wt = dispatch_worktree.prepare_build_worktree(repo, ident, "", "ao-old")
        assert wt is not None
        _ = git(Path(wt.worktree), "commit", "--allow-empty", "-m", "candidate")
    else:
        _ = git(repo, "commit", "--allow-empty", "-m", "candidate")
        _ = git(repo, "branch", branch)
        _ = git(repo, "reset", "--hard", "HEAD^")
    tip = git(repo, "rev-parse", branch)
    calls: list[list[str]] = []
    base = fake_herdr(calls)
    query = ["--machine", "l-laptop", "agent", "list"]

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == query:
            calls.append(list(args))
            row = {"name": "ao-old"}
            if agent_status:
                row["agent_status"] = agent_status
            return CommandResult(0, json.dumps({"result": {"agents": [row]}}), "")
        return base(args)

    opts = Opts(
        str(repo), task, machine="local", dry_run=True, scope="existing-module-fix"
    )
    result = dw.dispatch_worker(opts, runner=herdr)
    if has_worktree or return_status == "active":
        assert f"Overlapping dispatch: {ident}" in result.error
    elif blocked:
        assert f"Cannot verify dispatch {ident}" in result.error
    else:
        assert result.error == ""
        assert ident in result.policy_note
    assert [call for call in calls if call[:1] == ["--machine"]] == (
        [] if has_worktree or return_status == "active" else [query]
    )
    assert offload_return.load() == [rec]
    assert merge_holds.load_holds() == [hold]
    assert git(repo, "rev-parse", branch) == tip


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
            "d-rem", "", str(repo), "build", "laptop", "ssh", "p"
        )
    )
    assert "Cannot verify dispatch d-rem" in err()
    assert dispatch_context.finished({}, replace(wt, status="reaped"), False)
    assert dispatch_context.finished(
        {"mode": "release", "machine": "local"}, None, True
    )
    assert not dispatch_context.finished(
        {"mode": "release", "machine": "laptop"}, None, True
    )


def test_pre_machine_field_record_is_local_and_stale_when_agent_absent(
    tmp_path: Path,
) -> None:
    from agent_ops import offload_return

    repo, task = init_repo(tmp_path), "Fix b-20261220-0113-9e74"
    old = "d-20261212-1229-0ca3"
    _record_dispatch(repo, old, mode="release", agent="ao-old", agent_kind="grok")
    opts = Opts(str(repo), task, machine="local", dry_run=True, scope="docs-only")

    def run(names: list[str]) -> str:
        base = fake_herdr([])

        def runner(args: Sequence[str]) -> CommandResult:
            if list(args) == ["agent", "list"]:
                agents = [{"name": n} for n in names]
                return CommandResult(0, json.dumps({"result": {"agents": agents}}), "")
            return base(args)

        res = dw.dispatch_worker(opts, runner=runner)
        return res.error or res.policy_note

    assert f"ignoring stale dispatch {old}" in run([])
    assert f"Cannot verify dispatch {old}" in run(["ao-old"])
    newer = _record_dispatch(repo, "d-20261212-2031-aaaa", agent="ao-new")
    assert "Cannot verify dispatch d-20261212-2031-aaaa" in run([])
    newer.unlink()
    offload_return.remember(
        offload_return.RemoteDispatch(
            old, "", str(repo), "release", "laptop", "ssh", "p"
        )
    )
    assert f"Cannot verify dispatch {old}" in run([])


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
    opt_in = ["--receipt"] if kind == "codex" else []
    assert cli.main([*argv, "--kind", kind, "--model", "chosen-model", *opt_in]) == 0
    start = next(a for a in calls if a[:2] == ["agent", "start"])
    assert (start[-2:], start[3:5]) == ([flag, "chosen-model"], ["--kind", kind])
    out = capsys.readouterr().out
    assert "chosen-model" in out
    (record,) = (paths.state_dir() / "dispatches").glob("*.json")
    tagged = [line for line in out.splitlines() if line.startswith("dispatch-receipt ")]
    assert tagged == ([f"dispatch-receipt launched {record.stem}"] if opt_in else [])
    event = json.loads(record.read_text())
    assert (event["model"], event["agent_kind"]) == ("chosen-model", kind)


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
        ("--reasoning-effort", "medium", "--model", "grok-4.7"),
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
    from agent_ops import brief_garden_digest, divisions, rotate_policy, route_spawn

    div = divisions.Division("ebooks", short="seb", workspace_prefix="std-ebooks")
    cfg = {"ebooks": div}
    assert "std-ebooks:ovr" in brief_garden_digest.division_heading("ebooks", cfg)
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
        (True, "", "model_reasoning_effort=low"),
        (False, "high", "model_reasoning_effort=high"),
        (False, "", "model_reasoning_effort=low"),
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


def test_declared_writes_share_only_a_verified_base(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    base = git(repo, "rev-parse", "HEAD")
    task = f"Update docs at {base[:10]}"
    old = "d-scoped"
    _record_dispatch(
        repo,
        old,
        machine="local",
        task=task,
        launching=True,
        write_paths=["docs/a.md"],
        base_commit=base,
        plan_units=[["plan.md", "a"]],
        agent="",
        agent_kind="",
        pane="",
    )
    opts = Opts(str(repo), task, scope="docs-only", write_paths=("docs/b.md",))
    assert dw.duplicate_error(opts, repo) == ""
    for conflict in (
        replace(opts, write_paths=()),
        replace(opts, task="Other", write_paths=("docs/a.md",)),
        replace(opts, task="Other", write_paths=("docs/a.md/child",)),
        replace(opts, plan=("plan.md",), unit=("a",)),
    ):
        assert old in dw.duplicate_error(conflict, repo)
    brief = "b-20261214-0400-abcd"
    _record_dispatch(
        repo,
        old,
        machine="local",
        task=brief,
        launching=True,
        write_paths=["docs/a.md"],
    )
    assert old in dw.duplicate_error(replace(opts, task=brief), repo)


def test_declared_writes_reject_path_aliases(tmp_path: Path) -> None:
    opts = Opts(str(tmp_path), "Patch", scope="existing-module-fix")
    (tmp_path / "link").symlink_to(tmp_path)
    for name in ("", ".", "a/../b", "../a", "/tmp/a", "a/*.py", "./a", "link/file"):
        err, _ = dw.validate_build_metadata(
            replace(opts, write_paths=(name,)), tmp_path
        )
        assert "--write-path" in err


def test_landing_requires_both_rename_paths(tmp_path: Path) -> None:
    from _dispatch_helpers import git_runner
    from agent_ops.dispatch_worktree_target import write_scope_error

    repo = init_repo(tmp_path)
    rec = dispatch_worktree.prepare_build_worktree(repo, "d-rename", "ap", "worker")
    wt = Path(rec.worktree)
    _ = git(wt, "mv", "README.md", "guide.md")
    _ = git(wt, "commit", "-m", "rename")
    tip = git(wt, "rev-parse", "HEAD")
    allowed = ("README.md", "guide.md")
    for claim in (allowed[:1], allowed[1:], allowed):
        error = write_scope_error(
            replace(rec, write_paths=claim), "main", tip, git_runner, tmp_path
        )
        assert bool(error) == (claim != allowed)
