"""Tests for portable offload hosts, gates, and dispatch placement."""

from __future__ import annotations

import json
import stat
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import claude_screen, git, init_repo
from _dispatch_helpers import fake_herdr as _fake_herdr
from agent_ops import (
    briefs,
    cli,
    dispatch_worker,
    dispatch_worktree,
    divisions,
    herdr_prompt,
    merge_holds,
    offload,
    offload_guard,
    offload_probe,
    offload_return,
    prompt_snapshot,
    prompts,
)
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


def _inv(
    repo: Path,
    kind: str = "claude",
    *,
    machine: str = "desk-a",
    interactive: bool = False,
) -> dispatch_worker.DispatchOptions:
    return dispatch_worker.DispatchOptions(
        str(repo),
        "Read logs",
        "investigate",
        kind,
        interactive=interactive,
        machine=machine,
    )


def _clone(src: Path, dst: Path) -> None:
    _ = subprocess.run(
        ["git", "clone", str(src), str(dst)], check=True, capture_output=True, text=True
    )


def _write_host(tmp_path: Path, body: str = _HOST_TOML) -> Path:
    path = tmp_path / "config" / "agent-practice" / "host.toml"
    path.parent.mkdir(parents=True)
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


def _assert_saved_prompt(dispatch_id: str, pointer: str) -> None:
    saved = prompts.prompts_dir() / f"dispatch-{dispatch_id}.md"
    assert pointer == prompts.prompt_pointer(saved)
    assert "Read logs" in saved.read_text("utf-8")


def _patch_waiting_start(monkeypatch: pytest.MonkeyPatch) -> None:
    started = dispatch_worker.start_agent_verified

    def start(*args: object, **kwargs: object) -> object:
        got = started(*args, **kwargs)
        return got.__class__(**{**got.__dict__, "waiting_on_prompt": True})

    monkeypatch.setattr(dispatch_worker, "start_agent_verified", start)


def _trust_herdr(
    recorded: list[list[str]],
    base: Callable[[Sequence[str]], CommandResult],
    trust_screen: str,
    after_accept: Callable[[str], CommandResult],
) -> Callable[[Sequence[str]], CommandResult]:
    accepted = False

    def herdr(argv: Sequence[str]) -> CommandResult:
        nonlocal accepted
        args = list(argv)
        sub = args[2:] if args[:2] == ["--machine", "desk-a-herdr"] else args
        if sub[:2] == ["agent", "send-keys"]:
            recorded.append(args)
            accepted = True
            return CommandResult(0, "{}", "")
        if sub[:2] == ["agent", "read"]:
            recorded.append(args)
            if not accepted:
                return CommandResult(0, trust_screen, "")
            prompted = next(
                (c[5] for c in reversed(recorded) if c[2:4] == ["agent", "prompt"]),
                "",
            )
            return after_accept(prompted)
        return base(args)

    return herdr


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
    by_name = {h.name: h for h in offload.load_hosts(_write_host(tmp_path))}
    d, s = by_name["desk-a"], by_name["small-ram"]
    classes = ("build", "ci", "fuzz", "gpu", "investigate", "review", "garden")
    want = offload.OffloadHost(
        "desk-a",
        "desk-a.example",
        True,
        "desk-a-herdr",
        16,
        64,
        True,
        16,
        95,
        90,
        80,
        classes,
        2,
        "/srv/work/app",
        keep_warm_repos=False,
        sync_on_dispatch=False,
    )
    assert d == want
    got = (s.enabled, s.has_gpu, s.max_concurrent_workers, s.gpu_vram_gb, s.max_gpu_pct)
    assert got == (True, False, None, None, None)


def test_missing_host_toml_loads_no_offload_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    want_file = tmp_path / "config" / "agent-practice" / "host.toml"
    assert (offload.load_hosts(), offload.host_file()) == ((), want_file)


def test_enable_disable_toggles_and_unknown_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    offload.set_enabled("desk-a", False, path)
    flags = {h.name: h.enabled for h in offload.load_hosts(path)}
    assert flags == {"desk-a": False, "small-ram": True}
    assert "[fast_tmp]" in path.read_text(encoding="utf-8")
    offload.set_enabled("desk-a", True, path)
    assert {h.name: h.enabled for h in offload.load_hosts(path)}["desk-a"] is True
    with pytest.raises(ValueError, match="unknown offload host"):
        offload.set_enabled("missing-box", True, path)


def test_workload_defaults_and_refusals(tmp_path: Path) -> None:
    modes = (
        ("build", "build"),
        ("investigate", "investigate"),
        ("review", "review"),
        ("garden", "garden"),
        ("release", "build"),
    )
    assert all(offload.workload_for_mode(m) == w for m, w in modes)
    path = _write_host(tmp_path)
    small = next(h for h in offload.load_hosts(path) if h.name == "small-ram")
    for w in ("build", "ci", "fuzz", "gpu"):
        reason = offload.refusal(small, w)
        assert ("small-ram" in reason, w in reason) == (True, True)
    assert offload.refusal(small, "investigate") == ""
    offload.set_enabled("desk-a", False, path)
    desk = next(h for h in offload.load_hosts(path) if h.name == "desk-a")
    disabled = offload.refusal(desk, "build")
    assert ("disabled" in disabled, "desk-a" in disabled) == (True, True)


def test_auto_selects_enabled_host_with_headroom(tmp_path: Path) -> None:
    hosts = offload.load_hosts(_write_host(tmp_path))
    probes = {"desk-a": _probe_ok(20.0, 25.0), "small-ram": _probe_ok(10.0, 20.0)}
    assert offload.select_auto(hosts, "build", probes, persist=False).name == "desk-a"
    pick = offload.select_auto(hosts, "investigate", probes, persist=False)
    assert pick.name == "desk-a"


_DESK_B = (
    '\n[[offload]]\nname = "desk-b"\nenabled = true\nssh_host = "desk-b.example"\n'
    'herdr_machine = "desk-b-herdr"\nmax_cpu_pct = 95\nmax_ram_pct = 90\n'
    'workload_classes = ["build"]\nmax_concurrent_workers = 2\nrepo_root = "/srv/work/app"\n'
)


def test_auto_skips_disabled_over_cap_missing_root_and_prefers_headroom(
    tmp_path: Path,
) -> None:
    path = _write_host(tmp_path, _HOST_TOML + _DESK_B)
    offload.set_enabled("desk-a", False, path)
    hosts = offload.load_hosts(path)
    p_ok = _probe_ok
    probes = {
        "desk-a": p_ok(5.0, 5.0),
        "desk-b": p_ok(40.0, 30.0),
        "small-ram": p_ok(10.0, 10.0),
    }
    assert offload.select_auto(hosts, "build", probes, persist=False).name == "desk-b"
    probes["desk-b"] = p_ok(96.0, 30.0)
    with pytest.raises(ValueError, match="no eligible offload host"):
        _ = offload.select_auto(hosts, "build", probes)
    no_root = '[[offload]]\nname = "desk-a"\nssh_host = "desk-a.example"\nmax_cpu_pct = 95\nmax_ram_pct = 90\nworkload_classes = ["build"]\n'
    h2 = offload.load_hosts(_write_host(tmp_path / "nr", no_root + _DESK_B))
    p2 = {"desk-a": p_ok(5.0, 5.0), "desk-b": p_ok(40.0, 30.0)}
    assert offload.select_auto(h2, "build", p2, persist=False).name == "desk-b"
    h3 = offload.load_hosts(_write_host(tmp_path / "hr", _HOST_TOML + _DESK_B))
    p3 = {
        "desk-a": p_ok(80.0, 40.0),
        "desk-b": p_ok(20.0, 20.0),
        "small-ram": p_ok(10.0, 10.0),
    }
    assert offload.select_auto(h3, "build", p3, persist=False).name == "desk-b"


def test_probe_reads_cpu_ram_and_herdr_prefix(tmp_path: Path) -> None:
    host = offload.load_hosts(_write_host(tmp_path))[0]
    calls: list[list[str]] = []

    def ssh(argv: Sequence[str]) -> CommandResult:
        calls.append(list(argv))
        return CommandResult(
            0, json.dumps({"cpu_pct": 12.5, "ram_pct": 40.0, "workers": 1}) + "\n", ""
        )

    r = offload.probe_host(host, ssh)
    assert (r.reachable, r.cpu_pct, r.ram_pct, r.workers) == (True, 12.5, 40.0, 1)
    assert (calls[0][0:4], "desk-a.example" in calls[0]) == (
        ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"],
        True,
    )
    banner = "Welcome\n" + json.dumps({"cpu_pct": 12.5, "ram_pct": 40.0, "workers": 1})
    marked = offload.probe_host(host, lambda _a: CommandResult(0, banner, ""))
    assert (marked.reachable, marked.cpu_pct) == (True, 12.5)
    h_calls: list[list[str]] = []
    _ = offload.bind_herdr(
        host, lambda a: (h_calls.append(list(a)), CommandResult(0, "{}", ""))[1]
    )(["workspace", "list"])
    assert (h_calls, offload.launch_cwd(host, Path("/local/app"))) == (
        [["--machine", "desk-a-herdr", "workspace", "list"]],
        "/srv/work/app",
    )


def test_cli_list_json_enable_disable_and_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert cli.main(["offload", "list", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    names = [r["name"] for r in payload["hosts"]]
    assert (names, payload["hosts"][0]["enabled"]) == (["desk-a", "small-ram"], True)
    assert payload["hosts"][1]["workload_classes"] == [
        "investigate",
        "review",
        "docs",
        "triage",
    ]
    assert cli.main(["offload", "disable", "desk-a"]) == 0
    _ = capsys.readouterr()
    assert cli.main(["offload", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["hosts"][0]["enabled"] is False
    assert cli.main(["offload", "enable", "desk-a"]) == 0
    _ = capsys.readouterr()
    monkeypatch.setattr(
        offload, "probe_host", lambda _h, _s=None: _probe_ok(11.0, 22.0)
    )
    assert cli.main(["offload", "status", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["hosts"][0]
    assert (row["reachable"], row["cpu_pct"], row["ram_pct"]) == (True, 11.0, 22.0)
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _n: _fake_herdr([]))
    offload.set_enabled("desk-a", False, path)
    base = ["dispatch", str(tmp_path), "Update docs", "--scope=docs-only"]
    assert (
        cli.main([*base, "--machine", "desk-a"]),
        "disabled" in capsys.readouterr().err,
    ) == (1, True)
    rc_s = cli.main([*base, "--machine", "small-ram"])
    err = capsys.readouterr().err
    assert (rc_s, "small-ram" in err, "build" in err) == (1, True, True)


def test_dispatch_machine_constructs_remote_herdr_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded, herdr = _remote_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: herdr)
    result = dispatch_worker.dispatch_worker(_inv(tmp_path), runner=herdr)
    assert not result.error
    remote = [call for call in recorded if call[:2] == ["--machine", "desk-a-herdr"]]
    cwd_calls = [call for call in remote if "--cwd" in call]
    assert (bool(remote), bool(cwd_calls), "/srv/work/app" in cwd_calls[0]) == (
        True,
    ) * 3


def test_toggle_edge_cases_and_crlf(tmp_path: Path) -> None:
    p1 = _write_host(
        tmp_path / "next",
        '[[offload]]\nname = "desk-a"\nssh_host = "desk-a.example"\nworkload_classes = ["build"]\nrepo_root = "/srv/work/app"\n\n'
        '[[offload]]\nname = "small-ram"\nenabled = true\nssh_host = "small-ram.example"\nworkload_classes = ["investigate"]\nrepo_root = "/srv/work/app"\n',
    )
    offload.set_enabled("desk-a", False, p1)
    assert {h.name: h.enabled for h in offload.load_hosts(p1)} == {
        "desk-a": False,
        "small-ram": True,
    }
    p2 = _write_host(
        tmp_path / "crlf",
        "[[offload]]\r\nname = 'desk-a' # primary\r\nenabled = true\r\n"
        'ssh_host = "desk-a.example"\r\nworkload_classes = ["build"]\r\nrepo_root = "/srv/work/app"\r\n',
    )
    offload.set_enabled("desk-a", False, p2)
    assert offload.load_hosts(p2)[0].enabled is False


# Fixed host readings for the real probe script: load 1.0 on 4 cores is 25% CPU,
# 900 of 1000 kB available is 10% RAM, and nvidia-smi fails so GPU is unknown.
_PROBE_SITECUSTOMIZE = """\
import builtins, io, os
os.getloadavg = lambda: (1.0, 1.0, 1.0)
os.cpu_count = lambda: 4
_real_open = builtins.open
def _open(file, *args, **kwargs):
    if file == "/proc/meminfo":
        return io.StringIO("MemTotal: 1000 kB\\nMemAvailable: 900 kB\\n")
    return _real_open(file, *args, **kwargs)
builtins.open = _open
"""


def _probe_stub_env(
    tmp_path: Path, script: str, agent_ops: str | None = "exit 0"
) -> dict[str, str]:
    """Stub the probe commands and pin its CPU and RAM readings."""
    stub = tmp_path / "bin"
    stub.mkdir(parents=True, exist_ok=True)
    tools = {"herdr": script, "nvidia-smi": "#!/bin/sh\nexit 1\n"}
    if agent_ops is not None:
        tools["agent-ops"] = f"#!/bin/sh\n{agent_ops}\n"
    for name, body in tools.items():
        tool = stub / name
        _ = tool.write_text(body, encoding="utf-8")
        tool.chmod(0o755)
    site = tmp_path / "site"
    site.mkdir(parents=True, exist_ok=True)
    _ = (site / "sitecustomize.py").write_text(_PROBE_SITECUSTOMIZE, encoding="utf-8")
    return {"PATH": f"{stub}:/usr/bin:/bin", "PYTHONPATH": str(site)}


def _stub_probe_ssh(
    tmp_path: Path, script: str
) -> Callable[[Sequence[str]], CommandResult]:
    env = {**_probe_stub_env(tmp_path, script), "HOME": str(tmp_path)}

    return _probe_runner(env)


def _probe_runner(env: dict[str, str]) -> Callable[[Sequence[str]], CommandResult]:
    def ssh(argv: Sequence[str]) -> CommandResult:
        done = subprocess.run(
            ["/bin/sh", "-c", argv[-1]],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return ssh


def test_probe_counts_herdr_result_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = offload.load_hosts(_write_host(tmp_path))[0]
    mixed = json.dumps(
        {
            "result": {
                "agents": [
                    {"name": "ao-a", "agent_status": "working"},
                    {"name": "ao-b", "agent_status": "WORKING"},
                    {"name": "ao-idle", "agent_status": "idle"},
                    {"name": "ao-done", "agent_status": "done"},
                    {"name": "ao-exit", "agent_status": "exited"},
                    {"name": "ao-missing"},
                    {"name": "ovr-practice", "agent_status": "working"},
                ]
            }
        }
    )
    mixed_script = f"#!/bin/sh\nprintf '%s\\n' '{mixed}'\n"
    res = offload.probe_host(host, _stub_probe_ssh(tmp_path / "m", mixed_script))
    assert (res.cpu_pct, res.ram_pct, res.gpu_pct) == (25.0, 10.0, None)
    assert offload.over_cap(host, res) == (
        "offload host 'desk-a' is at max_concurrent_workers (2)"
    )
    assert (res.reachable, res.workers) == (True, 2)
    idle = '{"result":{"agents":[{"name":"ao-1","agent_status":"idle"},{"name":"ao-2","agent_status":"done"}]}}'
    i_res = offload.probe_host(
        host, _stub_probe_ssh(tmp_path / "i", f"#!/bin/sh\nprintf '%s\\n' '{idle}'\n")
    )
    assert (i_res.reachable, i_res.workers, offload.over_cap(host, i_res)) == (
        True,
        0,
        "",
    )
    for key, value in _probe_stub_env(tmp_path / "m", mixed_script).items():
        monkeypatch.setenv(key, value)
    local = offload.probe_local()
    assert (local.cpu_pct, local.ram_pct, local.workers) == (25.0, 10.0, 2)
    fail = offload.probe_host(
        host, _stub_probe_ssh(tmp_path / "f", "#!/bin/sh\nexit 1\n")
    )
    assert fail.reachable is True
    assert (
        offload.over_cap(host, fail) == "offload host 'desk-a' worker count is unknown"
    )
    assert offload.host_view(host, fail)["workers"] is None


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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = _write_host(tmp_path, 'offload = "bad"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cmd = [
        "dispatch",
        str(tmp_path),
        "Read logs",
        "--mode=investigate",
        "--machine=desk-a",
        "--kind=claude",
    ]
    code = cli.main(cmd)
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
        _inv(tmp_path, ""),
        runner=herdr,
        environ={"HERDR_PANE_ID": "p-local", "PATH": "/usr/bin"},
    )
    assert not result.error
    unbound = [call for call in recorded if call[:1] != ["--machine"]]
    remote = [call for call in recorded if call[:2] == ["--machine", "desk-a-herdr"]]
    assert (bool(unbound), bool(remote), any("--cwd" in c for c in remote)) == (
        True,
        True,
        True,
    )


def test_remote_dispatch_body_tmpdir_codex_sidecar_and_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops.sidecars import Sidecar

    recorded, herdr = _remote_setup(tmp_path, monkeypatch)
    r = dispatch_worker.dispatch_worker(_inv(tmp_path), runner=herdr)
    assert r.error == ""
    _assert_saved_prompt(r.dispatch_id, r.brief)
    assert [p for c in recorded for p in c if p.startswith("TMPDIR=")] == []
    monkeypatch.setattr("agent_ops.codex_fallback.check_pane", None)
    monkeypatch.setattr(
        "agent_ops.offload_local.remote_codex_hook_error", lambda *_: ""
    )
    assert not dispatch_worker.dispatch_worker(
        _inv(tmp_path, "codex"), runner=herdr
    ).error
    sidecar = Sidecar("desk", tmp_path, tmp_path / "sidecar")
    monkeypatch.setattr("agent_ops.sidecars.resolve_sidecar", lambda *_a, **_k: sidecar)
    r_sc = dispatch_worker.dispatch_worker(_inv(tmp_path), runner=herdr)
    sc_body = (prompts.prompts_dir() / f"dispatch-{r_sc.dispatch_id}.md").read_text(
        "utf-8"
    )
    assert (r_sc.error, "Sidecar dir:" in sc_body) == ("", False)
    assert [p for c in recorded for p in c if p.startswith("AGENT_OPS_SIDECAR=")] == []
    r_int = dispatch_worker.dispatch_worker(
        _inv(tmp_path, interactive=True), runner=herdr
    )
    assert (
        "interactive" in r_int.error,
        "remote" in r_int.error,
        "estimate" in r_int.policy_note,
    ) == (True, True, True)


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
    assert {h.name: h.enabled for h in offload.load_hosts(path)} == {
        "desk-a": False,
        "small-ram": True,
    }


def test_remote_waiting_brief_does_not_use_local_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, herdr = _remote_setup(tmp_path, monkeypatch)
    _patch_waiting_start(monkeypatch)
    monkeypatch.setattr(
        "agent_ops.wake.wake_agent",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("local inbox")),
    )
    r = dispatch_worker.dispatch_worker(_inv(tmp_path), runner=herdr)
    assert "local inbox" not in r.error
    assert "brief not delivered" in r.error
    assert (r.undelivered, r.receipt()) == (True, "")
    _assert_saved_prompt(r.dispatch_id, r.brief)
    (rec,) = offload_return.load()
    assert rec.status == "undelivered"
    path = divisions.state_path() / "dispatches" / f"{r.dispatch_id}.json"
    assert json.loads(path.read_text("utf-8"))["agent_kind"] == "failed"
    (blocker,) = [b for b in briefs.list_briefs() if b.severity == "blocker"]
    assert (r.dispatch_id in blocker.title, blocker.run_id) == (True, "")


def test_offload_sources_have_no_hardcoded_machine_names() -> None:
    root = Path(__file__).resolve().parents[1] / "scripts" / "agent_ops"
    forbidden = ("laptop", "workstation", ".ts.net", "192.168.")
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
    _patch_waiting_start(monkeypatch)
    monkeypatch.setenv("AGENT_OPS_BATCH_RESULT", "1")
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _n: _remote_herdr())
    cmd = ["dispatch", str(tmp_path), "Read logs", "--mode", "investigate"]
    for index, name in enumerate(("local-desk", "local desk")):
        folder = tmp_path / f"host-{index}"
        folder.mkdir()
        body = _HOST_TOML.replace('name = "desk-a"', f'name = "{name}"')
        _ = _write_host(folder, body)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(folder / "config"))
        assert cli.main([*cmd, "--machine", name, "--kind", "claude"]) == 1
        out = capsys.readouterr().out
        assert "dispatch inbox" not in out
        assert '"status": "undelivered"' in out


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
    _clone(bare, work / "my-proj")
    other = init_repo(work)
    _ = git(
        other, "worktree", "add", "-b", "dispatch/other", str(ws / "dispatch-other")
    )
    recorded, herdr = _remote_setup(
        tmp_path,
        monkeypatch,
        _auto_host_toml(work, ws, extra="workspace_max_gb = 10\n"),
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(85.0, 80.0))
    commands: list[str] = []
    _wire_ssh(monkeypatch, commands)
    sub = repo / "sub"
    sub.mkdir()
    opts = dispatch_worker.DispatchOptions(
        str(sub), "Fix bug", kind="claude", scope="existing-module-fix"
    )
    result = dispatch_worker.dispatch_worker(opts, runner=herdr)
    assert not result.error
    expected = ws / f"dispatch-{result.dispatch_id}"
    assert (expected.is_dir(), any(str(work / "my-proj") in c for c in commands)) == (
        True,
        True,
    )
    assert (
        any("fetch --prune" in c for c in commands),
        all("git clone" not in c for c in commands),
    ) == (True, True)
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
            dispatch_worker.DispatchOptions(
                str(repo), "Docs", kind="claude", scope="docs-only"
            ),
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
            ["dispatch", str(repo), "Fix docs", "--kind=claude", "--scope=docs-only"]
        )
        out = capsys.readouterr().out
        assert code == 0
        assert "offload fallback to local" in out
        assert "machine=local" in out
        assert all(c[:1] != ["--machine"] for c in recorded)
        assert list((repo / ".worktrees").glob("dispatch-*"))
        if fail_ssh:
            assert len(commands) == 1


def _stub_ssh_push_bin(tmp_path: Path) -> Path:
    stub = tmp_path / "ssh-bin"
    stub.mkdir(exist_ok=True)
    ssh = stub / "peer-ssh"
    _ = ssh.write_text(
        '#!/bin/sh\nwhile [ "$1" = "-o" ]; do shift 2; done\nshift\nexec sh -c "$*"\n',
        encoding="utf-8",
    )
    ssh.chmod(0o755)
    return stub


def test_returned_offload_stays_open_until_local_worktree_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, ident, task = init_repo(tmp_path), "d-returned", "Fix b-20261214-0400-abcd"
    folder = tmp_path / "state" / "agent-ops" / "dispatches"
    folder.mkdir(parents=True)
    row = {"repo": str(repo), "mode": "build", "machine": "desk-a", "task": task}
    _ = (folder / f"{ident}.json").write_text(json.dumps(row), encoding="utf-8")
    tree = dispatch_worktree.prepare_build_worktree(repo, ident, "", "remote-worker")
    assert tree is not None
    rd, dup = offload_return.RemoteDispatch, dispatch_worker.duplicate_error
    offload_return.remember(
        rd(ident, "", str(repo), "build", "desk-a", "ssh", "path", status="returned")
    )
    opts = dispatch_worker.DispatchOptions(str(repo), task, scope="existing-module-fix")
    assert f"Overlapping dispatch: {ident}" in dup(opts, repo)

    def refuse_hold(*_args: object) -> None:
        raise merge_holds.HoldStoreError("cannot store replacement hold")

    calls: list[list[str]] = []
    with monkeypatch.context() as holds:
        holds.setattr(merge_holds, "add_holds", refuse_hold)
        attempt = dispatch_worker.dispatch_worker(
            replace(opts, machine="local", supersedes=(ident,)),
            runner=_fake_herdr(calls),
        )
    assert "cannot store replacement hold" in attempt.error
    assert not any(
        call[:2] in (["agent", "start"], ["pane", "close"], ["tab", "new"])
        for call in calls
    )
    assert not any(call[:2] == ["agent", "prompt"] for call in calls)
    dispatch_worktree.upsert_record(replace(tree, status="merged"))
    assert dup(opts, repo) == ""
    offload_return.remember(
        rd("d-missing", "", str(repo), "build", "desk-a", "ssh", "path")
    )
    assert "Cannot verify dispatch d-missing" in dup(opts, repo)


def test_dispatch_ships_unpushed_commit_without_local_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare, repo = _make_remote_repo(tmp_path, "ship-app")
    work, ws = tmp_path / "Work", tmp_path / "offload"
    work.mkdir()
    _clone(bare, work / "ship-app")
    _ = (repo / "design.md").write_text("unpushed\n", encoding="utf-8")
    _ = git(repo, "add", "design.md")
    _ = git(repo, "commit", "-m", "unpushed local commit")
    unpushed = git(repo, "rev-parse", "HEAD")
    recorded, herdr = _remote_setup(tmp_path, monkeypatch, _auto_host_toml(work, ws))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PATH", f"{_stub_ssh_push_bin(tmp_path)}:/usr/bin:/bin")
    monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(85.0, 80.0))
    commands: list[str] = []
    _wire_ssh(monkeypatch, commands)
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Build", kind="claude", design="design.md"
    )
    res = dispatch_worker.dispatch_worker(opts, runner=herdr)
    assert (res.error, "offload fallback to local" in res.policy_note) == ("", False)
    wt = ws / f"dispatch-{res.dispatch_id}"
    assert git(wt, "rev-parse", "HEAD") == unpushed
    assert (wt / "design.md").read_text(encoding="utf-8") == "unpushed\n"
    assert any(
        c[:2] == ["--machine", "desk-a-herdr"] and str(wt) in c for c in recorded
    )


def test_cross_machine_distribution_routes_across_hosts_and_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare, repo = _make_remote_repo(tmp_path, "shared-app")
    work_a, ws_a = tmp_path / "work-a", tmp_path / "ws-a"
    work_b, ws_b = tmp_path / "work-b", tmp_path / "ws-b"
    work_a.mkdir()
    _clone(bare, work_a / "shared-app")
    extra = (
        '\n[[offload]]\nname = "desk-b"\nenabled = true\nssh_host = "desk-b.example"\n'
        'herdr_machine = "desk-b-herdr"\ncpu_cores = 16\nram_gb = 64\n'
        f'workload_classes = ["build", "investigate"]\nrepo_root = "{work_b}"\nworkspace_root = "{ws_b}"\n'
    )
    toml = _auto_host_toml(work_a, ws_a, strategy="round_robin", extra=extra)
    recorded, herdr = _remote_setup(tmp_path, monkeypatch, toml)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(10.0, 10.0))
    commands: list[str] = []
    _wire_ssh(monkeypatch, commands)
    machines: list[str] = []
    dpath = tmp_path / "state" / "agent-ops" / "dispatches"
    for index in range(3):
        opts = dispatch_worker.DispatchOptions(
            str(repo), f"Task {index}", kind="claude", scope="existing-module-fix"
        )
        res = dispatch_worker.dispatch_worker(opts, runner=herdr)
        assert not res.error
        meta = dpath / f"{res.dispatch_id}.json"
        machines.append(json.loads(meta.read_text(encoding="utf-8"))["machine"])
    want = ({"desk-a", "desk-b", "local"}, True)
    assert (set(machines), (work_b / "shared-app").is_dir()) == want
    assert any(c[:2] == ["--machine", "desk-a-herdr"] for c in recorded)
    assert any(c[:2] == ["--machine", "desk-b-herdr"] for c in recorded)


def test_remote_claude_trust_prompt_approves_over_machine_and_delivers_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(offload_guard, "master_error", lambda *_a: "")
    recorded, base = _remote_setup(tmp_path, monkeypatch)
    trust_screen = (
        "Quick safety check: is this a project you created or one you trust?\n"
        "\u276f 1. Yes, I trust this folder\n  2. No, exit\n"
    )
    herdr = _trust_herdr(recorded, base, trust_screen, claude_screen)
    res = dispatch_worker.dispatch_worker(_inv(tmp_path), runner=herdr)
    m = ["--machine", "desk-a-herdr"]
    assert (res.error, res.waiting_on_prompt, res.trust_approved) == ("", False, True)
    assert [*m, "agent", "send-keys", res.agent, "enter"] in recorded
    assert any(c[:4] == [*m, "agent", "wait"] for c in recorded)
    prompt = next(c for c in recorded if c[:4] == [*m, "agent", "prompt"])
    _assert_saved_prompt(res.dispatch_id, prompt[5])
    assert [r.status for r in offload_return.load()] == ["active"]


@pytest.mark.parametrize(
    "footer",
    ["Grok Build  2.0.21 [unified]", "Grok Build  1.0.100 [alpha]"],
)
def test_remote_grok_live_trust_prompt_approves_and_delivers_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, footer: str
) -> None:
    recorded, base = _remote_setup(tmp_path, monkeypatch)
    monkeypatch.setattr("agent_ops.grok_screen.time.sleep", lambda _s: None)
    monkeypatch.setattr("agent_ops.grok_prompt.time.sleep", lambda _s: None)
    trust_screen = (
        "Do you trust the contents of this directory?\n"
        "/home/user/Work/agent-practice-ops\n\n"
        "Grok Build may run or modify contents in this directory,\n"
        "posing security risks.\n\n"
        "Yes, proceed                 y\n"
        "No, quit                     n\n\n"
        f"{footer}\n"
    )
    composer = "╭─────────────╮\n│ \u276f           │\n╰── Grok 4.7 ─╯"
    herdr = _trust_herdr(
        recorded,
        base,
        trust_screen,
        lambda p: CommandResult(0, f"{p}\n{composer}" if p else composer, ""),
    )
    res = dispatch_worker.dispatch_worker(_inv(tmp_path, "grok"), runner=herdr)
    m = ["--machine", "desk-a-herdr"]
    assert (res.error, res.waiting_on_prompt, res.trust_approved) == ("", False, True)
    assert [*m, "agent", "send-keys", res.agent, "y", "enter"] in recorded
    prompt = next(c for c in recorded if c[:4] == [*m, "agent", "prompt"])
    _assert_saved_prompt(res.dispatch_id, prompt[5])


@pytest.mark.parametrize("start_ready", [False, True])
def test_remote_agy_first_run_consent_stops_with_blocker_and_never_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start_ready: bool
) -> None:
    recorded, base = _remote_setup(tmp_path, monkeypatch)
    consent = (
        "Antigravity CLI\nTerms of Service & Data Use\n"
        "Free tier conversations may be used to improve Google products\n"
    )

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        sub = args[2:] if args[:2] == ["--machine", "desk-a-herdr"] else args
        if not start_ready and sub[:2] == ["agent", "start"]:
            recorded.append(args)
            body = json.dumps({"error": {"code": "agent_not_ready"}})
            return CommandResult(1, body, "")
        if sub[:2] == ["agent", "read"]:
            recorded.append(args)
            return CommandResult(0, consent, "")
        return base(args)

    res = dispatch_worker.dispatch_worker(_inv(tmp_path, "agy"), runner=herdr)
    err = res.error.lower()
    assert ("consent" in err, "never auto-accepted" in err) == (True, True)
    assert ["--machine", "desk-a-herdr", "pane", "close", res.pane] in recorded
    assert not any(
        c[2:4] in (["agent", "send-keys"], ["agent", "prompt"]) for c in recorded
    )


@pytest.mark.remote_prompt
def test_remote_dispatch_copies_prompt_before_start_and_blocks_if_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded, base = _remote_setup(tmp_path, monkeypatch)
    local_state = prompts.state_root()
    remote_state = tmp_path / "remote-state"
    order: list[str] = []

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        if args[2:4] == ["agent", "start"]:
            order.append("start")
        return base(args)

    def copy_ssh(argv: Sequence[str], data: bytes) -> CommandResult:
        order.append("copy")
        cmd = argv[-1].replace(str(local_state), str(remote_state))
        done = subprocess.run(
            cmd, shell=True, input=data, check=False, capture_output=True
        )
        return CommandResult(
            done.returncode,
            done.stdout.decode("utf-8", errors="replace"),
            done.stderr.decode("utf-8", errors="replace"),
        )

    monkeypatch.setattr(prompt_snapshot, "_run_peer_ssh", copy_ssh)
    assert not (remote_state / "prompts").exists()
    ok = dispatch_worker.dispatch_worker(_inv(tmp_path), runner=herdr)
    local_file = local_state / "prompts" / f"dispatch-{ok.dispatch_id}.md"
    remote_file = remote_state / "prompts" / f"dispatch-{ok.dispatch_id}.md"
    assert (ok.error, ok.brief == prompts.prompt_pointer(local_file), order) == (
        "",
        True,
        ["copy", "start"],
    )
    assert remote_file.read_text("utf-8") == local_file.read_text("utf-8")
    assert "Read logs" in remote_file.read_text("utf-8")
    assert stat.S_IMODE(remote_file.lstat().st_mode) == 0o600

    for mode, fake_ssh in (
        ("copy_fail", lambda _a, _d: CommandResult(1, "", "permission denied")),
        ("missing_remote", lambda _a, _d: CommandResult(0, "", "")),
    ):
        recorded.clear()
        monkeypatch.setattr(prompt_snapshot, "_run_peer_ssh", fake_ssh)
        bad = dispatch_worker.dispatch_worker(_inv(tmp_path), runner=herdr)
        assert bad.error, mode
        assert ["--machine", "desk-a-herdr", "pane", "close", bad.pane] in recorded
        assert not any(
            c[2:4] in (["agent", "start"], ["agent", "prompt"]) for c in recorded
        )
        assert all(r.dispatch_id != bad.dispatch_id for r in offload_return.load())
        blockers = [b for b in briefs.list_briefs() if b.run_id == bad.dispatch_id]
        assert len(blockers) == 1
        assert (
            blockers[0].severity,
            "Worker was not started" in blockers[0].summary,
        ) == (
            "blocker",
            True,
        )


@pytest.mark.parametrize(
    ("machine", "local_cpu", "backup", "expected"),
    [
        ("auto", 80.0, True, "small-ram"),
        ("auto", 80.0, False, "local"),
        ("auto", 100.0, False, "Agent Ops preflight"),
        ("desk-a", 80.0, True, "Agent Ops preflight"),
        ("offload", 80.0, False, "Agent Ops preflight"),
    ],
)
def test_dispatch_placement_skips_hosts_without_agent_ops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: str,
    local_cpu: float,
    backup: bool,
    expected: str,
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(local_cpu, 20.0))

    probe_host = offload.probe_host

    def probe(host: offload.OffloadHost) -> offload.ProbeResult:
        reason = "" if host.name == "small-ram" and backup else "agent-ops unavailable"
        payload = {"cpu_pct": 0, "ram_pct": 0, "workers": 0, "agent_ops_error": reason}
        return probe_host(host, lambda _argv: CommandResult(0, json.dumps(payload), ""))

    monkeypatch.setattr(offload, "probe_host", probe)
    if expected == "Agent Ops preflight":

        def no_launch(_argv: Sequence[str]) -> CommandResult:
            pytest.fail("blocked dispatch called Herdr")

        result = dispatch_worker.dispatch_worker(
            _inv(init_repo(tmp_path), machine=machine), runner=no_launch
        )
        assert expected in result.error
        assert "desk-a" in result.error
        assert not result.dispatch_id
        return
    place = offload.placement(machine, "", "investigate", (tmp_path, True, 0.0), False)
    assert not place.error
    assert place.host is not None
    assert place.host.name == expected


@pytest.mark.parametrize(
    ("command", "state", "expected"),
    [
        (None, "normal", "agent-ops brief add is unavailable"),
        ("exit 1", "normal", "agent-ops brief add is unavailable"),
        ("exit 0", "blocked", "Agent Ops brief state is inaccessible"),
        (
            "exit 0",
            "split",
            "Agent Ops brief writer and relay use different state directories",
        ),
        ("exit 0", "normal", ""),
    ],
)
def test_probe_checks_remote_agent_ops_and_brief_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str | None,
    state: str,
    expected: str,
) -> None:
    env = _probe_stub_env(tmp_path, "#!/bin/sh\nexit 1\n", command)
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    root = tmp_path / "state" / "agent-ops"
    root.mkdir(parents=True)
    if state == "blocked":
        _ = (root / "briefs").touch()
    if state == "split":
        env["AGENT_OPS_STATE_DIR"] = str(tmp_path / "other")

    # A loaded host can start the stub slowly; only the slow case tests the limit.
    monkeypatch.setattr(offload_probe, "_PROBE", offload_probe.probe_script(60))
    ssh = _probe_runner(env)
    host = offload.load_hosts(_write_host(tmp_path))[0]
    result = offload.probe_host(host, ssh)
    assert result.reachable, result.error
    assert result.agent_ops_error == expected


def test_probe_reports_a_slow_agent_ops_as_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _probe_stub_env(tmp_path, "#!/bin/sh\nexit 1\n", "exec sleep 30")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    monkeypatch.setattr(offload_probe, "_PROBE", offload_probe.probe_script(0.2))
    host = offload.load_hosts(_write_host(tmp_path))[0]

    result = offload.probe_host(host, _probe_runner(env))

    assert result.reachable, result.error
    assert result.agent_ops_error == "agent-ops brief add --help timed out after 0.2s"


def test_auto_skips_probing_disabled_and_incompatible_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _write_host(tmp_path, _HOST_TOML.replace("enabled = true", "enabled = false"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(offload, "probe_local", lambda: _probe_ok(10, 10))
    monkeypatch.setattr(offload, "probe_host", lambda h: pytest.fail(h.name))
    chosen = offload.placement("auto", "build", "build", (tmp_path, True, 0), False)
    assert not chosen.error
    assert not chosen.remote


def _listing_herdr(
    calls: list[list[str]], live: set[str], *, silent: bool
) -> Callable[[Sequence[str]], CommandResult]:
    """List started agents as live; ``silent`` never shows a submitted turn."""
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        sub = args[2:] if args[:1] == ["--machine"] else args
        calls.append(sub)
        if sub[:2] == ["agent", "start"]:
            live.add(sub[2])
        if sub == ["agent", "list"]:
            rows = [{"name": n, "agent_status": "idle"} for n in live]
            return CommandResult(0, json.dumps({"result": {"agents": rows}}), "")
        if silent and sub[:2] == ["agent", "read"]:
            return CommandResult(0, "──────\n\u276f\n──────", "")
        return inner(sub)

    return herdr


@pytest.mark.parametrize("machine", ["local", "desk-a"])
@pytest.mark.parametrize("outcome", ["waiting", "unverified"])
def test_second_dispatch_is_refused_while_the_first_pane_is_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, machine: str, outcome: str
) -> None:
    _ = _remote_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _s: None)
    monkeypatch.setattr(offload_guard, "master_error", lambda *_a: "")
    monkeypatch.setattr(offload, "prepare_warm", lambda h, *_a, **_k: h.repo_root)
    monkeypatch.setattr(offload, "prepare_workspace", lambda *_a, **_k: "/srv/ws")
    monkeypatch.setattr(offload, "require_hook", lambda *_a, **_k: None)
    monkeypatch.setattr("agent_ops.offload_local.sync_landed", lambda *_a: None)
    monkeypatch.setattr(
        "agent_ops.offload_local.preapprove_remote_trust", lambda *_a: False
    )
    if outcome == "waiting":
        _patch_waiting_start(monkeypatch)
        monkeypatch.setattr(
            "agent_ops.wake.send_worker_message",
            lambda *_a: SimpleNamespace(error="wake failed"),
        )
    repo, calls, live = init_repo(tmp_path), list[list[str]](), set[str]()
    herdr = _listing_herdr(calls, live, silent=outcome == "unverified")
    opts = dispatch_worker.DispatchOptions(
        str(repo),
        "Edit the readme",
        "build",
        "claude",
        machine=machine,
        scope="docs-only",
        write_paths=("README.md",),
    )

    first = dispatch_worker.dispatch_worker(opts, runner=herdr)
    assert (bool(first.error), first.undelivered) == (True, True)
    path = divisions.state_path() / "dispatches" / f"{first.dispatch_id}.json"
    row = json.loads(path.read_text("utf-8"))
    kind = "failed" if outcome == "waiting" else "claude"
    assert (row["agent"], row["pane"], row["agent_kind"]) == (
        first.agent,
        first.pane,
        kind,
    )
    status = "undelivered" if outcome == "waiting" else "active"
    want = [] if machine == "local" else [status]
    assert [r.status for r in offload_return.load()] == want
    (blocker,) = [b for b in briefs.list_briefs() if b.severity == "blocker"]
    assert (first.dispatch_id in blocker.title, blocker.run_id) == (True, "")

    second = dispatch_worker.dispatch_worker(opts, runner=herdr)
    assert first.dispatch_id in second.error
    assert sum(c[:2] == ["agent", "start"] for c in calls) == 1
    if outcome == "waiting":
        live.clear()
        third = dispatch_worker.dispatch_worker(opts, runner=herdr)
        assert first.dispatch_id not in third.error


def test_repository_trust_block_records_failed_and_raises_a_blocker(
    tmp_path: Path,
) -> None:
    dialog = (
        " Trust this repository?\n\n /r\n Opened from /w\n\n"
        "   No, continue without its permissions\n \u276f Yes, I trust this repository\n"
        "\n enter to confirm · esc to cancel\n"
    )
    inner = _fake_herdr([])

    def herdr(argv: Sequence[str]) -> CommandResult:
        if list(argv[:2]) == ["agent", "start"]:
            return CommandResult(1, '{"error":{"code":"agent_not_ready"}}', "")
        if list(argv[:2]) == ["agent", "read"]:
            return CommandResult(0, dialog, "")
        return inner(argv)

    opts = _inv(init_repo(tmp_path), machine="local")
    res = dispatch_worker.dispatch_worker(opts, runner=herdr)
    assert "Trust this repository" in res.error
    path = divisions.state_path() / "dispatches" / f"{res.dispatch_id}.json"
    row = json.loads(path.read_text("utf-8"))
    assert (row["agent"], row["pane"], row["agent_kind"]) == ("", "", "failed")
    (blocker,) = [b for b in briefs.list_briefs() if b.severity == "blocker"]
    assert res.dispatch_id in blocker.title
