"""Tests for session-bound mode gates, bounded route Stop, and consult/block ops."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from _decision_helpers import OWNER_GATE_ARGS, Herdr
from agent_ops import (
    claims,
    cli,
    decision_parser,
    decision_records,
    decisions_cli,
    divisions,
    hook,
    ledger,
    mode_gate,
    runs,
    unit_rows,
    units,
)
from agent_ops.commands import TIMED_OUT, CommandResult, Runner
from agent_ops.decide import Decision
from agent_ops.declare import Run
from agent_ops.hosts import HookInput
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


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


def _make_run(repo: Path, run_id: str, **extra: object) -> Run:
    run = Run(
        id=run_id,
        goal="test",
        hours=2.0,
        deadline=5000.0,
        created=100.0,
        max_agents=20,
        report=str(repo / "report.md"),
        units_repo=str(repo),
    )
    for k, v in extra.items():
        setattr(run, k, v)
    runs.create_run(run)
    return run


def _call(
    name: str,
    cwd: Path,
    *,
    tool: str = "",
    file_path: str = "",
    command: str = "",
    stop_hook_active: bool = False,
) -> HookInput:
    tool_input: dict[str, object] = {}
    if file_path:
        tool_input["file_path"] = file_path
    if command:
        tool_input["command"] = command
    return HookInput(
        host="claude",
        name=name,
        session_id="sess-1",
        cwd=str(cwd),
        turn="",
        agent_id="",
        tool=tool,
        tool_input=tool_input,
        response={},
        command=command,
        output="",
        failed=None,
        prompt=None,
        subagent=False,
        child_session="",
        cron_prompts=None,
        stop_reason="",
        stop_hook_active=stop_hook_active,
    )


def test_effective_mode_derives_from_recorded_state_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run = _make_run(repo, "r-20261206-0100-aaaa", mode_sessions={"route": "sess-r"})
    sess = runs.SessionState()
    assert mode_gate.effective_mode("sess-unknown", sess, run) is None
    assert mode_gate.effective_mode("sess-r", sess, run) == "route"
    sess.mode = "consult"
    assert mode_gate.effective_mode("sess-r", sess, run) == "consult"
    unit = unit_rows.Unit("u1", "T", [], [], True, ["true"], mode="research")
    assert mode_gate.effective_mode("sess-r", sess, run, unit) == "research"
    sess.mode = "invalid-mode"
    assert mode_gate.effective_mode("sess-unknown", sess, run) is None


def test_mode_pre_reply_enforces_write_and_git_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run = _make_run(repo, "r-20261206-0101-bbbb")

    # Read-only modes deny repo writes and git commit/push, allow report.md.
    for ro in ("research", "consult", "review"):
        assert mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Write", file_path="src/a.py"), ro, run
        )
        assert (
            mode_gate.mode_pre_reply(
                _call("PreToolUse", repo, tool="Write", file_path="report.md"), ro, run
            )
            == ""
        )
        assert mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Bash", command="git commit -m x"), ro, run
        )
        assert mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Bash", command="git push"), ro, run
        )

    # route allows docs/plans/ and docs/overnight/, denies code and docs/adr/.
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Write", file_path="docs/plans/p.md"),
            "route",
            run,
        )
        == ""
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="src/app.py"), "route", run
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="docs/adr/0001.md"),
        "route",
        run,
    )
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Bash", command="git push"), "route", run
        )
        == ""
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Bash", command="gh release create v1.0"),
        "route",
        run,
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Bash", command="git push --tags"),
        "route",
        run,
    )

    # plan allows docs/ and .superpowers/, denies code and docs/adr/.
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Write", file_path="docs/spec.md"),
            "plan",
            run,
        )
        == ""
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="src/app.py"), "plan", run
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="docs/adr/0001.md"),
        "plan",
        run,
    )
    # Non-PreToolUse, mode=None, and mode=build (even on git push) pass through.
    assert (
        mode_gate.mode_pre_reply(
            _call("PostToolUse", repo, tool="Write", file_path="src/a.py"),
            "research",
            run,
        )
        == ""
    )
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Write", file_path="src/a.py"), None, run
        )
        == ""
    )
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Bash", command="git push"), "build", run
        )
        == ""
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Bash", command="npm publish"), "build", run
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Bash", command="git push --force"),
        "build",
        run,
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Bash", command="sudo rm -rf /tmp/x"),
        "build",
        run,
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Bash", command="rm -rf ~"),
        "build",
        run,
    )
    repos_only = _make_run(
        repo, "r-20261206-0101-bbbc", units_repo=None, repos=[str(repo)]
    )
    assert mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="src/app.py"),
        "route",
        repos_only,
    )
    no_repo = _make_run(repo, "r-20261206-0101-bbbd", units_repo=None, report="")
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Write", file_path="src/a.py"),
            "research",
            no_repo,
        )
        == ""
    )
    deny_msg = mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="src/app.py"), "route", run
    )
    assert "may not write `src/app.py`" in deny_msg


def test_route_stop_reply_blocks_with_command_and_honors_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0102-cccc"
    run = _make_run(repo, run_id, mode_sessions={"route": "sess-route"})
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skel | unassigned | - | yes | `true` |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    sess = runs.SessionState(mode="route")

    # Bound via run.mode_sessions (empty sess.mode) also blocks on Stop.
    sess_from_run = runs.SessionState()
    reply = mode_gate.route_stop_reply(
        _call("Stop", repo), "sess-route", sess_from_run, run, 200.0
    )
    assert "agent-ops spawn skel" in reply
    assert sess_from_run.route_stop_blocks == 1

    # Escape 4: draining, non-running, deadline reached, or held plan allow Stop.
    sess = runs.SessionState(mode="route")
    assert (
        mode_gate.route_stop_reply(
            _call("Stop", repo), "sess-route", sess, run, run.deadline
        )
        == ""
    )
    run.draining_since = 150.0
    assert (
        mode_gate.route_stop_reply(_call("Stop", repo), "sess-route", sess, run, 200.0)
        == ""
    )
    run.draining_since = None
    run.status = "paused"
    assert (
        mode_gate.route_stop_reply(_call("Stop", repo), "sess-route", sess, run, 200.0)
        == ""
    )
    run.status = "running"

    # Blocks once and names concrete runnable command.
    reply = mode_gate.route_stop_reply(
        _call("Stop", repo), "sess-route", sess, run, 200.0
    )
    assert "agent-ops spawn skel" in reply
    assert sess.route_stop_blocks == 1

    # Escape 1: stop_hook_active=True allows exit.
    assert (
        mode_gate.route_stop_reply(
            _call("Stop", repo, stop_hook_active=True), "sess-route", sess, run, 210.0
        )
        == ""
    )

    # Escape 2: cap reached (ROUTE_STOP_BLOCKS = 2).
    assert mode_gate.route_stop_reply(
        _call("Stop", repo), "sess-route", sess, run, 220.0
    )
    assert (
        mode_gate.route_stop_reply(_call("Stop", repo), "sess-route", sess, run, 230.0)
        == ""
    )

    # Escape 3: live claim in flight allows route to yield.
    sess.route_stop_blocks = 0
    wt = tmp_path / "wt-skel"
    _git(repo, "worktree", "add", "-b", "run/skel", str(wt))
    got = claims.claim(
        repo,
        run_id,
        "skel",
        "sess-w",
        str(wt),
        "run/skel",
        240.0,
        base=_git(repo, "rev-parse", "HEAD"),
        merged=frozenset(),
    )
    assert isinstance(got, claims.Claim)
    assert (
        mode_gate.route_stop_reply(_call("Stop", repo), "sess-route", sess, run, 250.0)
        == ""
    )

    # Escape 5: held plan (modified after approval) allows Stop.
    _ = claims.release(repo, run_id, "skel", "sess-w", 255.0)
    plan.write_text(plan.read_text() + "\n# changed\n")
    assert (
        mode_gate.route_stop_reply(_call("Stop", repo), "sess-route", sess, run, 260.0)
        == ""
    )


def test_consult_record_block_unblock_authority_and_log_stall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run_id = "r-20261206-0103-dddd"
    run = _make_run(repo, run_id, mode_sessions={"consult": "sess-consult"})
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| u1 | U1 | unassigned | - | yes | `true` |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    approval = units.load_approval(run_id)
    assert approval is not None

    # Non-consult session cannot record a consult ruling when consult is bound.
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run_id)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-other")
    assert cli.main(["consult", "record", "u1", "--verdict", "approve"], now=110.0) == 1

    # Bound consult session can approve, then block (latest ruling wins).
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-consult")
    assert cli.main(["consult", "record", "u1", "--verdict", "approve"], now=120.0) == 0
    assert units.consult_satisfied(repo, run_id, "u1", approval.plan_sha)

    assert (
        cli.main(
            ["consult", "record", "u1", "--verdict", "block", "--note", "adr clash"],
            now=130.0,
        )
        == 0
    )
    assert not units.consult_satisfied(repo, run_id, "u1", approval.plan_sha)
    assert units.is_consult_blocked(repo, run_id, "u1")

    # Non-consult session cannot unblock a consult-blocked unit.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-other")
    assert cli.main(["units", "unblock", "u1"], now=140.0) == 1

    # Recorded consult session CAN unblock it.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-consult")
    assert cli.main(["units", "unblock", "u1"], now=150.0) == 0
    assert not units.is_consult_blocked(repo, run_id, "u1")

    # units block CLI works and log_stall bridges stall decisions to ledger.
    assert cli.main(["units", "block", "u1", "--reason", "broken api"], now=160.0) == 0
    hook.log_stall(
        Decision("allow", would=["no-progress"], reason="stuck"), "s1", run, 170.0
    )
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    assert any(
        e.kind == "stall" and e.fields.get("rule") == "no-progress"
        for e in ledger.read(folder)
    )


def test_intake_mode_write_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    repo.mkdir()
    run = _make_run(repo, "r-20261207-0825-1234")
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Write", file_path="docs/intake/01.md"),
            "intake",
            run,
        )
        == ""
    )
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Write", file_path="docs/issues/02.md"),
            "intake",
            run,
        )
        == ""
    )
    assert "may not write" in mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="src/app.py"), "intake", run
    )
    assert "may not write" in mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Write", file_path="docs/adr/0001.md"),
        "intake",
        run,
    )
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Bash", command="git push origin main"),
            "intake",
            run,
        )
        == ""
    )
    assert "release" in mode_gate.mode_pre_reply(
        _call("PreToolUse", repo, tool="Bash", command="git tag v1.0.0"),
        "intake",
        run,
    )
    assert (
        mode_gate.mode_pre_reply(
            _call("PreToolUse", repo, tool="Bash", command="git tag --contains HEAD"),
            "intake",
            run,
        )
        == ""
    )
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-intake")
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    assert cli.main(["mode", "intake"], now=200.0) == 0
    reloaded = runs.load_run(run.id)
    assert reloaded is not None
    assert reloaded.mode_sessions["intake"] == "sess-intake"
    sess = runs.load_session("sess-intake")
    assert sess is not None
    assert sess.mode == "intake"


def test_env_mode_auto_binds_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    run = _make_run(repo, "r-20261207-0930-5678")
    env = {"AGENT_RUNS_RUN_ID": run.id, "AGENT_RUNS_MODE": "route"}
    payload = {
        "session_id": "sess-auto-route",
        "cwd": str(repo),
        "tool_name": "Read",
        "tool_input": {"file_path": str(repo / "README.md")},
    }
    _ = hook.handle("claude", "PreToolUse", payload, environ=env, now=200.0)
    reloaded = runs.load_run(run.id)
    assert reloaded is not None
    assert reloaded.mode_sessions["route"] == "sess-auto-route"
    sess = runs.load_session("sess-auto-route")
    assert sess is not None
    assert sess.mode == "route"
    # Second session cannot hijack an already-bound mode via AGENT_RUNS_MODE.
    payload2 = dict(payload, session_id="sess-hijack")
    _ = hook.handle("claude", "PreToolUse", payload2, environ=env, now=210.0)
    reloaded2 = runs.load_run(run.id)
    assert reloaded2 is not None
    assert reloaded2.mode_sessions["route"] == "sess-auto-route"
    sess2 = runs.load_session("sess-hijack")
    assert sess2 is not None
    assert sess2.mode == ""


@pytest.mark.parametrize(
    ("workspace", "available", "message"),
    [
        ("demo:ovr", True, "needs the label 'oversee' or 'oversee-runs'"),
        ("oversee", False, "Herdr workspace lookup timed out (0.75 s limit)."),
        ("", True, "is no longer current"),
        ("", False, "Herdr inventory unavailable"),
    ],
)
def test_desk_and_dialog_refusals(
    workspace: str,
    available: bool,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host = Herdr()
    if workspace:
        monkeypatch.setenv("HERDR_WORKSPACE_ID", workspace)
        monkeypatch.setenv("AGENT_RUNS_MODE", "route")
    divisions.write_json_list(
        decision_records.path_for_decisions(), [JsonObject(id="q-demo", pane="wA:p1")]
    )

    def runner(program: str, *, seconds: float) -> Runner:
        assert (program, seconds) == ("herdr", 0.75)
        return host.run if available else lambda _: CommandResult(TIMED_OUT)

    monkeypatch.setattr(decisions_cli, "make_runner", runner)
    monkeypatch.setattr(decision_parser, "make_runner", runner)
    args = ["--basis=binding-rule", *OWNER_GATE_ARGS]
    args += [f"--{name}=checked" for name in decision_records.PROVENANCE_FIELDS]
    for command, options in (("qualify", args), ("answer", ["Reply"])):
        assert cli.main(["decisions", command, "q-demo", *options], now=100) == 1
        assert message in capsys.readouterr().err
