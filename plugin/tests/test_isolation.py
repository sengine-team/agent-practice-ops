"""Tests for PreToolUse isolation across oversee, ovr:<short>, subagents, and ao workers."""

from __future__ import annotations

from agent_ops import isolation


def test_interactive_session_is_never_blocked() -> None:
    assert (
        isolation.pre_tool_reason(
            {},
            cwd="/mnt/work/projects/agent-practice-ops",
            is_shell=True,
            command="git commit -m 'ok'",
            subagent=False,
            writes=("src/a.py",),
            tool_input={"file_path": "/mnt/work/projects/agent-practice-ops/src/a.py"},
        )
        == ""
    )


def test_general_oversee_blocks_repo_reads_and_writes_but_allows_handoff_and_subagent() -> (
    None
):
    env = {"AGENT_RUNS_MODE": "route"}
    # Parent oversee cannot read repo code directly
    reason = isolation.pre_tool_reason(
        env,
        cwd="/mnt/work/projects",
        is_shell=False,
        command="",
        subagent=False,
        writes=(),
        tool_input={"file_path": "/mnt/work/projects/pdomain/src/app.py"},
    )
    assert "investigate" in reason
    assert "oversee" in reason

    # Parent oversee can write its own handoff file
    assert (
        isolation.pre_tool_reason(
            env,
            cwd="/mnt/work/projects",
            is_shell=False,
            command="",
            subagent=False,
            writes=("/home/ntw/.local/state/agent-ops/prompts/handoff-oversee.md",),
            tool_input={},
        )
        == ""
    )

    # Read-only research subagent of oversee CAN read repo code, CANNOT write
    assert (
        isolation.pre_tool_reason(
            env,
            cwd="/mnt/work/projects",
            is_shell=False,
            command="",
            subagent=True,
            writes=(),
            tool_input={"file_path": "/mnt/work/projects/pdomain/src/app.py"},
        )
        == ""
    )
    sub_write = isolation.pre_tool_reason(
        env,
        cwd="/mnt/work/projects",
        is_shell=False,
        command="",
        subagent=True,
        writes=("/mnt/work/projects/pdomain/src/app.py",),
        tool_input={},
    )
    assert "subagent" in sub_write


def test_division_leader_allows_docs_and_plans_blocks_source_reads_and_writes() -> None:
    env = {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"}
    assert (
        isolation.pre_tool_reason(
            env,
            cwd="/mnt/work/projects",
            is_shell=False,
            command="",
            subagent=False,
            writes=(),
            tool_input={
                "file_path": "/mnt/work/projects/agent-practice-ops/docs/README.md"
            },
        )
        == ""
    )
    src_read = isolation.pre_tool_reason(
        env,
        cwd="/mnt/work/projects",
        is_shell=False,
        command="",
        subagent=False,
        writes=(),
        tool_input={
            "file_path": "/mnt/work/projects/agent-practice-ops/plugin/scripts/agent_ops/hook.py"
        },
    )
    assert "investigate" in src_read

    assert (
        isolation.pre_tool_reason(
            env,
            cwd="/mnt/work/projects",
            is_shell=False,
            command="",
            subagent=False,
            writes=("/mnt/work/projects/agent-practice-ops/docs/plans/p1.md",),
            tool_input={},
        )
        == ""
    )


def test_dispatched_workers_enforce_repo_boundary_readonly_and_release_blocks() -> None:
    # Build worker cannot write to a sibling repo
    build_env = {
        "AGENT_OPS_DISPATCH_ID": "d-1",
        "AGENT_OPS_MODE": "build",
        "AGENT_OPS_REPO": "/mnt/work/projects/repo-a",
        "AGENT_OPS_SIDECAR": "/mnt/work/projects/repo-a-patches",
    }
    assert (
        isolation.pre_tool_reason(
            build_env,
            cwd="/mnt/work/projects/repo-a",
            is_shell=False,
            command="",
            subagent=False,
            writes=("/mnt/work/projects/repo-a/src/x.py",),
            tool_input={},
        )
        == ""
    )
    assert (
        isolation.pre_tool_reason(
            build_env,
            cwd="/mnt/work/projects/repo-a",
            is_shell=False,
            command="",
            subagent=False,
            writes=("/mnt/work/projects/repo-a-patches/fix.patch",),
            tool_input={},
        )
        == ""
    )
    cross = isolation.pre_tool_reason(
        build_env,
        cwd="/mnt/work/projects/repo-a",
        is_shell=False,
        command="",
        subagent=False,
        writes=("/mnt/work/projects/repo-b/src/y.py",),
        tool_input={},
    )
    assert "outside its assigned repo" in cross

    # Release / pkexec blocked for all dispatched workers
    rel = isolation.pre_tool_reason(
        build_env,
        cwd="/mnt/work/projects/repo-a",
        is_shell=True,
        command="pkexec systemctl restart foo",
        subagent=False,
        writes=(),
        tool_input={},
    )
    assert "pkexec" in rel

    # Investigate worker blocks redirects and sed -i
    inv_env = {"AGENT_OPS_DISPATCH_ID": "d-2", "AGENT_OPS_MODE": "investigate"}
    redir = isolation.pre_tool_reason(
        inv_env,
        cwd="/mnt/work/projects/repo-a",
        is_shell=True,
        command="echo hi > /tmp/out.txt",
        subagent=False,
        writes=(),
        tool_input={},
    )
    assert "read-only" in redir
