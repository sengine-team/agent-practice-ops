"""Agent sign-in status: state rules, adapters, read-only probe, matrix and warnings."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from agent_ops import notify, paths
from agent_ops.auth_status import adapters, command, matrix, probe, signin, warn
from agent_ops.auth_status.matrix import HostAuth
from agent_ops.auth_status.model import ProviderAuth, State, TokenEvidence, token_state
from agent_ops.commands import CommandResult
from agent_ops.offload_host import OffloadHost

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
SECRET = "MARKER-SECRET-7f3a"
EMAIL = "marker-person@example.invalid"
ISSUER = "https://marker-tenant.example.invalid"


def _iso(delta: timedelta) -> str:
    return (NOW + delta).isoformat()


@pytest.mark.parametrize(
    ("token", "state"),
    [
        (TokenEvidence(False, False), State.SIGN_IN_REQUIRED),
        (TokenEvidence(True, False, NOW + timedelta(hours=1)), State.OK),
        (TokenEvidence(True, False), State.OK),
        (TokenEvidence(True, True, NOW - timedelta(hours=1)), State.REFRESHABLE),
        (TokenEvidence(True, False, NOW - timedelta(hours=1)), State.SIGN_IN_REQUIRED),
        (
            TokenEvidence(
                True, True, NOW - timedelta(hours=1), NOW + timedelta(days=30)
            ),
            State.OK,
        ),
        (TokenEvidence(True, True, None, NOW + timedelta(days=7)), State.EXPIRING),
        (
            TokenEvidence(True, True, None, NOW - timedelta(seconds=1)),
            State.SIGN_IN_REQUIRED,
        ),
    ],
)
def test_token_state_table(token: TokenEvidence, state: State) -> None:
    assert token_state(token, NOW) is state


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("absent", State.UNAVAILABLE),
        ("logged_in", State.OK),
        ("logged_out", State.SIGN_IN_REQUIRED),
        ("error", State.UNKNOWN),
        (None, State.UNKNOWN),
    ],
)
def test_codex_adapter(status: str | None, state: State) -> None:
    assert adapters.codex({"codex": status}).state is state


@pytest.mark.parametrize(
    ("fields", "state"),
    [
        ({"claude": "absent"}, State.UNAVAILABLE),
        ({"claude": "logged_out"}, State.SIGN_IN_REQUIRED),
        ({"claude": "error"}, State.UNKNOWN),
        ({"claude": "logged_in"}, State.OK),
        ({"claude": "logged_in", "claude_expires": _iso(timedelta(days=30))}, State.OK),
        (
            {"claude": "logged_in", "claude_expires": _iso(timedelta(days=3))},
            State.EXPIRING,
        ),
        ({"claude": "logged_in", "claude_expires": "garbled"}, State.OK),
    ],
)
def test_claude_adapter(fields: dict[str, object], state: State) -> None:
    assert adapters.claude(fields, NOW).state is state


@pytest.mark.parametrize(
    ("fields", "state"),
    [
        ({"agy": "absent"}, State.UNAVAILABLE),
        ({"agy": "none"}, State.SIGN_IN_REQUIRED),
        ({"agy": "error"}, State.UNKNOWN),
        (
            {
                "agy": "file",
                "agy_access": True,
                "agy_refresh": True,
                "agy_expiry": _iso(-timedelta(hours=2)),
            },
            State.REFRESHABLE,
        ),
        (
            {
                "agy": "keyring",
                "agy_access": True,
                "agy_refresh": True,
                "agy_expiry": _iso(timedelta(hours=1)),
            },
            State.OK,
        ),
        (
            {"agy": "file", "agy_access": False, "agy_refresh": False},
            State.SIGN_IN_REQUIRED,
        ),
    ],
)
def test_antigravity_adapter(fields: dict[str, object], state: State) -> None:
    assert adapters.antigravity(fields, NOW).state is state


@pytest.mark.parametrize(
    ("fields", "state"),
    [
        ({"grok": "absent"}, State.UNAVAILABLE),
        ({"grok": "none"}, State.SIGN_IN_REQUIRED),
        ({"grok": "several"}, State.UNKNOWN),
        ({"grok": "error"}, State.UNKNOWN),
        (
            {
                "grok": "found",
                "grok_key": True,
                "grok_refresh": True,
                "grok_expires": _iso(-timedelta(days=1)),
            },
            State.REFRESHABLE,
        ),
        (
            {
                "grok": "found",
                "grok_key": True,
                "grok_expires": _iso(timedelta(days=1)),
            },
            State.OK,
        ),
    ],
)
def test_grok_adapter(fields: dict[str, object], state: State) -> None:
    assert adapters.grok(fields, NOW).state is state


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    _ = path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


def _fixture_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, nested: bool
) -> Path:
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agy_dir = home / ".gemini" / "antigravity-cli"
    agy_dir.mkdir(parents=True)
    grok_dir = home / ".grok"
    grok_dir.mkdir()
    token = {
        "access_token": SECRET,
        "refresh_token": SECRET,
        "expiry": _iso(-timedelta(hours=1)),
    }
    agy = (
        {"token": token, "id_token_email": EMAIL}
        if nested
        else {**token, "email": EMAIL}
    )
    _ = (agy_dir / "antigravity-oauth-token").write_text(
        json.dumps(agy), encoding="utf-8"
    )
    entry = {
        "key": SECRET,
        "refresh_token": SECRET,
        "expires_at": _iso(timedelta(days=2)),
        "email": EMAIL,
        "user_id": SECRET,
        "oidc_issuer": ISSUER,
    }
    _ = (grok_dir / "auth.json").write_text(
        json.dumps({ISSUER: entry}), encoding="utf-8"
    )
    claude = {
        "loggedIn": True,
        "email": EMAIL,
        "orgId": SECRET,
        "loginExpiresAt": _iso(timedelta(days=3)),
    }
    _stub(bin_dir, "codex", f"echo 'Logged in as {EMAIL} {SECRET}'")
    _stub(bin_dir, "claude", f"echo '{json.dumps(claude)}'")
    _stub(bin_dir, "agy", "exit 0")
    _stub(bin_dir, "grok", "exit 0")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.delenv("GROK_HOME", raising=False)
    return home


def _tree_state(root: Path) -> dict[str, tuple[int, int]]:
    return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")}


@pytest.mark.parametrize("nested", [True, False])
def test_probe_reads_fixture_home_without_writing_or_leaking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    home = _fixture_home(tmp_path, monkeypatch, nested=nested)
    monkeypatch.setattr(probe, "_keyring_unlocked", lambda: False)
    before = _tree_state(home)
    modes = {path: stat.S_IMODE(path.stat().st_mode) for path in home.rglob("*")}
    try:
        for path, mode in modes.items():
            path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        fields = probe.collect(home)
        assert _tree_state(home) == before
    finally:
        for path, mode in modes.items():
            path.chmod(mode)
    assert fields["codex"] == "logged_in"
    assert fields["agy"] == "file"
    assert fields["grok"] == "found"
    cells = adapters.all_providers(fields, NOW)
    assert [c.state for c in cells] == [
        State.OK,
        State.EXPIRING,
        State.REFRESHABLE,
        State.OK,
    ]
    rows = [HostAuth("local", cells)]
    sent: list[str] = []
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _ = command.send_warnings(rows, NOW, lambda line: sent.append(line) or True)
    text = (
        json.dumps(fields)
        + command.as_json(rows)
        + command.as_text(rows)
        + "".join(sent)
    )
    for marker in (SECRET, EMAIL, ISSUER, "marker-tenant"):
        assert marker not in text


def test_probe_reports_several_grok_issuers_without_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _fixture_home(tmp_path, monkeypatch, nested=True)
    entry = {"key": SECRET, "oidc_issuer": ISSUER}
    _ = (home / ".grok" / "auth.json").write_text(
        json.dumps({"a": entry, "b": {**entry, "oidc_issuer": "other"}}),
        encoding="utf-8",
    )
    assert probe.grok(home) == {"grok": "several"}
    _ = (home / ".grok" / "config.toml").write_text(
        f'[grok_com_config.oidc]\nissuer = "{ISSUER}"\n', encoding="utf-8"
    )
    assert probe.grok(home)["grok"] == "found"


def test_probe_handles_absent_and_malformed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _fixture_home(tmp_path, monkeypatch, nested=True)
    monkeypatch.setattr(probe, "_keyring_unlocked", lambda: False)
    _ = (home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text(
        "{", encoding="utf-8"
    )
    (home / ".grok" / "auth.json").unlink()
    assert probe.antigravity(home) == {"agy": "error"}
    assert probe.grok(home) == {"grok": "none"}
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert probe.collect(home)["codex"] == "absent"


def test_remote_script_runs_alone_on_fixture_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _fixture_home(tmp_path, monkeypatch, nested=True)
    assert "agent_ops" not in matrix.remote_source().split("Locked", 1)[1]
    script = tmp_path / "remote.py"
    _ = script.write_text(matrix.remote_source(), encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "HOME": str(home)}
    done = subprocess.run(
        [sys.executable, "-I", str(script)],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
        env=env,
    )
    fields = json.loads(done.stdout)
    assert (fields["codex"], fields["agy"], fields["grok"]) == (
        "logged_in",
        "file",
        "found",
    )
    assert SECRET not in done.stdout


def _host(name: str) -> OffloadHost:
    return OffloadHost(name=name, ssh_host=f"{name}.ssh")


@pytest.mark.master_gate
def test_missing_master_is_unreachable_without_connecting() -> None:
    calls: list[Sequence[str]] = []

    def ssh(args: Sequence[str]) -> CommandResult:
        calls.append(args)
        return CommandResult(255, "", "Control socket connect: No such file")

    rows = matrix.build(NOW, "far", hosts=[_host("far")], ssh=ssh)
    assert [r.host for r in rows] == ["far"]
    assert {c.state for c in rows[0].providers} == {State.UNREACHABLE}
    assert calls == [("far.ssh", "true")]


@pytest.mark.master_gate
def test_live_master_parses_probe_after_banner() -> None:
    payload = {
        "codex": "logged_in",
        "claude": "logged_out",
        "agy": "absent",
        "grok": "none",
    }

    def ssh(args: Sequence[str]) -> CommandResult:
        if list(args) == ["far.ssh", "true"]:
            return CommandResult(0)
        assert "BatchMode=yes" in args
        assert args[-1].startswith("python3 -c ")
        return CommandResult(0, "welcome\n" + json.dumps(payload) + "\n")

    row = matrix.build(NOW, "far", hosts=[_host("far")], ssh=ssh)[0]
    assert [c.state for c in row.providers] == [
        State.OK,
        State.SIGN_IN_REQUIRED,
        State.UNAVAILABLE,
        State.SIGN_IN_REQUIRED,
    ]


def _rows(state: State) -> list[HostAuth]:
    return [HostAuth("far", (ProviderAuth("claude", state, "claude auth status"),))]


def test_warning_repeats_daily_then_clears_once() -> None:
    memory: warn.Memory = {}
    assert warn.plan(_rows(State.SIGN_IN_REQUIRED), memory, NOW) == [
        "claude on far: sign-in required"
    ]
    assert (
        warn.plan(_rows(State.SIGN_IN_REQUIRED), memory, NOW + timedelta(hours=5)) == []
    )
    assert len(warn.plan(_rows(State.EXPIRING), memory, NOW + timedelta(days=1))) == 1
    assert warn.plan(_rows(State.OK), memory, NOW + timedelta(days=2)) == [
        "claude on far: sign-in cleared"
    ]
    assert warn.plan(_rows(State.OK), memory, NOW + timedelta(days=3)) == []


def test_quiet_states_only_summarise_and_keep_prior_alarm() -> None:
    memory: warn.Memory = {
        "far/claude": {"state": "sign_in_required", "warned": "2026-12-17"}
    }
    lines = warn.plan(_rows(State.UNREACHABLE), memory, NOW)
    assert lines == ["auth status unchecked: far/claude=unreachable"]
    assert memory["far/claude"]["state"] == "sign_in_required"
    assert warn.plan(_rows(State.UNREACHABLE), memory, NOW) == []


def test_expiry_threshold_edge() -> None:
    edge = adapters.claude(
        {"claude": "logged_in", "claude_expires": _iso(timedelta(days=7))}, NOW
    )
    past = adapters.claude(
        {"claude": "logged_in", "claude_expires": _iso(timedelta(days=7, seconds=1))},
        NOW,
    )
    assert (edge.state, past.state) == (State.EXPIRING, State.OK)


def test_memory_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "s" / "auth-status.json"
    warn.save(path, {"far/claude": {"state": "ok"}})
    assert warn.load(path) == {"far/claude": {"state": "ok"}}
    _ = path.write_text("not json", encoding="utf-8")
    assert warn.load(path) == {}
    assert not path.with_name(path.name + ".tmp").exists()


@pytest.mark.parametrize(
    ("line", "target"),
    [
        ("claude on far: sign-in required", ("far", "claude")),
        (
            "grok on local: sign-in expires within 7 days (expires 2026-12-21)",
            ("local", "grok"),
        ),
        ("claude on far: sign-in cleared", None),
        ("auth status unchecked: far/claude=unreachable", None),
    ],
)
def test_signin_target(line: str, target: tuple[str, str] | None) -> None:
    assert warn.signin_target(line) == target


@pytest.mark.parametrize(("choice", "opened"), [("signin", True), ("", False)])
def test_offer_opens_walkthrough_only_on_click(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, choice: str, opened: bool
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls"
    _stub(bin_dir, "notify-send", f"echo '{choice}'")
    _stub(bin_dir, "agent-ops", f'echo "$@" > {log}')
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    args = signin.offer_args("claude on far: sign-in required", "far", "claude")
    assert args[:2] == ["systemd-run", "--user"]
    _ = subprocess.run(args[args.index("sh") :], check=False)
    expected = "auth signin --host far --provider claude\n"
    assert (log.read_text(encoding="utf-8") if log.exists() else "") == (
        expected if opened else ""
    )


def test_signin_opens_one_tab_per_login_with_no_agent() -> None:
    calls: list[list[str]] = []
    moved: list[str] = []

    def run(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        if args[:2] == ["workspace", "list"]:
            return CommandResult(0, '{"result":{"workspaces":[]}}')
        if args[0] in {"workspace", "tab"} and "create" in args:
            n = len(calls)
            body = f'{{"workspace_id":"wU","pane_id":"wU:p{n}"}}'
            return CommandResult(0, f'{{"result":{{"root_pane":{body}}}}}')
        return CommandResult(0)

    needs = {"laptop-2": ["codex", "claude"], "local": ["grok"]}
    targets = {"laptop-2": "laptop-2.example"}
    assert signin.open_logins(needs, targets, run, moved.append) == 0
    assert moved == ["wU"]
    assert calls[1] == [
        "workspace",
        "create",
        "--label",
        "URGENT-agent-login",
        "--focus",
    ]
    runs = [c[2:] for c in calls if c[:2] == ["pane", "run"]]
    assert runs == [
        ["wU:p2", "ssh -t laptop-2.example codex login --device-auth"],
        ["wU:p4", "ssh -t laptop-2.example claude auth login"],
        ["wU:p6", "grok login"],
    ]
    assert not any(c[0] == "chat" for c in calls)


def test_signin_reuses_existing_urgent_workspace() -> None:
    calls: list[list[str]] = []
    listing = (
        '{"result":{"workspaces":[{"label":"URGENT-agent-login","workspace_id":"wK"}]}}'
    )

    def run(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        if args[:2] == ["workspace", "list"]:
            return CommandResult(0, listing)
        return CommandResult(0, '{"result":{"root_pane":{"pane_id":"wK:p9"}}}')

    assert signin.open_logins({"server": ["grok"]}, {}, run, lambda _: None) == 0
    assert [
        "tab",
        "create",
        "--workspace",
        "wK",
        "--label",
        "login-grok-server",
        "--focus",
    ] in calls
    assert ["pane", "run", "wK:p9", "ssh -t server grok login"] in calls


def test_urgent_workspace_name_matches_layout() -> None:
    from agent_ops import divisions

    assert signin.URGENT_WORKSPACE == divisions.URGENT_LOGIN_WORKSPACE


def test_needs_signin_picks_alarm_cells() -> None:
    rows = [
        HostAuth(
            "laptop-2",
            (
                ProviderAuth("codex", State.SIGN_IN_REQUIRED, "x"),
                ProviderAuth("grok", State.UNKNOWN, "x"),
            ),
        ),
        HostAuth("local", (ProviderAuth("claude", State.EXPIRING, "x"),)),
    ]
    assert command.needs_signin(rows) == {"laptop-2": ["codex"], "local": ["claude"]}
    assert command.needs_signin(rows, ["claude"]) == {"local": ["claude"]}


def test_plain_warning_uses_notify_send_line(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_send(line: str, runner: object = None) -> bool:
        del runner
        seen.append(line)
        return True

    monkeypatch.setattr(notify, "send_line", fake_send)
    line = "auth status unchecked: far/claude=unreachable"
    assert command.send_line(line) is True
    assert seen == [line]


def test_notify_send_line_succeeds_when_runner_returns() -> None:
    seen: list[list[str]] = []

    def runner(command_line: list[str]) -> None:
        seen.append(command_line)

    assert notify.send_line("plain warning", runner) is True
    assert seen == [["notify-send", "agent-ops", "plain warning"]]


def test_notify_send_line_logs_error_when_runner_raises() -> None:
    def boom(_command_line: list[str]) -> None:
        raise OSError("notify-send missing")

    assert notify.send_line("plain warning", boom) is False
    events = paths.events_file().read_text(encoding="utf-8")
    assert '"kind": "notify-error"' in events
    assert "OSError: notify-send missing" in events
