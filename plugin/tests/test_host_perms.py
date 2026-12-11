"""Check the role-scoped rules passed to host permission flags."""

from __future__ import annotations

import json

from agent_ops.host_perms import PermSpec, permission_args


def test_role_allow_and_deny_rules_for_agy_and_claude() -> None:
    ovr_perm = PermSpec("auto", "oversee", ("custom-tool",), ("docker rmi",))
    oversee_args = permission_args("agy", permissions=ovr_perm)
    perms = json.loads(oversee_args[oversee_args.index("--settings") + 1])[
        "permissions"
    ]
    allow, deny = set(perms["allow"]), set(perms["deny"])
    assert {"unsandboxed(agent-ops *)", "command(custom-tool *)"} <= allow
    assert not ({"command(git commit *)", "command(git push *)"} & allow)
    assert {
        "command(gh release *)",
        "command(git push --force *)",
        "command(docker rmi *)",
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
    assert "allow" not in b_perms
    assert {"command(gh release *)", "command(rm -rf ~ *)"} <= set(b_perms["deny"])
