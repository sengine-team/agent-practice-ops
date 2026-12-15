"""Trusting owner-local plugins' shipped Codex hooks, and the launch-time hook check."""

from __future__ import annotations

import contextlib
import json
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, codex_fallback, codex_trust_cli
from agent_ops.codex_app_server import AppServerError
from agent_ops.codex_hook_gate import check_launch_hooks
from agent_ops.codex_hook_trust import trust_shipped_hooks
from agent_ops.codex_local_plugins import (
    NotLocalPlugin,
    local_plugin,
    local_plugin_ids,
)
from agent_ops.codex_plugin_tree import ShippedPlugin, shipped_hooks
from agent_ops.jsontypes import JsonObject
from test_codex_hook_trust import FakeServer

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PID = "docs@docs-local"
HOOKS = {
    "hooks": {
        "SessionStart": [
            {"hooks": [{"command": 'python3 "${CLAUDE_PLUGIN_ROOT}/g.py"'}]}
        ],
        "Stop": [{"hooks": [{"command": 'python3 "${CLAUDE_PLUGIN_ROOT}/g.py" --x'}]}],
    }
}


@dataclass(frozen=True)
class Setup:
    """A Codex home with one local marketplace, its source and its installed cache."""

    home: Path
    source: Path
    cache: Path


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(json.dumps(data), encoding="utf-8")


def _setup(tmp_path: Path, *, plugin_path: str = "./plugins/docs") -> Setup:
    market = tmp_path / "market"
    _write(
        market / ".agents/plugins/marketplace.json",
        {
            "plugins": [
                {"name": "docs", "source": {"source": "local", "path": plugin_path}}
            ]
        },
    )
    source = market / "plugins/docs"
    _write(source / ".codex-plugin/plugin.json", {"name": "docs"})
    _write(source / "hooks/hooks.json", HOOKS)
    _ = (source / "g.py").write_text("print(1)\n")
    home = tmp_path / "codex"
    home.mkdir()
    _ = (home / "config.toml").write_text(
        f'[marketplaces.docs-local]\nsource_type = "local"\nsource = "{market}"\n\n'
        '[marketplaces.remote]\nsource_type = "git"\nsource = "https://x"\n\n'
        f'[plugins."{PID}"]\nenabled = true\n\n'
        '[plugins."off@docs-local"]\nenabled = false\n\n'
        '[plugins."r@remote"]\nenabled = true\n',
        encoding="utf-8",
    )
    cache = home / "plugins/cache/docs-local/docs/1.0"
    _ = shutil.copytree(source, cache)
    return Setup(home, source, cache)


def _listed(setup: Setup, status: str = "modified") -> list[JsonObject]:
    plugin = local_plugin(PID, setup.home)
    return [
        JsonObject(
            key=key,
            pluginId=PID,
            source="plugin",
            sourcePath=str(setup.cache / "hooks/hooks.json"),
            command=command.replace("${CLAUDE_PLUGIN_ROOT}", str(setup.cache)),
            currentHash="sha256:d/sha256:c",
            trustStatus=status,
        )
        for key, command in shipped_hooks(plugin).items()
    ]


def test_local_plugin_reads_marketplace_and_default_hooks_file(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    plugin = local_plugin(PID, setup.home)
    assert plugin == ShippedPlugin(PID, setup.source.resolve(), "hooks/hooks.json")
    assert sorted(shipped_hooks(plugin)) == [
        f"{PID}:hooks/hooks.json:session_start:0:0",
        f"{PID}:hooks/hooks.json:stop:0:0",
    ]


def test_named_hooks_file_is_used(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    _write(
        setup.source / ".codex-plugin/plugin.json",
        {"hooks": "./hooks/codex/hooks.json"},
    )
    assert local_plugin(PID, setup.home).hooks_file == "hooks/codex/hooks.json"


@pytest.mark.parametrize(
    ("plugin_id", "reason"),
    [
        ("r@remote", "not a local marketplace"),
        ("nope@absent", "not a local marketplace"),
        ("gone@docs-local", "does not list gone"),
        ("no-market", "not name@marketplace"),
    ],
)
def test_non_local_plugins_are_refused(
    tmp_path: Path, plugin_id: str, reason: str
) -> None:
    setup = _setup(tmp_path)
    with pytest.raises(NotLocalPlugin, match=reason):
        _ = local_plugin(plugin_id, setup.home)


def test_plugin_path_outside_the_marketplace_is_refused(tmp_path: Path) -> None:
    setup = _setup(tmp_path, plugin_path="../elsewhere")
    with pytest.raises(NotLocalPlugin, match="not a path inside"):
        _ = local_plugin(PID, setup.home)


def test_folder_others_can_write_is_refused(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    setup.source.chmod(0o777)
    with pytest.raises(NotLocalPlugin, match="writable by others"):
        _ = local_plugin(PID, setup.home)


def test_hooks_file_outside_the_plugin_is_refused(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    _write(setup.source / ".codex-plugin/plugin.json", {"hooks": "../../x.json"})
    with pytest.raises(NotLocalPlugin, match="hooks file"):
        _ = local_plugin(PID, setup.home)


def test_local_plugin_ids_lists_enabled_local_plugins_only(tmp_path: Path) -> None:
    assert local_plugin_ids(_setup(tmp_path).home) == [PID]


def test_trusts_another_plugins_hooks_when_cache_equals_source(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    server = FakeServer(_listed(setup))
    report = trust_shipped_hooks(server, local_plugin(PID, setup.home))
    assert not report.problems
    assert len(report.trusted) == 2


def test_cache_that_differs_from_source_is_refused(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    _ = (setup.cache / "g.py").write_text("print('changed')\n")
    server = FakeServer(_listed(setup))
    report = trust_shipped_hooks(server, local_plugin(PID, setup.home))
    assert any("differs from" in p for p in report.problems)
    assert not server.writes


def test_trusted_hooks_over_a_moved_source_are_stale_not_failures(
    tmp_path: Path,
) -> None:
    setup = _setup(tmp_path)
    _ = (setup.source / "g.py").write_text("print('newer')\n")
    server = FakeServer(_listed(setup, status="trusted"))
    report = trust_shipped_hooks(server, local_plugin(PID, setup.home))
    assert not report.problems
    assert len(report.stale) == 2
    assert not server.writes


def test_bytecode_written_into_the_cache_does_not_refuse(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    (setup.cache / "__pycache__").mkdir()
    _ = (setup.cache / "__pycache__/g.cpython-313.pyc").write_bytes(b"\0bytecode")
    _ = (setup.cache / "stray.pyc").write_bytes(b"\0")
    server = FakeServer(_listed(setup))
    assert not trust_shipped_hooks(server, local_plugin(PID, setup.home)).problems


def _connect(server: FakeServer) -> contextlib.AbstractContextManager[FakeServer]:
    return contextlib.nullcontext(server)


def test_launch_check_retrusts_local_plugin_hooks(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    server = FakeServer(_listed(setup))
    check = check_launch_hooks(tmp_path, lambda: _connect(server), setup.home)
    assert check.ok
    assert len(check.retrusted) == 2


@pytest.mark.parametrize("plugin_can_retrust", [True, False])
def test_launch_brief_matches_the_remaining_hook_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin_can_retrust: bool
) -> None:
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    setup = _setup(tmp_path)
    project = JsonObject(
        key=f"{tmp_path}/.codex/hooks.json:stop:0:0",
        source="project",
        trustStatus="untrusted",
    )
    server = FakeServer([*_listed(setup), project])
    if not plugin_can_retrust:
        _ = (setup.cache / "g.py").write_text("print(2)\n")
    check = check_launch_hooks(tmp_path, lambda: _connect(server), setup.home)
    _ = codex_fallback.file_brief(check, tmp_path)
    summary = briefs.list_briefs("demo")[0].summary
    assert str(project["key"]) in summary
    assert "review the project hooks with /hooks in Codex" in summary
    assert ("reinstall the plugin" in summary) == (not plugin_can_retrust)
    assert ("trust-codex-hooks" in summary) == (not plugin_can_retrust)


def test_launch_check_retrusts_only_owner_session_start_hooks(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    path = setup.home / "hooks.json"
    _write(path, HOOKS)
    user = JsonObject(
        key=f"{path}:session_start:0:0",
        source="user",
        sourcePath=str(path),
        command=HOOKS["hooks"]["SessionStart"][0]["hooks"][0]["command"],
        currentHash="sha256:u",
        trustStatus="modified",
        enabled=True,
    )
    stop = JsonObject(user)
    stop["key"] = f"{path}:stop:0:0"
    remote = JsonObject(
        key="r@remote:hooks/hooks.json:stop:0:0",
        pluginId="r@remote",
        source="plugin",
        trustStatus="untrusted",
    )
    off = JsonObject(key="off", source="user", trustStatus="untrusted", enabled=False)
    server = FakeServer([*_listed(setup, "trusted"), user, stop, remote, off])
    check = check_launch_hooks(tmp_path, lambda: _connect(server), setup.home)
    assert not check.ok
    assert check.retrusted == (str(user["key"]),)
    assert check.untrusted == (str(stop["key"]), str(remote["key"]))
    assert any("r@remote" in r for r in check.refused)
    assert len(server.writes) == 1


def test_launch_check_reports_an_unreachable_app_server(tmp_path: Path) -> None:
    @contextlib.contextmanager
    def broken() -> Iterator[FakeServer]:
        raise AppServerError("codex app-server exited")
        yield FakeServer([])

    check = check_launch_hooks(tmp_path, broken)
    assert not check.ok
    assert "codex app-server exited" in check.error


def _cli_server(
    monkeypatch: pytest.MonkeyPatch, setup: Setup, server: FakeServer
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(setup.home))
    monkeypatch.setattr(codex_trust_cli, "CodexAppServer", lambda: _connect(server))


def test_cli_trusts_a_named_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _setup(tmp_path)
    server = FakeServer(_listed(setup))
    _cli_server(monkeypatch, setup, server)
    assert codex_trust_cli.cmd(dry_run=False, plugins=[PID]) == 0
    assert capsys.readouterr().out.count("trusted docs@docs-local") == 2


def test_cli_all_local_dry_run_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _setup(tmp_path)
    server = FakeServer(_listed(setup))
    _cli_server(monkeypatch, setup, server)
    assert codex_trust_cli.cmd(dry_run=True, all_local=True) == 0
    assert "would trust" in capsys.readouterr().out
    assert not server.writes


def test_cli_refuses_a_remote_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _setup(tmp_path)
    server = FakeServer(_listed(setup))
    _cli_server(monkeypatch, setup, server)
    assert codex_trust_cli.cmd(dry_run=False, plugins=["r@remote"]) == 1
    assert "Only owner-local plugins" in capsys.readouterr().out
    assert not server.writes


def test_hooks_file_others_can_write_is_refused(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    (setup.source / "hooks/hooks.json").chmod(0o666)
    with pytest.raises(NotLocalPlugin, match="writable by others"):
        _ = local_plugin(PID, setup.home)


def test_folder_between_marketplace_and_plugin_others_can_write_is_refused(
    tmp_path: Path,
) -> None:
    setup = _setup(tmp_path)
    setup.source.parent.chmod(0o777)
    with pytest.raises(NotLocalPlugin, match="writable by others"):
        _ = local_plugin(PID, setup.home)


def test_disabled_hook_that_fails_checks_does_not_block_the_rest(
    tmp_path: Path,
) -> None:
    setup = _setup(tmp_path)
    listed = _listed(setup)
    listed[0]["command"], listed[0]["enabled"] = "python3 other.py", False
    report = trust_shipped_hooks(FakeServer(listed), local_plugin(PID, setup.home))
    assert not report.problems
    assert report.trusted == [str(listed[1]["key"])]


def test_launch_check_refuses_an_unreadable_plugin_and_keeps_going(
    tmp_path: Path,
) -> None:
    setup = _setup(tmp_path)
    (setup.source / "hooks/hooks.json").unlink()
    server = FakeServer(_listed_from(setup))
    check = check_launch_hooks(tmp_path, lambda: _connect(server), setup.home)
    assert not check.ok
    assert not check.error
    assert any(PID in r for r in check.refused)


def _listed_from(setup: Setup) -> list[JsonObject]:
    hooks = ShippedPlugin(PID, setup.cache, "hooks/hooks.json")
    return [
        JsonObject(key=key, pluginId=PID, source="plugin", trustStatus="untrusted")
        for key in shipped_hooks(hooks)
    ]


def test_cli_all_local_with_no_local_plugins_trusts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _setup(tmp_path)
    _ = (setup.home / "config.toml").write_text("", encoding="utf-8")
    server = FakeServer([])
    _cli_server(monkeypatch, setup, server)
    assert codex_trust_cli.cmd(dry_run=False, all_local=True) == 0
    assert "trusted nothing" in capsys.readouterr().out
    assert not server.writes


def test_cli_all_local_user_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        ("plug", False, 0, "trusted", 2),
        ("user", False, 0, "trusted", 1),
        ("user", True, 0, "would trust", 0),
        ("chmod", False, 1, "writable by others", 0),
        ("cmd", False, 1, "command differs", 0),
    ]
    for idx, (case, dry, rc, msg, writes) in enumerate(rows):
        setup = _setup(tmp_path / str(idx))
        if case != "plug":
            _ = (setup.home / "config.toml").write_text("", encoding="utf-8")
        p = setup.home / "hooks.json"
        _ = p.write_text('{"hooks":{"SessionStart":[{"hooks":[{"command":"q"}]}]}}')
        cmd = "bad" if case == "cmd" else "q"
        h = JsonObject(key=f"{p}:session_start:0:0", command=cmd, sourcePath=str(p))
        h.update(
            source="user", enabled=True, currentHash="sha256:a", trustStatus="modified"
        )
        if case == "chmod":
            p.chmod(0o666)
        server = FakeServer([*(_listed(setup) if case == "plug" else []), h])
        _cli_server(monkeypatch, setup, server)
        assert codex_trust_cli.cmd(dry_run=dry, all_local=True) == rc
        assert msg in capsys.readouterr().out
        assert len(server.writes) == writes
