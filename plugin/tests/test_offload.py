"""Tests for portable offload hosts, gates, and dispatch placement."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr as _fake_herdr
from agent_ops import cli, dispatch_worker, offload
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

_HOST_TOML = """\
[fast_tmp]
path = "/tmp"

[[offload]]
name = "desk-a"
enabled = true
ssh_host = "desk-a.example"
herdr_machine = "desk-a-herdr"
cpu_cores = 16
ram_gb = 64
has_gpu = true
gpu_vram_gb = 16
max_cpu_pct = 95
max_ram_pct = 90
max_gpu_pct = 80
workload_classes = ["build", "ci", "fuzz", "gpu", "investigate", "review", "garden"]
max_concurrent_workers = 2
repo_root = "/srv/work/app"
keep_warm_repos = false
sync_on_dispatch = false

[[offload]]
name = "small-ram"
ssh_host = "small-ram.example"
herdr_machine = "small-ram-herdr"
cpu_cores = 4
ram_gb = 8
max_cpu_pct = 50
max_ram_pct = 60
workload_classes = ["investigate", "review", "docs", "triage"]
repo_root = "/srv/work/app"
"""


def _write_host(tmp_path: Path, body: str = _HOST_TOML) -> Path:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True)
    path = folder / "host.toml"
    _ = path.write_text(body, encoding="utf-8")
    return path


def _probe_ok(cpu: float, ram: float, workers: int = 0) -> offload.ProbeResult:
    return offload.ProbeResult(True, cpu, ram, workers, "")


def test_parse_offload_defaults_and_schema(tmp_path: Path) -> None:
    path = _write_host(tmp_path)
    hosts = offload.load_hosts(path)
    by_name = {host.name: host for host in hosts}
    desk = by_name["desk-a"]
    small = by_name["small-ram"]
    assert desk.enabled is True
    assert desk.ssh_host == "desk-a.example"
    assert desk.herdr_machine == "desk-a-herdr"
    assert desk.cpu_cores == 16
    assert desk.ram_gb == 64
    assert desk.has_gpu is True
    assert desk.gpu_vram_gb == 16
    assert desk.max_cpu_pct == 95
    assert desk.max_ram_pct == 90
    assert desk.max_gpu_pct == 80
    assert desk.workload_classes == (
        "build",
        "ci",
        "fuzz",
        "gpu",
        "investigate",
        "review",
        "garden",
    )
    assert desk.max_concurrent_workers == 2
    assert desk.repo_root == "/srv/work/app"
    assert small.enabled is True
    assert small.has_gpu is False
    assert small.max_concurrent_workers == 2
    assert small.gpu_vram_gb is None
    assert small.max_gpu_pct is None


def test_missing_host_toml_loads_no_offload_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert offload.load_hosts() == ()
    assert offload.host_file() == tmp_path / "config" / "agent-practice" / "host.toml"


def test_enable_disable_toggles_host_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    offload.set_enabled("desk-a", False, path)
    disabled = {host.name: host.enabled for host in offload.load_hosts(path)}
    assert disabled["desk-a"] is False
    assert disabled["small-ram"] is True
    text = path.read_text(encoding="utf-8")
    assert "[fast_tmp]" in text
    offload.set_enabled("desk-a", True, path)
    enabled = {host.name: host.enabled for host in offload.load_hosts(path)}
    assert enabled["desk-a"] is True


def test_enable_unknown_host_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    with pytest.raises(ValueError, match="unknown offload host"):
        offload.set_enabled("missing-box", True, path)


def test_workload_defaults_from_dispatch_mode() -> None:
    assert offload.workload_for_mode("build") == "build"
    assert offload.workload_for_mode("investigate") == "investigate"
    assert offload.workload_for_mode("review") == "review"
    assert offload.workload_for_mode("garden") == "garden"
    assert offload.workload_for_mode("release") == "build"


def test_small_ram_host_refuses_heavy_workloads(tmp_path: Path) -> None:
    hosts = offload.load_hosts(_write_host(tmp_path))
    small = next(host for host in hosts if host.name == "small-ram")
    for workload in ("build", "ci", "fuzz", "gpu"):
        reason = offload.refusal(small, workload)
        assert reason
        assert "small-ram" in reason
        assert workload in reason
    assert offload.refusal(small, "investigate") == ""


def test_disabled_host_is_refused(tmp_path: Path) -> None:
    path = _write_host(tmp_path)
    offload.set_enabled("desk-a", False, path)
    desk = next(host for host in offload.load_hosts(path) if host.name == "desk-a")
    reason = offload.refusal(desk, "build")
    assert "disabled" in reason
    assert "desk-a" in reason


def test_auto_selects_enabled_host_with_headroom(tmp_path: Path) -> None:
    hosts = offload.load_hosts(_write_host(tmp_path))
    probes = {
        "desk-a": _probe_ok(20.0, 25.0),
        "small-ram": _probe_ok(10.0, 20.0),
    }
    chosen = offload.select_auto(hosts, "build", probes)
    assert chosen.name == "desk-a"
    light = offload.select_auto(hosts, "investigate", probes)
    assert light.name == "desk-a"


def test_auto_skips_disabled_and_over_cap_hosts(tmp_path: Path) -> None:
    path = _write_host(
        tmp_path,
        _HOST_TOML
        + """
[[offload]]
name = "desk-b"
enabled = true
ssh_host = "desk-b.example"
herdr_machine = "desk-b-herdr"
max_cpu_pct = 95
max_ram_pct = 90
workload_classes = ["build"]
max_concurrent_workers = 2
repo_root = "/srv/work/app"
""",
    )
    offload.set_enabled("desk-a", False, path)
    hosts = offload.load_hosts(path)
    probes = {
        "desk-a": _probe_ok(5.0, 5.0),
        "desk-b": _probe_ok(40.0, 30.0),
        "small-ram": _probe_ok(10.0, 10.0),
    }
    chosen = offload.select_auto(hosts, "build", probes)
    assert chosen.name == "desk-b"
    probes["desk-b"] = _probe_ok(96.0, 30.0)
    with pytest.raises(ValueError, match="no eligible offload host"):
        _ = offload.select_auto(hosts, "build", probes)


def test_auto_skips_hosts_without_repo_root(tmp_path: Path) -> None:
    path = _write_host(
        tmp_path,
        """\
[[offload]]
name = "desk-a"
ssh_host = "desk-a.example"
max_cpu_pct = 95
max_ram_pct = 90
workload_classes = ["build"]

[[offload]]
name = "desk-b"
ssh_host = "desk-b.example"
herdr_machine = "desk-b-herdr"
max_cpu_pct = 95
max_ram_pct = 90
workload_classes = ["build"]
repo_root = "/srv/work/app"
""",
    )
    hosts = offload.load_hosts(path)
    probes = {
        "desk-a": _probe_ok(5.0, 5.0),
        "desk-b": _probe_ok(40.0, 30.0),
    }
    assert offload.select_auto(hosts, "build", probes).name == "desk-b"


def test_auto_prefers_greater_headroom(tmp_path: Path) -> None:
    path = _write_host(
        tmp_path,
        _HOST_TOML
        + """
[[offload]]
name = "desk-b"
ssh_host = "desk-b.example"
herdr_machine = "desk-b-herdr"
max_cpu_pct = 95
max_ram_pct = 90
workload_classes = ["build"]
repo_root = "/srv/work/app"
""",
    )
    hosts = offload.load_hosts(path)
    probes = {
        "desk-a": _probe_ok(80.0, 40.0),
        "desk-b": _probe_ok(20.0, 20.0),
        "small-ram": _probe_ok(10.0, 10.0),
    }
    assert offload.select_auto(hosts, "build", probes).name == "desk-b"


def test_probe_reads_cpu_and_ram_over_ssh(tmp_path: Path) -> None:
    host = offload.load_hosts(_write_host(tmp_path))[0]
    calls: list[list[str]] = []

    def ssh(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        payload = json.dumps({"cpu_pct": 12.5, "ram_pct": 40.0, "workers": 1})
        return CommandResult(0, payload + "\n", "")

    result = offload.probe_host(host, ssh)
    assert result.reachable is True
    assert result.cpu_pct == 12.5
    assert result.ram_pct == 40.0
    assert result.workers == 1
    assert calls[0][0:4] == ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
    assert "desk-a.example" in calls[0]
    banner = "Welcome\n" + json.dumps({"cpu_pct": 12.5, "ram_pct": 40.0, "workers": 1})
    marked = offload.probe_host(host, lambda _argv: CommandResult(0, banner, ""))
    assert marked.reachable is True
    assert marked.cpu_pct == 12.5


def test_herdr_runner_prefixes_machine_when_configured(tmp_path: Path) -> None:
    host = next(
        item
        for item in offload.load_hosts(_write_host(tmp_path))
        if item.name == "desk-a"
    )
    calls: list[list[str]] = []

    def inner(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        return CommandResult(0, "{}", "")

    runner = offload.bind_herdr(host, inner)
    _ = runner(["workspace", "list"])
    assert calls == [["--machine", "desk-a-herdr", "workspace", "list"]]
    assert offload.launch_cwd(host, Path("/local/app")) == "/srv/work/app"


def test_cli_list_json_and_enable_disable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert cli.main(["offload", "list", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    names = [row["name"] for row in payload["hosts"]]
    assert names == ["desk-a", "small-ram"]
    assert payload["hosts"][0]["enabled"] is True
    assert payload["hosts"][1]["workload_classes"] == [
        "investigate",
        "review",
        "docs",
        "triage",
    ]
    assert cli.main(["offload", "disable", "desk-a"]) == 0
    _ = capsys.readouterr()
    assert cli.main(["offload", "list", "--json"]) == 0
    disabled = json.loads(capsys.readouterr().out)
    assert disabled["hosts"][0]["enabled"] is False
    assert cli.main(["offload", "enable", "desk-a"]) == 0
    _ = capsys.readouterr()
    monkeypatch.setattr(
        offload,
        "probe_host",
        lambda host, _ssh=None: _probe_ok(11.0, 22.0),
    )
    assert cli.main(["offload", "status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["hosts"][0]["reachable"] is True
    assert status["hosts"][0]["cpu_pct"] == 11.0
    assert status["hosts"][0]["ram_pct"] == 22.0


def test_dispatch_named_machine_refuses_disabled_and_heavy_workload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: _fake_herdr([]))
    offload.set_enabled("desk-a", False, path)
    assert (
        cli.main(
            [
                "dispatch",
                str(tmp_path),
                "Ship the change",
                "--machine",
                "desk-a",
                "--kind",
                "claude",
            ]
        )
        == 1
    )
    assert "disabled" in capsys.readouterr().err
    assert (
        cli.main(
            [
                "dispatch",
                str(tmp_path),
                "Ship the change",
                "--machine",
                "small-ram",
                "--kind",
                "claude",
            ]
        )
        == 1
    )
    err = capsys.readouterr().err
    assert "small-ram" in err
    assert "build" in err


def test_dispatch_machine_constructs_remote_herdr_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    recorded: list[list[str]] = []
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        recorded.append(args)
        if args[:1] == ["--machine"]:
            return inner(args[2:])
        return inner(args)

    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: herdr)
    monkeypatch.setattr(
        offload,
        "probe_host",
        lambda host, _ssh=None: _probe_ok(10.0, 10.0),
    )
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "claude",
            machine="desk-a",
        ),
        runner=herdr,
    )
    assert not result.error
    remote = [call for call in recorded if call[:2] == ["--machine", "desk-a-herdr"]]
    assert remote
    cwd_calls = [call for call in remote if "--cwd" in call]
    assert cwd_calls
    assert "/srv/work/app" in cwd_calls[0]


def test_disable_does_not_rewrite_the_next_offload_host(tmp_path: Path) -> None:
    path = _write_host(
        tmp_path,
        """\
[[offload]]
name = "desk-a"
ssh_host = "desk-a.example"
workload_classes = ["build"]
repo_root = "/srv/work/app"

[[offload]]
name = "small-ram"
enabled = true
ssh_host = "small-ram.example"
workload_classes = ["investigate"]
repo_root = "/srv/work/app"
""",
    )
    offload.set_enabled("desk-a", False, path)
    hosts = {host.name: host.enabled for host in offload.load_hosts(path)}
    assert hosts["desk-a"] is False
    assert hosts["small-ram"] is True


def test_toggle_matches_toml_name_forms_and_crlf(tmp_path: Path) -> None:
    path = _write_host(
        tmp_path,
        "[[offload]]\r\nname = 'desk-a' # primary\r\nenabled = true\r\n"
        'ssh_host = "desk-a.example"\r\nworkload_classes = ["build"]\r\n'
        'repo_root = "/srv/work/app"\r\n',
    )
    offload.set_enabled("desk-a", False, path)
    host = offload.load_hosts(path)[0]
    assert host.enabled is False


def test_probe_counts_herdr_result_agents(tmp_path: Path) -> None:
    host = offload.load_hosts(_write_host(tmp_path))[0]
    stub = tmp_path / "bin"
    stub.mkdir()
    herdr = stub / "herdr"
    _ = herdr.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' \'{"result":{"agents":[{"name":"ao-a"},{"name":"ao-b"}]}}\'\n',
        encoding="utf-8",
    )
    herdr.chmod(0o755)

    def ssh(argv: Sequence[str]) -> CommandResult:
        env = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(tmp_path)}
        done = subprocess.run(
            ["bash", "-lc", argv[-1]],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    result = offload.probe_host(host, ssh)
    assert result.reachable is True
    assert result.workers == 2


def test_probe_refuses_when_herdr_agent_list_fails(tmp_path: Path) -> None:
    host = offload.load_hosts(_write_host(tmp_path))[0]
    stub = tmp_path / "bin"
    stub.mkdir()
    herdr = stub / "herdr"
    _ = herdr.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    herdr.chmod(0o755)

    def ssh(argv: Sequence[str]) -> CommandResult:
        env = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(tmp_path)}
        done = subprocess.run(
            ["bash", "-lc", argv[-1]],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    result = offload.probe_host(host, ssh)
    assert result.reachable is True
    assert offload.over_cap(host, result)
    view = offload.host_view(host, result)
    assert view["workers"] is None


def test_remote_launch_requires_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_host(
        tmp_path,
        """\
[[offload]]
name = "desk-a"
ssh_host = "desk-a.example"
workload_classes = ["investigate"]
""",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    host = offload.load_hosts(path)[0]
    place = offload.placement(
        "desk-a", "investigate", "investigate", (tmp_path, False, False)
    )
    assert host.repo_root == ""
    assert "repo_root" in place.error
    _ = path.write_text(
        '[[offload]]\nname = "desk-a"\nssh_host = "desk-a.example"\n'
        'workload_classes = ["investigate"]\nrepo_root = "/srv/work/app"\n',
        encoding="utf-8",
    )
    refused = offload.placement(
        "desk-a", "investigate", "investigate", (tmp_path, False, False)
    )
    assert "herdr_machine" in refused.error


def test_dispatch_malformed_host_toml_is_a_cli_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True)
    _ = (folder / "host.toml").write_text('offload = "bad"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    code = cli.main(
        [
            "dispatch",
            str(tmp_path),
            "Read logs",
            "--machine",
            "desk-a",
            "--kind",
            "claude",
        ]
    )
    err = capsys.readouterr().err
    assert code != 0
    assert "agent-ops:" in err
    assert "Traceback" not in err


def test_remote_dispatch_keeps_local_herdr_lookups_unbound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    recorded: list[list[str]] = []
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        recorded.append(args)
        if args[:1] == ["--machine"]:
            return inner(args[2:])
        return inner(args)

    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe_ok(10.0, 10.0)
    )
    monkeypatch.setattr("agent_ops.quota_select.pick_via_quota", lambda *_a, **_k: None)
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "",
            machine="desk-a",
        ),
        runner=herdr,
        environ={"HERDR_PANE_ID": "p-local", "PATH": "/usr/bin"},
    )
    assert not result.error
    unbound = [call for call in recorded if call[:1] != ["--machine"]]
    remote = [call for call in recorded if call[:2] == ["--machine", "desk-a-herdr"]]
    assert unbound
    assert remote
    assert any("--cwd" in call for call in remote)


def test_remote_dispatch_sends_brief_body_not_local_prompt_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe_ok(10.0, 10.0)
    )
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if args[:1] == ["--machine"]:
            return inner(args[2:])
        return inner(args)

    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "claude",
            machine="desk-a",
        ),
        runner=herdr,
    )
    assert not result.error
    assert "Read logs" in result.brief
    assert not result.brief.startswith("Read ")


def test_remote_pane_does_not_export_local_tmpdir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    recorded: list[list[str]] = []
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        recorded.append(args)
        if args[:1] == ["--machine"]:
            return inner(args[2:])
        return inner(args)

    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe_ok(10.0, 10.0)
    )
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "claude",
            machine="desk-a",
        ),
        runner=herdr,
    )
    assert not result.error
    env_flags = [
        part for call in recorded for part in call if part.startswith("TMPDIR=")
    ]
    assert env_flags == []


def test_remote_codex_skips_local_hook_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe_ok(10.0, 10.0)
    )

    def boom(*_a: object, **_k: object) -> object:
        raise AssertionError("local Codex hook check ran for a remote launch")

    monkeypatch.setattr("agent_ops.codex_fallback.check_pane", boom)
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if args[:1] == ["--machine"]:
            args = args[2:]
        return inner(args)

    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "codex",
            machine="desk-a",
        ),
        runner=herdr,
    )
    assert not result.error


def test_toggle_ends_block_at_commented_offload_header(tmp_path: Path) -> None:
    path = _write_host(
        tmp_path,
        """\
[[offload]] # first
name = "desk-a"
ssh_host = "desk-a.example"
workload_classes = ["build"]
repo_root = "/srv/work/app"

[[offload]] # second
name = "small-ram"
enabled = true
ssh_host = "small-ram.example"
workload_classes = ["investigate"]
repo_root = "/srv/work/app"
""",
    )
    offload.set_enabled("desk-a", False, path)
    hosts = {host.name: host.enabled for host in offload.load_hosts(path)}
    assert hosts["desk-a"] is False
    assert hosts["small-ram"] is True


def test_remote_waiting_brief_does_not_use_local_inbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe_ok(10.0, 10.0)
    )
    waiting = dispatch_worker.start_agent_verified

    def start(*args: object, **kwargs: object) -> object:
        launched = waiting(*args, **kwargs)
        return launched.__class__(**{**launched.__dict__, "waiting_on_prompt": True})

    monkeypatch.setattr(dispatch_worker, "start_agent_verified", start)

    def boom(*_a: object, **_k: object) -> object:
        raise AssertionError("local inbox wake ran for a remote launch")

    monkeypatch.setattr("agent_ops.wake.wake_agent", boom)
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if args[:1] == ["--machine"]:
            return inner(args[2:])
        return inner(args)

    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "claude",
            machine="desk-a",
        ),
        runner=herdr,
    )
    assert "local inbox" not in result.error
    assert "Read logs" in result.brief


def test_remote_brief_omits_local_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops.sidecars import Sidecar

    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe_ok(10.0, 10.0)
    )
    sidecar = Sidecar("desk", tmp_path, tmp_path / "sidecar")
    monkeypatch.setattr("agent_ops.sidecars.resolve_sidecar", lambda *_a, **_k: sidecar)
    recorded: list[list[str]] = []
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        recorded.append(args)
        if args[:1] == ["--machine"]:
            return inner(args[2:])
        return inner(args)

    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "claude",
            machine="desk-a",
        ),
        runner=herdr,
    )
    assert not result.error
    assert "Sidecar dir:" not in result.brief
    sidecar_env = [
        part
        for call in recorded
        for part in call
        if part.startswith("AGENT_OPS_SIDECAR=")
    ]
    assert sidecar_env == []


def test_remote_interactive_dispatch_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe_ok(10.0, 10.0)
    )
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if args[:1] == ["--machine"]:
            return inner(args[2:])
        return inner(args)

    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path),
            "Read logs",
            "investigate",
            "claude",
            interactive=True,
            machine="desk-a",
        ),
        runner=herdr,
    )
    assert result.error
    assert "interactive" in result.error
    assert "remote" in result.error
    assert "estimate" in result.policy_note


def test_offload_sources_have_no_hardcoded_machine_names() -> None:
    root = Path(__file__).resolve().parents[1] / "scripts" / "agent_ops"
    forbidden = ("legion", "basement", "omarchy-main")
    paths = [*root.glob("offload*.py"), *root.glob("dispatch*.py")]
    for path in paths:
        text = path.read_text(encoding="utf-8").lower()
        for word in forbidden:
            assert word not in text, f"{path.name} contains {word}"


def test_waiting_cli_omits_inbox_for_host_named_local_desk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(offload, "probe_host", lambda *_a: _probe_ok(10.0, 10.0))
    started = dispatch_worker.start_agent_verified

    def start(*args: object, **kwargs: object) -> object:
        got = started(*args, **kwargs)
        return got.__class__(**{**got.__dict__, "waiting_on_prompt": True})

    monkeypatch.setattr(dispatch_worker, "start_agent_verified", start)
    inner = _fake_herdr([])
    monkeypatch.setattr(
        dispatch_worker,
        "make_runner",
        lambda _n: (
            lambda argv: inner(
                list(argv)[2:] if list(argv)[:1] == ["--machine"] else list(argv)
            )
        ),
    )
    cmd = ["dispatch", str(tmp_path), "Read logs", "--mode", "investigate"]
    for index, name in enumerate(("local-desk", "local desk")):
        folder = tmp_path / f"host-{index}"
        folder.mkdir()
        body = _HOST_TOML.replace('name = "desk-a"', f'name = "{name}"')
        _ = _write_host(folder, body)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(folder / "config"))
        assert cli.main([*cmd, "--machine", name, "--kind", "claude"]) == 0
        assert "dispatch inbox" not in capsys.readouterr().out
