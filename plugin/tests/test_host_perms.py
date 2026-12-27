"""Check the role-scoped rules passed to host permission flags."""

from __future__ import annotations

import json
from pathlib import Path

from agent_ops.host_perms import PermSpec, operator_args, permission_args


def test_role_allow_and_deny_rules_for_agy_and_claude() -> None:
    ovr_perm = PermSpec("auto", "oversee", ("custom-tool",), ("docker rmi",))
    oversee_args = permission_args("agy", permissions=ovr_perm)
    perms = json.loads(oversee_args[oversee_args.index("--settings") + 1])[
        "permissions"
    ]
    allow, deny = set(perms["allow"]), set(perms["deny"])
    assert {"command(agent-ops)", "command(custom-tool)"} <= allow
    assert not any(r.startswith("unsandboxed(") for r in allow)
    assert not ({"command(git commit)", "command(git push)"} & allow)
    assert {
        "command(gh release)",
        "command(git push --force)",
        "command(docker rmi)",
        "read_file(~/.ssh/**)",
    } <= deny

    route_claude = permission_args("claude", permissions=PermSpec("auto", "route"))
    allowed = set(route_claude[route_claude.index("--allowedTools") + 1].split(","))
    denied = set(route_claude[route_claude.index("--disallowedTools") + 1].split(","))
    assert "Bash(agent-ops *)" in allowed
    assert not ({"Bash(git commit *)", "Bash(git push *)"} & allowed)
    assert {"Bash(gh release *)", "Bash(git push --tags *)"} <= denied

    build_claude = permission_args("claude", permissions=PermSpec("auto", "build"))
    build_allowed = build_claude[build_claude.index("--allowedTools") + 1]
    for cmd in ("Bash(git commit *)", "Bash(git push *)", "Bash(wait-for-cpu *)"):
        assert cmd in build_allowed

    bypass_agy = permission_args("agy", permissions=PermSpec("bypass", "route"))
    b_perms = json.loads(bypass_agy[bypass_agy.index("--settings") + 1])["permissions"]
    assert {
        "command(agent-ops)",
        "command(just)",
    } <= set(b_perms["allow"])
    assert {"command(gh release)", "command(rm -rf ~)"} <= set(b_perms["deny"])

    agy_operator = operator_args("agy", PermSpec("bypass", "route"))
    assert agy_operator == [
        "--sandbox",
        "--add-dir",
        str(Path.home() / ".local/share/agent-practices"),
        "--add-dir",
        str(Path.home() / ".local/state/agent-ops"),
    ]


def test_grok_bypass_omits_deny_flags_while_auto_and_other_hosts_unchanged() -> None:
    for role in ("build", "route", "oversee", "release"):
        spec = PermSpec("bypass", role, deny_commands=("docker rmi",))
        got = permission_args("grok", permissions=spec)
        assert got == ["--always-approve"]
        assert "--deny" not in got
        assert not any(arg.startswith("Bash(") for arg in got)

    auto_grok = permission_args(
        "grok", permissions=PermSpec("auto", "build", deny_commands=("docker rmi",))
    )
    assert auto_grok[:2] == ["--permission-mode", "auto"]
    assert "--allow" in auto_grok
    assert "--deny" in auto_grok
    assert "Bash(docker rmi *)" in auto_grok

    bypass_claude = permission_args("claude", permissions=PermSpec("bypass", "build"))
    assert bypass_claude[0] == "--dangerously-skip-permissions"
    assert "--disallowedTools" in bypass_claude
    assert permission_args("codex", permissions=PermSpec("bypass", "build")) == [
        "--yolo"
    ]
    assert operator_args("grok", PermSpec("bypass", "oversee")) == [
        "--no-memory",
        "--no-subagents",
    ]
    assert (
        operator_args("grok", PermSpec("prompt", "route"), ("--no-memory",)),
        operator_args("grok", PermSpec("bypass", "build")),
    ) == (["--no-subagents"], [])


def test_route_allows_knowledge_writes_but_no_interpreter_ssh_or_push() -> None:
    from agent_ops.host_perms import role_commands

    allow, deny = role_commands(PermSpec("bypass", "route"))
    assert "knowledge-remember" in allow
    assert "knowledge-remember search" not in allow
    forbidden = {"python", "python3", "bash", "sh", "node", "ssh", "sudo", "git push"}
    assert not (forbidden & set(allow))
    assert {"sudo", "pkexec", "git push --force"} <= set(deny)


def test_agy_rules_are_word_prefixes_without_glob_suffix() -> None:
    args = permission_args("agy", permissions=PermSpec("bypass", "route"))
    perms = json.loads(args[args.index("--settings") + 1])["permissions"]
    rules = [*perms["allow"], *perms["deny"]]
    assert not any(r.startswith("unsandboxed(") for r in rules)
    assert not [r for r in rules if r.startswith("command(") and " *)" in r]
    assert "command(sudo)" in perms["deny"]
