"""Tests for PreToolUse isolation across oversee, <short>:ovr, subagents, and ao workers."""

from __future__ import annotations

import pytest
from agent_ops import isolation
from agent_ops.isolation import PreToolCall


def test_interactive_session_is_never_blocked() -> None:
    call = PreToolCall(
        cwd="/mnt/work/projects/agent-practice-ops",
        is_shell=True,
        command="git commit -m 'ok'",
        writes=("src/a.py",),
        tool_input={"file_path": "/mnt/work/projects/agent-practice-ops/src/a.py"},
    )
    assert isolation.pre_tool_reason({}, call) == ""


def test_general_oversee_blocks_repo_reads_and_writes_but_allows_handoff_and_subagent() -> (
    None
):
    env = {"AGENT_RUNS_MODE": "route"}
    reason = isolation.pre_tool_reason(
        env,
        PreToolCall(
            cwd="/mnt/work/projects",
            tool_input={"file_path": "/mnt/work/projects/pdomain/src/app.py"},
        ),
    )
    assert "investigate" in reason
    assert "oversee" in reason

    assert (
        isolation.pre_tool_reason(
            env,
            PreToolCall(
                cwd="/mnt/work/projects",
                writes=("/home/ntw/.local/state/agent-ops/prompts/handoff-oversee.md",),
            ),
        )
        == ""
    )

    assert (
        isolation.pre_tool_reason(
            env,
            PreToolCall(
                cwd="/mnt/work/projects",
                subagent=True,
                tool_input={"file_path": "/mnt/work/projects/pdomain/src/app.py"},
            ),
        )
        == ""
    )
    sub_write = isolation.pre_tool_reason(
        env,
        PreToolCall(
            cwd="/mnt/work/projects",
            subagent=True,
            writes=("/mnt/work/projects/pdomain/src/app.py",),
        ),
    )
    assert "subagent" in sub_write


def test_division_leader_allows_docs_and_plans_blocks_source_reads_and_writes() -> None:
    env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}
    assert (
        isolation.pre_tool_reason(
            env,
            PreToolCall(
                cwd="/mnt/work/projects",
                tool_input={
                    "file_path": "/mnt/work/projects/agent-practice-ops/docs/README.md"
                },
            ),
        )
        == ""
    )
    src_read = isolation.pre_tool_reason(
        env,
        PreToolCall(
            cwd="/mnt/work/projects",
            tool_input={
                "file_path": "/mnt/work/projects/agent-practice-ops/plugin/scripts/agent_ops/hook.py"
            },
        ),
    )
    assert "investigate" in src_read

    assert (
        isolation.pre_tool_reason(
            env,
            PreToolCall(
                cwd="/mnt/work/projects",
                writes=("/mnt/work/projects/agent-practice-ops/docs/plans/p1.md",),
            ),
        )
        == ""
    )


def test_dispatched_workers_enforce_repo_boundary_readonly_and_release_blocks() -> None:
    build_env = {
        "AGENT_OPS_DISPATCH_ID": "d-1",
        "AGENT_OPS_MODE": "build",
        "AGENT_OPS_REPO": "/mnt/work/projects/repo-a",
        "AGENT_OPS_SIDECAR": "/mnt/work/projects/repo-a-patches",
    }
    assert (
        isolation.pre_tool_reason(
            build_env,
            PreToolCall(
                cwd="/mnt/work/projects/repo-a",
                writes=("/mnt/work/projects/repo-a/src/x.py",),
            ),
        )
        == ""
    )
    assert (
        isolation.pre_tool_reason(
            build_env,
            PreToolCall(
                cwd="/mnt/work/projects/repo-a",
                writes=("/mnt/work/projects/repo-a-patches/fix.patch",),
            ),
        )
        == ""
    )
    cross = isolation.pre_tool_reason(
        build_env,
        PreToolCall(
            cwd="/mnt/work/projects/repo-a",
            writes=("/mnt/work/projects/repo-b/src/y.py",),
        ),
    )
    assert "outside its assigned repo" in cross

    rel = isolation.pre_tool_reason(
        build_env,
        PreToolCall(
            cwd="/mnt/work/projects/repo-a",
            is_shell=True,
            command="pkexec systemctl restart foo",
        ),
    )
    assert "pkexec" in rel

    inv_env = {"AGENT_OPS_DISPATCH_ID": "d-2", "AGENT_OPS_MODE": "investigate"}
    redir = isolation.pre_tool_reason(
        inv_env,
        PreToolCall(
            cwd="/mnt/work/projects/repo-a",
            is_shell=True,
            command="echo hi > /tmp/out.txt",
        ),
    )
    assert "read-only" in redir


@pytest.mark.parametrize(
    "command",
    [
        'agent-ops brief add --division ap --title "a -> b" --summary "count > 5 and x >= 2"',
        "agent-ops brief add --division ap --summary 'flow a -> b >> c'",
        r'agent-ops handoff add ap "Fix \"a > b\"" "Update x -> y"',
        r"echo a\>b",
        'agent-ops brief add --summary "ok" 2>&1 >/dev/null',
    ],
)
def test_quoted_gt_does_not_trigger_mutating_shell(command: str) -> None:
    inv_env = {"AGENT_OPS_DISPATCH_ID": "d-2", "AGENT_OPS_MODE": "investigate"}
    route_env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}
    call = PreToolCall(cwd="/mnt/work/projects/repo-a", is_shell=True, command=command)
    assert isolation.pre_tool_reason(inv_env, call) == ""
    assert isolation.pre_tool_reason(route_env, call) == ""


@pytest.mark.parametrize(
    "command",
    [
        'echo "a -> b" > /tmp/out.txt',
        "echo 'a -> b' >> /tmp/out.txt",
        'echo "safe > text" && git commit -m "bad"',
        'sed -i "s/a/b/" file.txt',
    ],
)
def test_unquoted_redirect_or_mutation_still_blocked(command: str) -> None:
    inv_env = {"AGENT_OPS_DISPATCH_ID": "d-2", "AGENT_OPS_MODE": "investigate"}
    route_env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}
    call = PreToolCall(cwd="/mnt/work/projects/repo-a", is_shell=True, command=command)
    assert "read-only" in isolation.pre_tool_reason(inv_env, call)
    assert "mutating" in isolation.pre_tool_reason(route_env, call)
