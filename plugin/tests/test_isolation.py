"""Tests for PreToolUse isolation across oversee, <short>:ovr, subagents, and ao workers."""

from __future__ import annotations

import shlex
import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import hook, isolation, paths, prompts
from agent_ops.declare import parse_short
from agent_ops.isolation import PreToolCall
from agent_ops.runs import create_run, load_session, locked_run

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "projects-config"))
    paths.config_file().parent.mkdir(parents=True)
    _ = paths.config_file().write_text('[paths]\nprojects_root = "/srv/projects"\n')


def test_interactive_session_is_never_blocked() -> None:
    call = PreToolCall(
        cwd="/srv/projects/agent-practice-ops",
        is_shell=True,
        command="git commit -m 'ok'",
        writes=("src/a.py",),
        tool_input={"file_path": "/srv/projects/agent-practice-ops/src/a.py"},
    )
    assert isolation.pre_tool_reason({}, call) == ""


def leader_tool(tmp_path: Path, env: dict[str, str], tool: str, **inputs: str) -> str:
    payload: dict[str, object] = {"session_id": "leader", "cwd": str(tmp_path)}
    payload.update(tool_name=tool, tool_input=inputs)
    return hook.handle("claude", "PreToolUse", payload, environ=env, now=2)


@pytest.mark.parametrize("division", ["", "agent-practice"])
def test_leader_monitor_does_not_create_run(tmp_path: Path, division: str) -> None:
    env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": division}
    assert leader_tool(tmp_path, env, "Monitor", command="sleep 1") == ""
    assert not (paths.state_dir() / "runs").exists()


@pytest.mark.parametrize("status", ["running", "paused", "wrapping-up"])
def test_bound_leader_can_write_only_its_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    run = parse_short("8h route", 1)
    run.units_repo = str(tmp_path)
    run.status = status
    create_run(run)
    paths.config_file().parent.mkdir(parents=True, exist_ok=True)
    paths.config_file().write_text('[divisions.agent-practice]\nshort = "ap"\n')
    env = {
        "AGENT_RUNS_MODE": "route",
        "AGENT_OPS_DIVISION": "agent-practice",
        "AGENT_RUNS_RUN_ID": run.id,
    }
    for name, allowed in (("handoff-ovr-ap.md", True), ("handoff-ovr-hdr.md", False)):
        path = paths.state_dir() / "prompts" / name
        assert (
            leader_tool(tmp_path, env, "Write", file_path=str(path)) == ""
        ) is allowed
        command = f"cat > {shlex.quote(str(path))} <<'HANDOFF'\n# Handoff\nHANDOFF\n"
        assert (leader_tool(tmp_path, env, "Bash", command=command) == "") is allowed


def test_oversee_rotation_uses_a_standalone_handoff_write(tmp_path: Path) -> None:
    env = {"AGENT_RUNS_MODE": "route"}
    handoff = prompts.handoff_path("oversee")
    nudge = prompts.handoff_nudge_text("oversee")
    heredoc = f"cat > {shlex.quote(str(handoff))} <<'HANDOFF'"
    command = f"{heredoc}\n# Rotation handoff\nHANDOFF\n"

    assert f"`{heredoc}`" in nudge
    assert "Run any verification in a separate tool call." in nudge
    assert leader_tool(tmp_path, env, "Write", file_path=str(handoff)) == ""
    assert leader_tool(tmp_path, env, "Bash", command=command) == ""
    assert "mutating" in leader_tool(
        tmp_path, env, "Bash", command=f"{command}test -s '{handoff}'"
    )
    assert "mutating" in leader_tool(
        tmp_path, env, "Bash", command=command.replace(str(handoff), "README.md")
    )


def test_ended_run_releases_leader_without_owner_prompt(tmp_path: Path) -> None:
    run = parse_short("8h route", 1)
    create_run(run)
    env = {"AGENT_RUNS_MODE": "route", "AGENT_RUNS_RUN_ID": run.id}
    assert leader_tool(tmp_path, env, "Bash", command="agent-ops list") == ""
    with locked_run(run.id) as saved:
        assert saved is not None
        saved.status = "ended"
    assert leader_tool(tmp_path, env, "Bash", command="agent-ops list") == ""
    session = load_session("leader")
    assert session is not None
    assert session.run_id is None


@pytest.mark.parametrize(
    "env",
    [
        {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": ""},
        {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"},
        {"AGENT_OPS_DISPATCH_ID": "d-1", "AGENT_OPS_MODE": "build"},
        {"AGENT_OPS_DISPATCH_ID": "d-1", "AGENT_OPS_MODE": "review"},
        {"AGENT_OPS_DISPATCH_ID": "d-1", "AGENT_OPS_MODE": "investigate"},
    ],
)
def test_sprawl_check_requires_no_update_in_main_checkout(
    tmp_path: Path, env: dict[str, str]
) -> None:
    repo, worktree = tmp_path / "repo with spaces", tmp_path / "worktree"
    _ = subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _ = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "--orphan",
            "-b",
            "worker",
            str(worktree),
        ],
        check=True,
        capture_output=True,
    )
    for cwd, command in (
        (repo, "agent-practice-sprawl check"),
        (repo, "env LC_ALL=C agent-practice-sprawl check"),
        (repo, "command agent-practice-sprawl check"),
        (repo, "time agent-practice-sprawl check"),
        (tmp_path, f'cd "{repo}" && agent-practice-sprawl check'),
        (worktree, f'agent-practice-sprawl check --root="{repo}"'),
        (repo, "agent-practice-sprawl check | cat --no-update"),
    ):
        assert "--no-update" in isolation.pre_tool_reason(
            env, PreToolCall(str(cwd), True, command)
        )
    for cwd, command in (
        (repo, "agent-practice-sprawl check --no-update"),
        (repo, "command -v agent-practice-sprawl"),
        (worktree, "agent-practice-sprawl check"),
        (repo, 'echo "agent-practice-sprawl check"'),
    ):
        assert (
            isolation.pre_tool_reason(env, PreToolCall(str(cwd), True, command)) == ""
        )


def test_general_oversee_blocks_repo_reads_and_writes_but_allows_subagent() -> None:
    env = {"AGENT_RUNS_MODE": "route"}
    app = "/srv/projects/scans/src/app.py"
    reason = isolation.pre_tool_reason(
        env, PreToolCall("/srv/projects", tool_input={"file_path": app})
    )
    assert all(tok in reason for tok in ("investigate", "oversee"))
    assert (
        isolation.pre_tool_reason(
            env,
            PreToolCall("/srv/projects", subagent=True, tool_input={"file_path": app}),
        )
        == ""
    )
    sub_write = isolation.pre_tool_reason(
        env, PreToolCall("/srv/projects", subagent=True, writes=(app,))
    )
    assert "subagent" in sub_write


def test_division_leader_allows_docs_and_plans_blocks_source_reads_and_writes() -> None:
    env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}
    base = "/srv/projects/agent-practice-ops"
    doc = PreToolCall(
        "/srv/projects", tool_input={"file_path": f"{base}/docs/README.md"}
    )
    assert isolation.pre_tool_reason(env, doc) == ""
    src = PreToolCall(
        "/srv/projects",
        tool_input={"file_path": f"{base}/plugin/scripts/agent_ops/hook.py"},
    )
    assert "investigate" in isolation.pre_tool_reason(env, src)
    plan = PreToolCall("/srv/projects", writes=(f"{base}/docs/plans/p1.md",))
    assert isolation.pre_tool_reason(env, plan) == ""


def test_chat_session_handoff_write_and_readonly_label(tmp_path: Path) -> None:
    env = {
        "AGENT_OPS_CHAT_SUBJECT": "general-chat",
        "AGENT_OPS_DISPATCH_ID": "d-chat",
        "AGENT_OPS_MODE": "research",
    }
    own = paths.state_dir() / "prompts" / "handoff-chat-general-chat.md"
    other = paths.state_dir() / "prompts" / "handoff-chat-other.md"
    heredoc = f"cat > {shlex.quote(str(own))} <<'HANDOFF'\n# Note\nHANDOFF\n"
    assert leader_tool(tmp_path, env, "Write", file_path=str(own)) == ""
    assert leader_tool(tmp_path, env, "Bash", command=heredoc) == ""
    cmd = 'agent-ops handoff add oversee "Title" "Order"'
    assert leader_tool(tmp_path, env, "Bash", command=cmd) == ""
    denied = leader_tool(tmp_path, env, "Write", file_path=str(other))
    assert "Read-only owner chat session" in denied
    assert "Dispatched" not in denied


def test_dispatched_workers_enforce_repo_boundary_readonly_and_release_blocks() -> None:
    build_env = {
        "AGENT_OPS_DISPATCH_ID": "d-1",
        "AGENT_OPS_MODE": "build",
        "AGENT_OPS_REPO": "/srv/projects/repo-a",
        "AGENT_OPS_SIDECAR": "/srv/projects/repo-a-patches",
    }
    cwd = build_env["AGENT_OPS_REPO"]
    for path in ("src/x.py", "/srv/projects/repo-a-patches/fix.patch"):
        assert (
            isolation.pre_tool_reason(build_env, PreToolCall(cwd, writes=(path,))) == ""
        )
    outside = PreToolCall(cwd, writes=("/srv/projects/repo-b/src/y.py",))
    assert "outside its assigned repo" in isolation.pre_tool_reason(build_env, outside)
    restart = PreToolCall(cwd, is_shell=True, command="pkexec systemctl restart foo")
    assert "pkexec" in isolation.pre_tool_reason(build_env, restart)
    read_only = {**build_env, "AGENT_OPS_MODE": "investigate"}
    redirect = PreToolCall(cwd, is_shell=True, command="echo hi > /tmp/out.txt")
    assert "read-only" in isolation.pre_tool_reason(read_only, redirect)


@pytest.mark.parametrize(
    "command",
    [
        'agent-ops brief add --division ap --title "a -> b" --summary "count > 5 and x >= 2"',
        "agent-ops brief add --division ap --summary 'flow a -> b >> c'",
        r'agent-ops handoff add ap "Fix \"a > b\"" "Update x -> y"',
        r"echo a\>b",
        "python3 - <<'PY'\nprint(5 >= 3)\nPY",
        'python <<-"PY"\n\tprint(5 > 3)\n\tPY',
        "env X=1 python3 -I - <<'PY'\nprint(5 >= 3)\nPY",
        "python3 <<PY\nprint(5 > 3)\nPY",
        "cd repo && uv run ./.venv/bin/python - <<'PY'\nprint(5 >= 3)\nPY",
        'agent-ops brief add --summary "ok" 2>&1 >/dev/null',
    ],
)
def test_quoted_gt_does_not_trigger_mutating_shell(command: str) -> None:
    inv_env = {"AGENT_OPS_DISPATCH_ID": "d-2", "AGENT_OPS_MODE": "investigate"}
    route_env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}
    call = PreToolCall(cwd="/srv/projects/repo-a", is_shell=True, command=command)
    assert isolation.pre_tool_reason(inv_env, call) == ""
    assert isolation.pre_tool_reason(route_env, call) == ""


@pytest.mark.parametrize(
    "command",
    [
        'echo "a -> b" > /tmp/out.txt',
        "echo 'a -> b' >> /tmp/out.txt",
        'echo "safe > text" && git commit -m "bad"',
        'sed -i "s/a/b/" file.txt',
        "python3 - <<'PY'\nprint(5 > 3)\nPY\necho hi > output",
        "python3 - > output <<'PY'\nprint(5 >= 3)\nPY",
        "echo hi > output && python3 - <<'PY'\nprint(5 > 3)\nPY",
        "bash <<'SH'\necho hi > output\nSH",
    ],
)
def test_unquoted_redirect_or_mutation_still_blocked(command: str) -> None:
    inv_env = {"AGENT_OPS_DISPATCH_ID": "d-2", "AGENT_OPS_MODE": "investigate"}
    route_env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}
    call = PreToolCall(cwd="/srv/projects/repo-a", is_shell=True, command=command)
    assert "read-only" in isolation.pre_tool_reason(inv_env, call)
    assert "mutating" in isolation.pre_tool_reason(route_env, call)


@pytest.mark.parametrize("division", ["", "agent-practice"])
def test_leader_scratch_write_denial_names_target(division: str) -> None:
    env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": division}
    target = "/tmp/session/scratchpad/poll.py"
    reason = isolation.pre_tool_reason(env, PreToolCall("/tmp", writes=(target,)))
    assert target in reason
    assert "may not write" in reason
    assert "product code" not in reason
