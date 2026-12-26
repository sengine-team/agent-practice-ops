"""Exercise workshop probes with host configuration and a fake user manager."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import cli, division_pause, divisions, oversee, paths, workshop_health

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        '[workshop_health]\nenabled = true\nrequired_units = ["example.timer"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "config_file", lambda: config)
    monkeypatch.setattr(divisions, "load_divisions", lambda: {"dev": object()})
    monkeypatch.setattr(division_pause, "paused", frozenset)
    return config


def test_probe_batches_timer_service_and_watchdog(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def show(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        assert command[:3] == ["systemctl", "--user", "show"]
        assert command[command.index("--") + 1 :] == [
            "example.timer",
            workshop_health.WATCHDOG,
            "example.service",
        ]
        assert options["timeout"] == 5
        return subprocess.CompletedProcess(
            command,
            0,
            "Id=example.timer\nLoadState=loaded\nActiveState=active\nSubState=waiting\n\n"
            f"Id={workshop_health.WATCHDOG}\nLoadState=loaded\nActiveState=active\n"
            "SubState=running\n\nId=example.service\nLoadState=loaded\nActiveState=inactive\n",
        )

    monkeypatch.setattr(subprocess, "run", show)
    assert workshop_health.check(include_watchdog=True) == []


def test_probe_reports_failed_missing_masked_and_inactive(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured.write_text(
        "[workshop_health]\nenabled = true\n"
        'required_units = ["example.timer", "other.timer", "dashboard.service"]\n',
        encoding="utf-8",
    )

    def show(
        command: list[str], **_options: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            1,
            "Id=example.timer\nLoadState=loaded\nActiveState=inactive\nSubState=dead\n\n"
            "Id=other.timer\nLoadState=masked\n\n"
            "Id=example.service\nLoadState=loaded\nActiveState=failed\n",
        )

    monkeypatch.setattr(subprocess, "run", show)
    output: list[str] = []
    assert workshop_health.report(output.append) == 1
    assert output == [
        "Workshop health: example.timer: inactive (dead)",
        "Workshop health: other.timer: masked",
        "Workshop health: dashboard.service: missing",
        "Workshop health: example.service: failed",
        "Workshop health: other.service: missing",
    ]


def test_probe_reports_manager_timeout(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timeout(
        command: list[str], **_options: object
    ) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, 5)

    monkeypatch.setattr(subprocess, "run", timeout)
    assert workshop_health.check()[0].startswith("user systemd manager unavailable:")


def test_probe_honors_desk_sleep_opt_out_for_default_units(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(configured.parent))
    desk_timer = "agent-ops-desk-sleep.timer"
    desk_service = "agent-ops-desk-sleep.service"

    def inactive(
        command: list[str], **_options: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            0,
            f"Id={desk_timer}\nLoadState=loaded\nActiveState=inactive\nSubState=dead\n\n"
            f"Id={desk_service}\nLoadState=loaded\n",
        )

    monkeypatch.setattr(subprocess, "run", inactive)
    configured.write_text("[workshop_health]\nenabled = true\n", encoding="utf-8")
    problem = f"{desk_timer}: inactive (dead)"
    assert problem in workshop_health.check()

    marker = configured.parent / "systemd/user/.agent-ops-desk-sleep-disabled"
    marker.parent.mkdir(parents=True)
    marker.touch()
    problems = workshop_health.check()
    assert problems
    assert not any(item.startswith((desk_timer, desk_service)) for item in problems)

    configured.write_text(
        f'[workshop_health]\nenabled = true\nrequired_units = ["{desk_timer}"]\n',
        encoding="utf-8",
    )
    assert workshop_health.check() == [problem]


def test_probe_skips_all_held_or_maintenance(
    configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("health check reached the systemd user manager")

    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(division_pause, "paused", lambda: frozenset({"dev"}))
    assert workshop_health.check() == []
    monkeypatch.setattr(division_pause, "paused", frozenset)
    configured.write_text("[workshop_health]\nenabled = false\n", encoding="utf-8")
    assert workshop_health.check() == []


def test_explicit_division_resume_reports_after_transition(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def transition(_args: object) -> int:
        calls.append("resume")
        return 0

    def probe(*, include_watchdog: bool = False) -> list[str]:
        assert include_watchdog
        calls.append("probe")
        return ["example.timer: failed"]

    monkeypatch.setattr(division_pause, "cmd_args", transition)
    monkeypatch.setattr(workshop_health, "check", probe)
    assert cli.main(["divisions", "resume", "dev"]) == 0
    assert calls == ["resume", "probe"]
    assert "example.timer: failed" in capsys.readouterr().err


def test_oversee_preflight_reports_before_start(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def probe(*, include_watchdog: bool = False) -> list[str]:
        assert include_watchdog
        calls.append("probe")
        return ["example.timer: failed"]

    def start(_opts: oversee.OverseeOptions) -> oversee.OverseeResult:
        calls.append("start")
        raise oversee.OverseeError("test start")

    monkeypatch.setattr(divisions, "require_orchestrator", lambda _env: None)
    monkeypatch.setattr(workshop_health, "check", probe)
    monkeypatch.setattr(oversee, "ensure_oversee", start)
    assert oversee.cmd_oversee(oversee.OverseeOptions()) == 1
    assert calls == ["probe", "start"]
    assert "example.timer: failed" in capsys.readouterr().err
