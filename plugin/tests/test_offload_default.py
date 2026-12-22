"""Tests for config-driven default offload placement."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import init_repo
from agent_ops import cli, dispatch_offload, dispatch_worker, offload
from agent_ops.offload_policy import default_machine, load_policy, read_cursor

if TYPE_CHECKING:
    from pathlib import Path

_ENABLED = """\
[offload_policy]
default_machine = "auto"

[[offload]]
name = "desk-a"
enabled = true
ssh_host = "desk-a.example"
herdr_machine = "desk-a-herdr"
cpu_cores = 16
ram_gb = 64
workload_classes = ["investigate", "review", "garden", "build"]
repo_root = "/srv/work/app"
keep_warm_repos = false
sync_on_dispatch = false
"""

_DISABLED = """\
[offload_policy]
default_machine = "auto"

[[offload]]
name = "desk-a"
enabled = false
ssh_host = "desk-a.example"
herdr_machine = "desk-a-herdr"
workload_classes = ["investigate"]
repo_root = "/srv/work/app"
"""


def _write_host(tmp_path: Path, body: str) -> Path:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True)
    path = folder / "host.toml"
    _ = path.write_text(body, encoding="utf-8")
    return path


def test_missing_host_file_defaults_to_local(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    assert load_policy(missing).default_machine == "local"
    assert default_machine(missing) == "local"


def test_policy_without_enabled_hosts_stays_local(tmp_path: Path) -> None:
    path = _write_host(tmp_path, _DISABLED)
    assert default_machine(path) == "local"


def test_auto_default_requires_enabled_offload_host(tmp_path: Path) -> None:
    path = _write_host(tmp_path, _ENABLED)
    assert default_machine(path) == "auto"
    local_only = _write_host(
        tmp_path / "local",
        '[offload_policy]\ndefault_machine = "local"\n\n'
        + _ENABLED.split("\n\n", 1)[1],
    )
    assert default_machine(local_only) == "local"


def test_unknown_default_machine_is_rejected(tmp_path: Path) -> None:
    path = _write_host(tmp_path, '[offload_policy]\ndefault_machine = "remote"\n')
    with pytest.raises(ValueError, match="default_machine"):
        _ = load_policy(path)
    with pytest.raises(ValueError, match="default_machine"):
        _ = default_machine(path)


def test_malformed_host_file_defaults_to_local(tmp_path: Path) -> None:
    path = _write_host(tmp_path, "[offload_policy\n")
    assert default_machine(path) == "local"
    unread = tmp_path / "unread.toml"
    _ = unread.write_bytes(b"\xff")
    assert default_machine(unread) == "local"


def test_unreadable_cursor_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "state" / "agent-ops" / "offload_cursor.json"
    path.parent.mkdir(parents=True)
    _ = path.write_bytes(b"\xff")
    assert read_cursor() == ""


def test_omitted_machine_uses_auto_and_explicit_local_stays_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _write_host(tmp_path, _ENABLED)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert dispatch_offload.launch_machine("", False)[0] == "auto"
    assert dispatch_offload.launch_machine("local", False)[0] == "local"
    assert dispatch_offload.launch_machine("", True)[0] == "local"
    assert dispatch_offload.launch_machine("auto", True)[0] == "local"


def test_dispatch_dry_run_omitted_machine_selects_auto(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = init_repo(tmp_path)
    _ = (repo / "pyproject.toml").write_text(
        '[project]\nname = "app"\n', encoding="utf-8"
    )
    _ = _write_host(tmp_path, _ENABLED)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    def boom(*_a: object, **_k: object) -> object:
        raise AssertionError("dry-run launched a worker")

    monkeypatch.setattr(dispatch_worker, "make_runner", boom)
    monkeypatch.setattr(dispatch_worker, "start_agent_verified", boom)
    probe = offload.ProbeResult(True, 10.0, 10.0, 0, "")
    monkeypatch.setattr(offload, "probe_host", lambda host, _ssh=None: probe)
    monkeypatch.setattr(
        offload, "probe_local", lambda: offload.ProbeResult(True, 80.0, 70.0, 0, "")
    )
    argv = ["dispatch", str(repo), "Inspect logs", "--mode", "investigate", "--dry-run"]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "machine=desk-a" in out
    assert cli.main([*argv, "--machine", "local"]) == 0
    local_out = capsys.readouterr().out
    assert "machine=local" in local_out
