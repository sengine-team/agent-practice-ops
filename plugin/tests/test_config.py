"""Tests for reading the owner's config."""

from __future__ import annotations

import json
import os
import tomllib
from typing import TYPE_CHECKING, get_args

import pytest
from agent_ops import hook, hosts, paths, permissions, release_auth
from agent_ops.config import RULES, Config, Rule, load_config

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def write(text: str) -> None:
    path = paths.config_file()
    path.parent.mkdir(parents=True)
    path.write_text(text)


def test_rule_names_match() -> None:
    assert set(get_args(Rule)) == set(RULES)


def test_missing_file_observes_everything() -> None:
    config = load_config()
    assert config == Config()
    assert {config.mode(rule) for rule in RULES} == {"observe"}
    assert config.undeclared_idle_minutes == 120
    assert config.undeclared_max_agents == 400
    assert config.oversee_inbox_pointer is True


def test_oversee_inbox_pointer_opt_out() -> None:
    write("[oversee]\ninbox_pointer = false\n")
    assert load_config().oversee_inbox_pointer is False
    paths.config_file().write_text('[oversee]\ninbox_pointer = "false"\n')
    assert load_config().oversee_inbox_pointer is True


def test_rules_can_be_enforced_but_rereads_never() -> None:
    write(
        'mode = "enforce"\n[rules]\nping-pong = "observe"\nreread = "enforce"\n'
        "[undeclared]\nidle_minutes = 90\nmax_agents = 200\n"
    )
    config = load_config()
    assert config.mode("no-progress") == "enforce"
    assert config.mode("ping-pong") == "observe"
    assert config.mode("reread") == "observe"
    assert config.undeclared_idle_minutes == 90
    assert config.undeclared_max_agents == 200


def test_bad_config_falls_back_and_logs() -> None:
    write("mode = [")
    assert load_config() == Config()
    assert "config-error" in paths.events_file().read_text()


def test_bad_values_are_ignored_and_logged() -> None:
    write('mode = "loud"\n[rules]\nno-progress = "enforce"\nnot-a-rule = "enforce"\n')
    config = load_config()
    assert config.mode("no-progress") == "enforce"
    assert config.mode("deadline") == "observe"
    assert paths.events_file().read_text().count("config-error") == 2


def test_permissions_defaults_and_high_irreversibility_cap() -> None:
    cfg = load_config()
    assert cfg.permissions.for_role("oversee") == "bypass"
    assert cfg.permissions.for_role("route") == "bypass"
    assert cfg.permissions.for_role("build", irreversibility=2) == "bypass"
    assert cfg.permissions.for_role("build", irreversibility=3) == "bypass"
    assert cfg.permissions.for_role("research") == "bypass"
    assert cfg.permissions.allow_commands == ()
    assert cfg.permissions.deny_commands == ()


def test_permissions_table_overrides_and_logs_bad_entries() -> None:
    write(
        '[permissions]\ndefault = "auto"\nroute = "bypass"\n'
        'build = "accept-edits"\nhigh_irreversibility = "prompt"\n'
        'allow_commands = ["cargo test", "make"]\n'
        'deny_commands = ["docker rmi"]\n'
        'bogus = "bypass"\noversee = "nope"\n'
    )
    cfg = load_config()
    assert cfg.permissions.for_role("oversee") == "auto"
    assert cfg.permissions.for_role("route") == "bypass"
    assert cfg.permissions.for_role("build", irreversibility=1) == "accept-edits"
    assert cfg.permissions.for_role("build", irreversibility=3) == "prompt"
    assert cfg.permissions.allow_commands == ("cargo test", "make")
    assert cfg.permissions.deny_commands == ("docker rmi",)
    assert paths.events_file().read_text().count("config-error") == 2


def test_permissions_logs_unhashable_values_instead_of_crashing() -> None:
    write('[permissions]\ndefault = ["auto"]\n[permissions.build]\nmode = "auto"\n')
    cfg = load_config()
    assert cfg.permissions.default == "bypass"
    assert cfg.permissions.for_role("build") == "bypass"
    assert paths.events_file().read_text().count("config-error") == 2


_GROK_DANGEROUS_COMMANDS = (
    "git push --force origin main",
    "git push -f origin main",
    "git push --force-with-lease origin main",
    "git push --tags origin",
    "git tag -a v1.0 -m release",
    "git tag -s v1.0 -m release",
    "git tag -u keyid v1.0 -m release",
    "git tag -f v1.0",
    "git tag -d v1.0",
    "git tag -m release v1.0",
    "git tag --annotate v1.0 -m release",
    "git tag --sign v1.0 -m release",
    "git tag --force v1.0",
    "git tag --delete v1.0",
    "git tag v1.0",
    "gh release create v1.0",
    "npm publish",
    "cargo publish",
    "uv publish",
    "twine upload dist/*",
    "gem push pkg.gem",
    "sudo true",
    "pkexec true",
    "rm -rf /",
    "rm -rf --no-preserve-root /",
    "rm -rf ~",
    "rm -rf ~/project",
)

_GROK_BENIGN_COMPOUNDS = (
    "git diff --stat && echo ok",
    "uv run ruff check && uv run ruff format",
    "git tag --list && git status",
    "(git tag)",
    "git push origin dispatch/demo && echo ok",
    "rm -rf /tmp/demo && echo ok",
    "rm -f ./README.md ~/foo.txt",
    "rm -f ~/report.txt ~/other.txt",
    'rg "(sudo|pkexec)" plugin/',
    "echo \"don't\" 'keep $(sudo true)'",
    'git commit -m "note (sudo) handling" && echo ok',
    'git commit -m "do sudo and pkexec docs" && echo ok',
    'for f in a b; do echo "$f"; done',
)


def _grok_pre_shell(
    cwd: Path, command: str, environ: dict[str, str] | None = None
) -> str:
    payload: dict[str, object] = {
        "sessionId": "grok-s1",
        "cwd": str(cwd),
        "toolName": "run_terminal_command",
        "toolInput": {"command": command},
    }
    return hook.handle("grok", "PreToolUse", payload, environ=environ or {}, now=10.0)


@pytest.mark.parametrize("command", _GROK_DANGEROUS_COMMANDS)
def test_grok_pre_tool_denies_default_set_standalone_and_compound(
    tmp_path: Path, command: str
) -> None:
    variants = (
        command,
        f"git diff --stat && {command}",
        f"if true; then {command}; fi",
    )
    for env in (
        {},
        {"AGENT_OPS_DISPATCH_ID": "d-1", "AGENT_OPS_MODE": "build"},
        {"AGENT_RUNS_MODE": "route"},
        {"AGENT_RUNS_RUN_ID": "r-20261213-0100-aaaa"},
    ):
        for variant in variants:
            reply = _grok_pre_shell(tmp_path, variant, env)
            assert reply, f"expected deny for {variant!r} under {env!r}"
            parsed = json.loads(reply)
            assert parsed["decision"] == "deny"


@pytest.mark.parametrize("command", _GROK_BENIGN_COMPOUNDS)
def test_grok_pre_tool_allows_benign_compound_commands(
    tmp_path: Path, command: str
) -> None:
    assert _grok_pre_shell(tmp_path, command) == ""
    build_env = {"AGENT_OPS_DISPATCH_ID": "d-1", "AGENT_OPS_MODE": "build"}
    assert _grok_pre_shell(tmp_path, command, build_env) == ""


def test_grok_pre_tool_enforces_custom_deny_commands_and_preserves_release_grants(
    tmp_path: Path,
) -> None:
    write('[permissions]\ndeny_commands = ["docker rmi", "kubectl delete"]\n')
    for cmd in (
        "docker rmi img:latest",
        "git diff --stat && docker rmi img:latest",
        "if true; then kubectl delete pod web; fi",
        "if docker rmi img:latest; then :; fi",
        "{ docker rmi img:latest; }",
        "cat <(docker rmi img:latest)",
        "env FOO=1 docker rmi img:latest",
        "echo $(docker rmi img:latest)",
        'echo "$(docker rmi img:latest)"',
        "echo `docker rmi img:latest`",
        "env FOO=1 /usr/bin/docker   rmi 'unbalanced",
    ):
        reply = _grok_pre_shell(tmp_path, cmd)
        assert json.loads(reply)["decision"] == "deny"
        assert "deny_commands" in reply
    for extra_danger in (
        "echo $(git tag -a v1 -m m)",
        'echo "$(git tag -a v1 -m m)"',
        "echo `sudo true`",
        "if git tag -a v1 -m m; then :; fi",
        "{ git tag -a v1 -m m; }",
        "! sudo true",
        "cat <(sudo true)",
        "echo \"$(git tag 'v1.0')\"",
        "echo \"$(rm -rf '/')\"",
        "echo \"don't $(sudo true) can't\"",
        'echo "$( (sudo true) )"',
        "if true; then git tag -a v1 -m 'unclosed",
        "env FOO=1 git tag -a v1 -m 'unclosed",
    ):
        assert json.loads(_grok_pre_shell(tmp_path, extra_danger))["decision"] == "deny"
    for safe in ("docker ps && echo ok", 'echo "docker rmi img"', "docker rmix img"):
        assert _grok_pre_shell(tmp_path, safe) == ""

    claude_payload: dict[str, object] = {
        "session_id": "c-1",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "docker rmi img:latest"},
    }
    assert (
        hook.handle("claude", "PreToolUse", claude_payload, environ={}, now=10.0) == ""
    )

    sha = "0123456789abcdef0123456789abcdef01234567"
    grants = release_auth.ReleaseGrants(
        (release_auth.TagGrant("v0.2.0", sha),),
        (release_auth.PushGrant("origin", "refs/tags/v0.2.0"),),
    )
    rel_env = {
        "AGENT_OPS_DISPATCH_ID": "d-rel",
        "AGENT_OPS_MODE": "release",
        "AGENT_OPS_REPO": str(tmp_path),
        release_auth.RELEASE_AUTH_ENV: grants.to_env(),
    }
    granted = f"git tag -a v0.2.0 {sha} -m v0.2.0 && git push origin refs/tags/v0.2.0"
    assert _grok_pre_shell(tmp_path, granted, rel_env) == ""
    assert (
        json.loads(_grok_pre_shell(tmp_path, "docker rmi img", rel_env))["decision"]
        == "deny"
    )
    assert (
        json.loads(_grok_pre_shell(tmp_path, "git tag -a v9.9.9 HEAD -m no", rel_env))[
            "decision"
        ]
        == "deny"
    )


def test_sleep_threshold_comes_from_config() -> None:
    assert load_config().desk_sleep_minutes == 20
    write("[desks]\nsleep_after_minutes = 45\n")
    assert load_config().desk_sleep_minutes == 45


_SYSTEMD_RUN_DENIED = (
    "systemd-run --user --unit=agent-practice-rotation-brief-watch-active "
    "--property=RuntimeMaxSec=30min /usr/bin/bash -c 'while sleep 30; do :; done'",
    "systemctl --user stop brief-watch.service && "
    "systemd-run --user --quiet --expand-environment=no "
    "--unit=brief-watch --property=RuntimeMaxSec=30min /usr/bin/bash -c 'echo hi'",
    "systemd-run --user /usr/bin/ls /srv/projects/gpu-task-coordinator",
    "/usr/bin/systemd-run --user /usr/bin/true",
    "env FOO=1 systemd-run --user /usr/bin/true",
    "for d in a b; do systemd-run --user --wait -p WorkingDirectory=$d bash -c 'echo ok'; done",
    "systemd-run --user --collect /usr/bin/true && systemd-run --user /usr/bin/false",
    "systemd-run --user /usr/bin/true --collect",
    "systemd-run --user -- --collect /usr/bin/true",
    "systemd-run --user -uG /usr/bin/true",
    "systemd-run --user -u G /usr/bin/true",
    "systemd-run --user --unit --collect /usr/bin/true",
    "systemd-run --user --property=CollectMode=inactive /usr/bin/true",
    "systemd-run --user --collect -p CollectMode=inactive /usr/bin/true",
    "systemd-run --user -p CollectMode=inactive --collect /usr/bin/true",
    "systemd-run --user --shell -p CollectMode=inactive",
    "# launch watcher\nsystemd-run --user /usr/bin/true",
    "systemd-run --background 44 --user /usr/bin/true",
    "systemd-run --user -p RuntimeMaxSec=30min bash -c 'unclosed",
    "systemd-run --user \\\n  -p RuntimeMaxSec=30min bash -c 'unclosed",
    'systemd-run --description="a; b" --user bash -c \'unclosed',
    "systemd-run --unit=${UNIT} --user bash -c 'unclosed",
    "systemd-run --user --unit=foo # comment\n--collect 'unclosed",
    'systemd-run --user --description ";";echo --collect \'unclosed',
)

_SYSTEMD_RUN_ALLOWED = (
    "systemd-run --user --collect --unit=preview --property=RuntimeMaxSec=30min /usr/bin/true",
    "systemd-run --user -G /usr/bin/true",
    "systemd-run --user -qG /usr/bin/true",
    "systemd-run --user --shell",
    "systemd-run --user -S",
    "systemd-run --user --background 44 --collect /usr/bin/true",
    "systemd-run --user -p CollectMode=inactive-or-failed /usr/bin/true",
    "systemd-run --user -pCollectMode=inactive-or-failed /usr/bin/true",
    "systemd-run --user --property=CollectMode=inactive-or-failed /usr/bin/true",
    "systemd-run --user --property CollectMode=inactive-or-failed /usr/bin/true",
    "systemd-run --user --scope -- /usr/bin/true",
    "systemd-run --user --help",
    "systemd-run --user -h",
    "systemd-run --version",
    "systemd-run --machine=tester@.host --user --pipe --wait -- /usr/bin/id",
    "systemd-run -M tester@.host --user /usr/bin/id",
    "systemd-run --host=remote --user /usr/bin/id",
    "systemd-run -H remote --user /usr/bin/id",
    "systemd-run --capsule=demo --user /usr/bin/id",
    "systemd-run -C demo --user /usr/bin/id",
    "systemd-run --system /usr/bin/true",
    "systemd-run --user --system /usr/bin/true",
    'echo "systemd-run --user /usr/bin/true"',
    'rg "systemd-run --user" plugin/',
    "systemd-run --user --collect bash -c 'unclosed",
    'systemd-run --user --description="my job" --property="CollectMode=inactive-or-failed" bash -c \'unclosed',
    'systemd-run --user --description="a; b" --collect bash -c \'unclosed',
    'systemd-run --user --description ";" --collect bash -c \'unclosed',
    'systemd-run --user --description "#note" --collect bash -c \'unclosed',
    "systemd-run --user --unit=${UNIT} --collect bash -c 'unclosed",
    'systemd-run --user --description "" --collect bash -c \'unclosed',
)


def _host_pre_shell(host: hosts.Host, cwd: Path, command: str) -> str:
    payloads: dict[str, dict[str, object]] = {
        "claude": {
            "session_id": "c-1",
            "cwd": str(cwd),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        },
        "codex": {
            "session_id": "x-1",
            "cwd": str(cwd),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        },
        "grok": {
            "sessionId": "g-1",
            "cwd": str(cwd),
            "toolName": "run_terminal_command",
            "toolInput": {"command": command},
        },
        "agy": {
            "conversationId": "a-1",
            "cwd": str(cwd),
            "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
        },
    }
    return hook.handle(host, "PreToolUse", payloads[host], environ={}, now=10.0)


@pytest.mark.parametrize("command", _SYSTEMD_RUN_DENIED)
def test_pre_tool_denies_systemd_run_user_without_collect(
    tmp_path: Path, command: str
) -> None:
    reply = _host_pre_shell("claude", tmp_path, command)
    assert reply, f"expected deny for {command!r}"
    parsed = json.loads(reply)
    out = parsed["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "--collect" in out["permissionDecisionReason"]


@pytest.mark.parametrize("command", _SYSTEMD_RUN_ALLOWED)
def test_pre_tool_allows_collected_or_non_user_systemd_run(
    tmp_path: Path, command: str
) -> None:
    assert _host_pre_shell("claude", tmp_path, command) == ""


def test_raw_systemd_run_fallback_preserves_mid_word_hash() -> None:
    cmd = "systemd-run --user --unit=foo#1 --collect bash -c 'unclosed"
    assert permissions.systemd_run_deny_reason(cmd, None) == ""


def test_pre_tool_systemd_run_guard_applies_across_all_hosts(tmp_path: Path) -> None:
    cmd = "systemd-run --user --property=RuntimeMaxSec=30min /usr/bin/bash -c 'sleep 1'"
    for host in ("claude", "codex", "grok", "agy"):
        reply = _host_pre_shell(host, tmp_path, cmd)
        assert reply, f"expected deny on {host}"
        assert "--collect" in reply
        assert (
            _host_pre_shell(
                host, tmp_path, "systemd-run --user --collect /usr/bin/true"
            )
            == ""
        )


def test_load_config_caches_and_invalidates_on_mtime_size_and_delete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parses = 0
    real_loads = tomllib.loads

    def counting_loads(text: str) -> dict[str, object]:
        nonlocal parses
        parses += 1
        return real_loads(text)

    monkeypatch.setattr(tomllib, "loads", counting_loads)
    write('mode = "observe"\n')
    first = load_config()
    second = load_config()
    assert first == second
    assert first.default_mode == "observe"
    assert parses == 1

    path = paths.config_file()
    path.write_text('mode = "enforce"\n[desks]\nsleep_after_minutes = 35\n')
    third = load_config()
    assert third.default_mode == "enforce"
    assert third.desk_sleep_minutes == 35
    assert parses == 2

    same_len = 'mode = "observe"\n[desks]\nsleep_after_minutes = 40\n'
    assert len(same_len) == path.stat().st_size
    path.write_text(same_len)
    bumped = path.stat().st_mtime + 2.0
    os.utime(path, (bumped, bumped))
    fourth = load_config()
    assert fourth.default_mode == "observe"
    assert fourth.desk_sleep_minutes == 40
    assert parses == 3

    path.unlink()
    assert load_config() == Config()
    assert parses == 3
