"""Tests for read-only tag queries, the release-worker guard, and release host permissions."""

from __future__ import annotations

from agent_ops import host_perms, isolation, permissions
from agent_ops import release_auth as rg
from agent_ops.isolation import PreToolCall

_REPO = "/mnt/work/projects/agent-practice-ops"
_SHA = "0123456789abcdef0123456789abcdef01234567"
_GRANTS = rg.ReleaseGrants(
    (rg.TagGrant("v0.1.5", _SHA),), (rg.PushGrant("origin", "refs/tags/v0.1.5"),)
)
_RELEASE_ENV = {
    "AGENT_OPS_DISPATCH_ID": "d-rel",
    "AGENT_OPS_MODE": "release",
    "AGENT_OPS_REPO": _REPO,
    rg.RELEASE_AUTH_ENV: _GRANTS.to_env(),
}
_SESSION_ENVS = {
    "general": {"AGENT_RUNS_MODE": "route"},
    "leader": {"AGENT_RUNS_MODE": "route", "AGENT_OPS_DIVISION": "agent-practice"},
    "build": {"AGENT_OPS_DISPATCH_ID": "d-1", "AGENT_OPS_MODE": "build"},
    "investigate": {"AGENT_OPS_DISPATCH_ID": "d-2", "AGENT_OPS_MODE": "research"},
    "release": _RELEASE_ENV,
}


def _reason(env: dict[str, str], cmd: str, cwd: str = _REPO) -> str:
    call = PreToolCall(cwd=cwd, is_shell=True, command=cmd)
    return isolation.pre_tool_reason(env, call)


def test_read_only_tag_queries_pass_every_session() -> None:
    for cmd in (
        "git tag --contains 1b2d1d3",
        "git tag -l 'v0.*'",
        "git tag --list",
        "git tag",
        "git tag -n5 --sort=-v:refname",
        "git tag --points-at HEAD",
        "git tag --merged master",
        "git -C /mnt/work/projects/agent-practice-ops tag --contains HEAD",
        "git describe --tags --abbrev=0",
        "git for-each-ref refs/tags --format='%(refname)'",
        "git log --oneline --grep tag",
    ):
        assert all(_reason(env, cmd) == "" for env in _SESSION_ENVS.values())


def test_tag_writes_stay_blocked_outside_release_mode() -> None:
    non_release = [v for k, v in _SESSION_ENVS.items() if k != "release"]
    for cmd in (
        f"git tag -a v0.1.5 {_SHA} -m v0.1.5",
        "git tag v0.1.5",
        "git tag -d v0.1.5",
        "git tag -f v0.1.5 HEAD",
        "git -C /tmp tag -am msg v1 HEAD",
        "git tag --list -d v1",
        "git tag v1 $(git rev-parse HEAD)",
        "echo ok && git tag v1",
        "git tag 'unbalanced",
    ):
        assert all("tag-writing" in _reason(env, cmd) for env in non_release)


def test_release_worker_runs_granted_tag_and_push() -> None:
    for cmd in (
        f"git tag -a v0.1.5 {_SHA} -m 'Release v0.1.5'",
        "git tag -a v0.1.5 0123456 -m v0.1.5",
        "git tag -am 'Release; notes' v0.1.5 0123456789AB",
        "git tag v0.1.5 0123456",
        f"git -C {_REPO} tag -a v0.1.5 {_SHA} --message=v0.1.5 2>&1",
        "git push origin refs/tags/v0.1.5",
        f"git tag -a v0.1.5 {_SHA} -m v0.1.5 && git push origin refs/tags/v0.1.5",
        "git status && git log -1",
    ):
        assert _reason(_RELEASE_ENV, cmd) == ""


def test_release_worker_blocks_everything_else() -> None:
    for cmd, expect in (
        ("git tag -a v0.1.6 0123456 -m x", "granted tags"),
        ("git tag -a v0.1.5 1111111 -m x", "granted tags"),
        ("git tag -a v0.1.5 012345 -m x", "granted tags"),
        ("git tag -f -a v0.1.5 0123456 -m x", "granted tags"),
        ("git tag -s v0.1.5 0123456 -m x", "granted tags"),
        ("git tag -a v0.1.5 -m x", "granted tags"),
        ("git tag -d v0.1.5", "granted tags"),
        ("git tag v0.1.5 $(git rev-parse HEAD)", "shell expansion"),
        ("git push origin v0.1.5", "granted refs"),
        ("git push origin master", "granted refs"),
        ("git push upstream refs/tags/v0.1.5", "granted refs"),
        ("git push origin +refs/tags/v0.1.5", "granted refs"),
        ("git push --force origin refs/tags/v0.1.5", "never forced"),
        ("git push -f origin refs/tags/v0.1.5", "never forced"),
        ("git push --tags origin", "never forced"),
        ("git push origin --tags", "never forced"),
        ("git push --atomic origin refs/tags/v0.1.5", "granted refs"),
        ("git push", "granted refs"),
        ("git push origin refs/tags/v0.1.5 refs/heads/master", "granted refs"),
        ("cd /tmp && git push origin refs/tags/v0.1.5", "without `cd`"),
        ("git -C /tmp push origin refs/tags/v0.1.5", "only inside"),
        ("git --git-dir=/tmp/x push origin refs/tags/v0.1.5", "only inside"),
        ("gh release create v0.1.5", "release"),
        ("uv publish", "publish"),
        ("pkexec true && git push origin refs/tags/v0.1.5", "sudo"),
        ("git status; sudo -v", "sudo"),
        ("GIT_DIR=/tmp/x git push origin master", "sudo"),
        ("command git push origin refs/tags/v0.1.5", "sudo"),
        ("env A=1 git tag -a v0.1.5 0123456 -m x", "sudo"),
    ):
        assert expect in _reason(_RELEASE_ENV, cmd)


def test_pkexec_queued_allowed_while_pkexec_and_sudo_blocked() -> None:
    for cmd in (
        "pkexec-queued true",
        "/home/ntw/.local/bin/pkexec-queued true",
        "~/.local/bin/pkexec-queued true",
        "echo ok && pkexec-queued true; pkexec-queued true | cat",
        "pkexec-queued 'unbalanced",
        "/home/ntw/.local/bin/pkexec-queued 'unbalanced",
    ):
        assert all(_reason(env, cmd) == "" for env in _SESSION_ENVS.values())
    for cmd in (
        "sudo true",
        "pkexec true",
        "/usr/bin/pkexec true",
        "echo ok && pkexec true",
        "echo ok; /usr/bin/pkexec true | cat",
        "pkexec 'unbalanced",
        "/usr/bin/pkexec 'unbalanced",
    ):
        assert all("sudo" in _reason(env, cmd) for env in _SESSION_ENVS.values())


def test_release_grants_only_apply_inside_the_assigned_repo() -> None:
    cmd = "git push origin refs/tags/v0.1.5"
    assert "only inside" in _reason(_RELEASE_ENV, cmd, cwd="/mnt/work/projects/other")


def test_release_mode_without_grants_or_in_other_modes_grants_nothing() -> None:
    empty = {**_RELEASE_ENV, rg.RELEASE_AUTH_ENV: "not json"}
    assert "granted tags" in _reason(empty, "git tag -a v0.1.5 0123456 -m x")
    assert "granted refs" in _reason(empty, "git push origin refs/tags/v0.1.5")
    build = {**_RELEASE_ENV, "AGENT_OPS_MODE": "build"}
    assert "tag-writing" in _reason(build, "git tag -a v0.1.5 0123456 -m x")
    assert _reason(build, "git push origin master") == ""
    leader = {**_SESSION_ENVS["leader"], rg.RELEASE_AUTH_ENV: _GRANTS.to_env()}
    assert "tag-writing" in _reason(leader, "git tag -a v0.1.5 0123456 -m x")


def test_grants_round_trip_through_env() -> None:
    assert rg.grants_from_env({rg.RELEASE_AUTH_ENV: _GRANTS.to_env()}) == _GRANTS
    assert rg.grants_from_env({}) == rg.ReleaseGrants()


def test_host_deny_lists_block_tag_writes_but_not_tag_queries() -> None:
    _allow, build_deny = host_perms.role_commands(host_perms.PermSpec(role="build"))
    assert "git tag" not in build_deny
    assert {"git tag -a", "git tag -d", "git tag -f"} <= set(build_deny)
    allow, rel_deny = host_perms.role_commands(host_perms.PermSpec(role="release"))
    assert "git tag" in allow
    assert not [c for c in rel_deny if c.startswith("git tag")]
    must_deny = {"git push --force", "git push --tags", "gh release", "uv publish"}
    assert must_deny | {"sudo", "pkexec"} <= set(rel_deny)
    custom = host_perms.PermSpec(role="release", deny_commands=("git tag",))
    assert "git tag" in host_perms.role_commands(custom)[1]
    assert "release" in permissions.PERMISSION_ROLES
