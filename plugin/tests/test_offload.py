"""Tests for portable offload hosts, gates, and dispatch placement."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr as _fake_herdr
from _dispatch_helpers import git, init_repo
from agent_ops import cli, dispatch_worker, offload
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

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


def _remote_herdr(
    recorded: list[list[str]] | None = None,
) -> Callable[[Sequence[str]], CommandResult]:
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if recorded is not None:
            recorded.append(args)
        return inner(args[2:] if args[:1] == ["--machine"] else args)

    return herdr


def _remote_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str = _HOST_TOML
) -> tuple[list[list[str]], Callable[[Sequence[str]], CommandResult]]:
    _ = _write_host(tmp_path, body)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(offload, "probe_host", lambda *_a: _probe_ok(10.0, 10.0))
    recorded: list[list[str]] = []
    return recorded, _remote_herdr(recorded)


def _local_ssh(
    commands: list[str], *, fail_clone: bool = False, fail_ssh: bool = False
) -> Callable[[offload.OffloadHost, object, str], CommandResult]:
    def run(_host: offload.OffloadHost, _ssh: object, command: str) -> CommandResult:
        commands.append(command)
        if fail_ssh:
            return CommandResult(255, "", "ssh: connection refused")
        if fail_clone and "git clone" in command:
            return CommandResult(128, "", "fatal: permission denied")
        done = subprocess.run(
            command, shell=True, check=False, capture_output=True, text=True
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return run


def _make_remote_repo(
    tmp_path: Path, name: str, remote_name: str = "origin"
) -> tuple[Path, Path]:
    bare = tmp_path / f"{name}-remote.git"
    bare.mkdir()
    _ = git(bare, "init", "--bare", "-b", "master")
    local_parent = tmp_path / "local"
    local_parent.mkdir(exist_ok=True)
    repo = init_repo(local_parent).rename(local_parent / name)
    _ = git(repo, "branch", "-M", "master")
    _ = git(repo, "remote", "add", remote_name, str(bare))
    _ = git(repo, "push", "-u", remote_name, "master")
    return bare, repo


def test_parse_offload_defaults_and_schema(tmp_path: Path) -> None:
    by_name = {host.name: host for host in offload.load_hosts(_write_host(tmp_path))}
    desk, small = by_name["desk-a"], by_name["small-ram"]
    assert (
        desk.enabled,
        desk.ssh_host,
        desk.herdr_machine,
        desk.cpu_cores,
        desk.ram_gb,
        desk.has_gpu,
        desk.gpu_vram_gb,
        desk.max_cpu_pct,
        desk.max_ram_pct,
        desk.max_gpu_pct,
        desk.max_concurrent_workers,
        desk.repo_root,
    ) == (
        True,
        "desk-a.example",
        "desk-a-herdr",
        16,
        64,
        True,
        16,
        95,
        90,
        80,
        2,
        "/srv/work/app",
    )
    assert desk.workload_classes == (
        "build",
        "ci",
        "fuzz",
        "gpu",
        "investigate",
        "review",
        "garden",
    )
    assert (
        small.enabled,
        small.has_gpu,
        small.max_concurrent_workers,
        small.gpu_vram_gb,
        small.max_gpu_pct,
    ) == (True, False, 2, None, None)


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
    assert {h.name: h.enabled for h in offload.load_hosts(path)} == {
        "desk-a": False,
        "small-ram": True,
    }
    assert "[fast_tmp]" in path.read_text(encoding="utf-8")
    offload.set_enabled("desk-a", True, path)
    assert {h.name: h.enabled for h in offload.load_hosts(path)}["desk-a"] is True


def test_enable_unknown_host_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    with pytest.raises(ValueError, match="unknown offload host"):
        offload.set_enabled("missing-box", True, path)


def test_workload_defaults_from_dispatch_mode() -> None:
    expected = {
        "build": "build",
        "investigate": "investigate",
        "review": "review",
        "garden": "garden",
        "release": "build",
    }
    assert {k: offload.workload_for_mode(k) for k in expected} == expected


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


_DESK_B = (
    '\n[[offload]]\nname = "desk-b"\nenabled = true\nssh_host = "desk-b.example"\n'
    'herdr_machine = "desk-b-herdr"\nmax_cpu_pct = 95\nmax_ram_pct = 90\n'
    'workload_classes = ["build"]\nmax_concurrent_workers = 2\n'
    'repo_root = "/srv/work/app"\n'
)


def test_auto_skips_disabled_and_over_cap_hosts(tmp_path: Path) -> None:
    path = _write_host(tmp_path, _HOST_TOML + _DESK_B)
    offload.set_enabled("desk-a", False, path)
    hosts = offload.load_hosts(path)
    probes = {
        "desk-a": _probe_ok(5.0, 5.0),
        "desk-b": _probe_ok(40.0, 30.0),
        "small-ram": _probe_ok(10.0, 10.0),
    }
    assert offload.select_auto(hosts, "build", probes).name == "desk-b"
    probes["desk-b"] = _probe_ok(96.0, 30.0)
    with pytest.raises(ValueError, match="no eligible offload host"):
        _ = offload.select_auto(hosts, "build", probes)


def test_auto_skips_hosts_without_repo_root(tmp_path: Path) -> None:
    no_root = (
        '[[offload]]\nname = "desk-a"\nssh_host = "desk-a.example"\n'
        'max_cpu_pct = 95\nmax_ram_pct = 90\nworkload_classes = ["build"]\n'
    )
    hosts = offload.load_hosts(_write_host(tmp_path, no_root + _DESK_B))
    probes = {"desk-a": _probe_ok(5.0, 5.0), "desk-b": _probe_ok(40.0, 30.0)}
    assert offload.select_auto(hosts, "build", probes).name == "desk-b"


def test_auto_prefers_greater_headroom(tmp_path: Path) -> None:
    hosts = offload.load_hosts(_write_host(tmp_path, _HOST_TOML + _DESK_B))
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
    assert (result.reachable, result.cpu_pct, result.ram_pct, result.workers) == (
        True,
        12.5,
        40.0,
        1,
    )
    assert calls[0][0:4] == ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
    assert "desk-a.example" in calls[0]
    banner = "Welcome\n" + json.dumps({"cpu_pct": 12.5, "ram_pct": 40.0, "workers": 1})
    marked = offload.probe_host(host, lambda _argv: CommandResult(0, banner, ""))
    assert (marked.reachable, marked.cpu_pct) == (True, 12.5)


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
    row = json.loads(capsys.readouterr().out)["hosts"][0]
    assert (row["reachable"], row["cpu_pct"], row["ram_pct"]) == (True, 11.0, 22.0)


def test_dispatch_named_machine_refuses_disabled_and_heavy_workload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: _fake_herdr([]))
    offload.set_enabled("desk-a", False, path)
    base = ["dispatch", str(tmp_path), "Ship the change", "--kind", "claude"]
    assert cli.main([*base, "--machine", "desk-a"]) == 1
    assert "disabled" in capsys.readouterr().err
    assert cli.main([*base, "--machine", "small-ram"]) == 1
    err = capsys.readouterr().err
    assert "small-ram" in err
    assert "build" in err


def test_dispatch_machine_constructs_remote_herdr_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded, herdr = _remote_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: herdr)
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Read logs", "investigate", "claude", machine="desk-a"
        ),
        runner=herdr,
    )
    assert not result.error
    remote = [call for call in recorded if call[:2] == ["--machine", "desk-a-herdr"]]
    cwd_calls = [call for call in remote if "--cwd" in call]
    assert remote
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


def _stub_probe_ssh(
    tmp_path: Path, script: str
) -> Callable[[Sequence[str]], CommandResult]:
    stub = tmp_path / "bin"
    stub.mkdir()
    herdr = stub / "herdr"
    _ = herdr.write_text(script, encoding="utf-8")
    herdr.chmod(0o755)
    env = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(tmp_path)}

    def ssh(argv: Sequence[str]) -> CommandResult:
        done = subprocess.run(
            ["bash", "-lc", argv[-1]],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return ssh


def test_probe_counts_herdr_result_agents(tmp_path: Path) -> None:
    host = offload.load_hosts(_write_host(tmp_path))[0]
    script = (
        "#!/bin/sh\n"
        'printf \'%s\\n\' \'{"result":{"agents":[{"name":"ao-a"},{"name":"ao-b"}]}}\'\n'
    )
    result = offload.probe_host(host, _stub_probe_ssh(tmp_path, script))
    assert result.reachable is True
    assert result.workers == 2


def test_probe_refuses_when_herdr_agent_list_fails(tmp_path: Path) -> None:
    host = offload.load_hosts(_write_host(tmp_path))[0]
    result = offload.probe_host(host, _stub_probe_ssh(tmp_path, "#!/bin/sh\nexit 1\n"))
    assert result.reachable is True
    assert offload.over_cap(host, result)
    assert offload.host_view(host, result)["workers"] is None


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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded, herdr = _remote_setup(tmp_path, monkeypatch)
    monkeypatch.setattr("agent_ops.quota_select.pick_via_quota", lambda *_a, **_k: None)
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Read logs", "investigate", "", machine="desk-a"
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, herdr = _remote_setup(tmp_path, monkeypatch)
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Read logs", "investigate", "claude", machine="desk-a"
        ),
        runner=herdr,
    )
    assert not result.error
    assert "Read logs" in result.brief
    assert not result.brief.startswith("Read ")


def test_remote_pane_does_not_export_local_tmpdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded, herdr = _remote_setup(tmp_path, monkeypatch)
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Read logs", "investigate", "claude", machine="desk-a"
        ),
        runner=herdr,
    )
    assert not result.error
    assert [p for c in recorded for p in c if p.startswith("TMPDIR=")] == []


def test_remote_codex_skips_local_hook_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, herdr = _remote_setup(tmp_path, monkeypatch)

    def boom(*_a: object, **_k: object) -> object:
        raise AssertionError("local Codex hook check ran for a remote launch")

    monkeypatch.setattr("agent_ops.codex_fallback.check_pane", boom)
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Read logs", "investigate", "codex", machine="desk-a"
        ),
        runner=herdr,
    )
    assert not result.error


def test_toggle_ends_block_at_commented_offload_header(tmp_path: Path) -> None:
    path = _write_host(
        tmp_path,
        '[[offload]] # first\nname = "desk-a"\nssh_host = "desk-a.example"\n'
        'workload_classes = ["build"]\nrepo_root = "/srv/work/app"\n\n'
        '[[offload]] # second\nname = "small-ram"\nenabled = true\n'
        'ssh_host = "small-ram.example"\nworkload_classes = ["investigate"]\n'
        'repo_root = "/srv/work/app"\n',
    )
    offload.set_enabled("desk-a", False, path)
    hosts = {host.name: host.enabled for host in offload.load_hosts(path)}
    assert hosts == {"desk-a": False, "small-ram": True}


def test_remote_waiting_brief_does_not_use_local_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, herdr = _remote_setup(tmp_path, monkeypatch)
    waiting = dispatch_worker.start_agent_verified

    def start(*args: object, **kwargs: object) -> object:
        launched = waiting(*args, **kwargs)
        return launched.__class__(**{**launched.__dict__, "waiting_on_prompt": True})

    monkeypatch.setattr(dispatch_worker, "start_agent_verified", start)
    monkeypatch.setattr(
        "agent_ops.wake.wake_agent",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("local inbox")),
    )
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Read logs", "investigate", "claude", machine="desk-a"
        ),
        runner=herdr,
    )
    assert "local inbox" not in result.error
    assert "Read logs" in result.brief


def test_remote_brief_omits_local_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops.sidecars import Sidecar

    recorded, herdr = _remote_setup(tmp_path, monkeypatch)
    sidecar = Sidecar("desk", tmp_path, tmp_path / "sidecar")
    monkeypatch.setattr("agent_ops.sidecars.resolve_sidecar", lambda *_a, **_k: sidecar)
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(tmp_path), "Read logs", "investigate", "claude", machine="desk-a"
        ),
        runner=herdr,
    )
    assert not result.error
    assert "Sidecar dir:" not in result.brief
    assert [p for c in recorded for p in c if p.startswith("AGENT_OPS_SIDECAR=")] == []


def test_remote_interactive_dispatch_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, herdr = _remote_setup(tmp_path, monkeypatch)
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


def _wire_ssh(
    monkeypatch: pytest.MonkeyPatch,
    commands: list[str],
    *,
    fail_clone: bool = False,
    fail_ssh: bool = False,
) -> None:
    runner = _local_ssh(commands, fail_clone=fail_clone, fail_ssh=fail_ssh)
    for mod in ("offload_sync", "offload_workspace", "offload_cleanup"):
        monkeypatch.setattr(f"agent_ops.{mod}.ssh_run", runner)


def _auto_host_toml(
    work: Path, ws: Path, *, strategy: str = "least_loaded", extra: str = ""
) -> str:
    return (
        f'[offload_policy]\ndefault_machine = "auto"\nstrategy = "{strategy}"\n\n'
        '[[offload]]\nname = "desk-a"\nenabled = true\nssh_host = "desk-a.example"\n'
        'herdr_machine = "desk-a-herdr"\ncpu_cores = 16\nram_gb = 64\n'
        'workload_classes = ["build", "investigate", "review"]\n'
        f'repo_root = "{work}"\nworkspace_root = "{ws}"\n{extra}'
    )


def test_remote_warm_clone_resolves_repo_root_subdir_over_ssh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare, repo = _make_remote_repo(tmp_path, "my-proj")
    work, ws = tmp_path / "Work", tmp_path / "offload"
    work.mkdir()
    _ = subprocess.run(
        ["git", "clone", str(bare), str(work / "my-proj")],
        check=True,
        capture_output=True,
        text=True,
    )
    other = init_repo(work)
    _ = git(
        other, "worktree", "add", "-b", "dispatch/other", str(ws / "dispatch-other")
    )
    body = _auto_host_toml(work, ws, extra="workspace_max_gb = 10\n")
    recorded, herdr = _remote_setup(tmp_path, monkeypatch, body)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(85.0, 80.0))
    commands: list[str] = []
    _wire_ssh(monkeypatch, commands)
    sub = repo / "sub"
    sub.mkdir()
    result = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(sub), "Fix bug", "build", "claude"),
        runner=herdr,
    )
    assert not result.error
    expected = ws / f"dispatch-{result.dispatch_id}"
    assert expected.is_dir()
    assert any(str(work / "my-proj") in cmd for cmd in commands)
    assert any("fetch --prune" in cmd for cmd in commands)
    assert all("git clone" not in cmd for cmd in commands)
    assert any(
        c[:2] == ["--machine", "desk-a-herdr"] and str(expected) in c for c in recorded
    )


def test_auto_clone_on_miss_for_origin_and_fork_remotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for remote_name in ("origin", "fork"):
        case = tmp_path / remote_name
        case.mkdir()
        _bare, repo = _make_remote_repo(case, f"app-{remote_name}", remote_name)
        work, ws = case / "Work", case / "offload"
        recorded, herdr = _remote_setup(case, monkeypatch, _auto_host_toml(work, ws))
        monkeypatch.setenv("XDG_STATE_HOME", str(case / "state"))
        monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(85.0, 80.0))
        commands: list[str] = []
        _wire_ssh(monkeypatch, commands)
        result = dispatch_worker.dispatch_worker(
            dispatch_worker.DispatchOptions(str(repo), "Build it", "build", "claude"),
            runner=herdr,
        )
        assert not result.error
        cloned = work / f"app-{remote_name}"
        wt = ws / f"dispatch-{result.dispatch_id}"
        assert cloned.is_dir()
        assert wt.is_dir()
        assert any("git clone" in cmd and str(cloned) in cmd for cmd in commands)
        assert any("fetch --prune" in cmd for cmd in commands)
        assert any(
            c[:2] == ["--machine", "desk-a-herdr"] and str(wt) in c for c in recorded
        )


def test_uncloneable_repo_and_clone_error_fall_back_gracefully_to_local(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cases = (
        ("uncloneable", False, False),
        ("clone-fail", True, False),
        ("ssh-err", True, True),
    )
    for label, with_remote, fail_ssh in cases:
        case = tmp_path / label
        case.mkdir()
        local_parent = case / "local"
        local_parent.mkdir()
        repo = (
            _make_remote_repo(case, "local-app")[1]
            if with_remote
            else init_repo(local_parent).rename(local_parent / "local-app")
        )
        work, ws = case / "Work", case / "offload"
        recorded, herdr = _remote_setup(case, monkeypatch, _auto_host_toml(work, ws))
        monkeypatch.setenv("XDG_STATE_HOME", str(case / "state"))
        monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(85.0, 80.0))
        monkeypatch.setattr(dispatch_worker, "make_runner", lambda _n, h=herdr: h)
        commands: list[str] = []
        _wire_ssh(monkeypatch, commands, fail_clone=with_remote, fail_ssh=fail_ssh)
        code = cli.main(
            ["dispatch", str(repo), "Fix it", "--mode", "build", "--kind", "claude"]
        )
        out = capsys.readouterr().out
        assert code == 0
        assert "offload fallback to local" in out
        assert "machine=local" in out
        assert all(c[:1] != ["--machine"] for c in recorded)
        assert list((repo / ".worktrees").glob("dispatch-*"))
        if fail_ssh:
            assert len(commands) == 1


def test_cross_machine_distribution_routes_across_hosts_and_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare, repo = _make_remote_repo(tmp_path, "shared-app")
    work_a, ws_a = tmp_path / "work-a", tmp_path / "ws-a"
    work_b, ws_b = tmp_path / "work-b", tmp_path / "ws-b"
    work_a.mkdir()
    _ = subprocess.run(
        ["git", "clone", str(bare), str(work_a / "shared-app")],
        check=True,
        capture_output=True,
        text=True,
    )
    extra = (
        '\n[[offload]]\nname = "desk-b"\nenabled = true\nssh_host = "desk-b.example"\n'
        'herdr_machine = "desk-b-herdr"\ncpu_cores = 16\nram_gb = 64\n'
        'workload_classes = ["build", "investigate"]\n'
        f'repo_root = "{work_b}"\nworkspace_root = "{ws_b}"\n'
    )
    body = _auto_host_toml(work_a, ws_a, strategy="round_robin", extra=extra)
    recorded, herdr = _remote_setup(tmp_path, monkeypatch, body)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(10.0, 10.0))
    commands: list[str] = []
    _wire_ssh(monkeypatch, commands)
    machines: list[str] = []
    for index in range(3):
        res = dispatch_worker.dispatch_worker(
            dispatch_worker.DispatchOptions(
                str(repo), f"Task {index}", "build", "claude"
            ),
            runner=herdr,
        )
        assert not res.error
        meta_file = (
            tmp_path / "state" / "agent-ops" / "dispatches" / f"{res.dispatch_id}.json"
        )
        machines.append(json.loads(meta_file.read_text(encoding="utf-8"))["machine"])
    assert set(machines) == {"desk-a", "desk-b", "local"}
    assert (work_b / "shared-app").is_dir()
    assert any(c[:2] == ["--machine", "desk-a-herdr"] for c in recorded)
    assert any(c[:2] == ["--machine", "desk-b-herdr"] for c in recorded)
