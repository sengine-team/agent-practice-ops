from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import pytest
from _dispatch_helpers import fake_herdr as _fake_herdr
from agent_ops import (
    cleanup,
    codex_fallback,
    dispatch_cli,
    dispatch_context,
    dispatch_worker,
    plugin_scope,
    plugin_scope_catalog,
    plugin_scope_launch,
)
from agent_ops.cli_parallel import perm_spec
from agent_ops.codex_hook_gate import HookCheck
from agent_ops.commands import CommandResult


def _repo(tmp_path: Path, marker: str) -> Path:
    repo = tmp_path / marker
    repo.mkdir()
    _ = (repo / ".git").mkdir()
    name, body = {
        "rust": ("Cargo.toml", '[package]\nname = "app"\n'),
        "cpp": ("CMakeLists.txt", "project(app)\n"),
        "web": ("package.json", '{"name":"app"}\n'),
        "python": ("pyproject.toml", "[project]\nname = 'app'\n"),
        "docs": ("README.md", "# docs\n"),
    }[marker]
    _ = (repo / name).write_text(body, encoding="utf-8")
    return repo


def _claude(home: Path, plugins: dict[str, bool]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"enabledPlugins": plugins})
    _ = (home / "settings.json").write_text(body, encoding="utf-8")


def _codex(home: Path, plugins: dict[str, bool]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    rows = "".join(
        f'[plugins."{pid}"]\nenabled = {"true" if on else "false"}\n'
        for pid, on in plugins.items()
    )
    _ = (home / "config.toml").write_text(rows, encoding="utf-8")


def _scope(
    kind: str,
    extra: tuple[str, ...],
    repo: Path,
    profile: str = "",
    remote: bool = False,
) -> tuple[str, ...]:
    args = (kind, extra, "build", repo, profile, "d-test", remote)
    return plugin_scope_launch.scope_launch_args(plugin_scope_launch.ScopeLaunch(*args))


_CASES = (
    ("investigate", "python", "investigate"),
    ("review", "rust", "investigate"),
    ("garden", "python", "docs-only"),
    ("release", "python", "release"),
    ("build", "python", "python-build"),
    ("build", "rust", "rust-build"),
    ("build", "cpp", "cpp-build"),
    ("build", "web", "web-build"),
    ("build", "docs", "docs-only"),
    ("oversee", "python", "oversee"),
    ("route", "python", "oversee"),
)


@pytest.mark.parametrize(("mode", "marker", "expected"), _CASES)
def test_select_profile_from_mode_and_fingerprint(
    tmp_path: Path, mode: str, marker: str, expected: str
) -> None:
    assert plugin_scope.select_profile(mode, _repo(tmp_path, marker)) == expected


def test_profile_override_cli_and_keep_set(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "python")
    assert plugin_scope.select_profile("build", repo, "investigate") == "investigate"
    assert plugin_scope.select_profile("investigate", repo, "full") == "full"
    with pytest.raises(ValueError, match="profile"):
        _ = plugin_scope.select_profile("build", repo, "tiny")
    cmd = argparse.ArgumentParser()
    dispatch_cli.configure_dispatch_parser(cmd, ("claude", "codex", "grok", "agy"))
    args = cmd.parse_args(["repo", "task", "--profile", "full"])
    assert dispatch_worker.options_from_args(args, perm_spec).profile == "full"
    catalog = {"agent-ops@l": True, "writing-python@l": True, "outlook@l": True}
    scoped = plugin_scope.claude_plugin_map("python-build", catalog)
    assert scoped == {"agent-ops@l": True, "writing-python@l": True, "outlook@l": False}


def test_claude_and_codex_scope_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, state = tmp_path / "claude", tmp_path / "state"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    plugins = {"agent-ops@l": True, "writing-python@l": True, "outlook@l": True}
    _claude(home, plugins)
    ids = ("agent-ops@local", "writing-python@local", "outlook@local")
    _codex(tmp_path / "codex", dict.fromkeys((*ids, "agent-ops@local-deadbeef"), True))
    repo = _repo(tmp_path, "python")
    args = _scope("claude", ("--model", "sonnet"), repo)
    settings = Path(args[args.index("--settings") + 1])
    payload = json.loads(settings.read_text(encoding="utf-8"))
    assert args[:2] == ("--model", "sonnet")
    assert str(settings).startswith(str(state))
    assert payload["enabledPlugins"]["outlook@l"] is False
    assert payload["enabledPlugins"]["writing-python@l"] is True
    overrides = [
        item for item in _scope("codex", ("-m", "gpt-6.2-sol"), repo) if item != "-c"
    ]
    assert "plugins.outlook@local.enabled=false" in overrides
    assert "plugins.writing-python@local.enabled=false" not in overrides
    assert "plugins.agent-ops@local-deadbeef.enabled=false" not in overrides
    assert all('"' not in item for item in overrides)
    claude = ("--settings", "/tmp/custom.json")
    codex = ("-c", "plugins.outlook@local.enabled=false")
    assert _scope("claude", claude, repo) == claude
    assert _scope("codex", codex, repo) == codex
    extra = ("--model", "demo")
    assert _scope("grok", extra, repo) == extra
    assert _scope("agy", extra, repo) == extra
    assert _scope("claude", extra, repo, "full") == extra
    assert _scope("codex", extra, repo, "full") == extra
    assert _scope("claude", extra, repo, remote=True) == extra


def test_live_cached_and_unreadable_catalogs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _claude(home / ".claude", {"outlook@local": True})
    _codex(tmp_path / "codex", {"outlook@local": True})
    stub = tmp_path / "bin"
    stub.mkdir()
    body = '#!/bin/sh\necho \'[{"id":"cc-plugin-privacy@builtin","enabled":true}]\'\n'
    _ = (stub / "claude").write_text(body, encoding="utf-8")
    (stub / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub}:{os.environ['PATH']}")
    cache = tmp_path / "codex/plugins/cache/openai-curated-remote/superpowers"
    cache.mkdir(parents=True)
    repo = _repo(tmp_path, "python")
    settings = Path(_scope("claude", (), repo)[-1])
    payload = json.loads(settings.read_text(encoding="utf-8"))
    assert payload["enabledPlugins"]["cc-plugin-privacy@builtin"] is False
    flag = "plugins.superpowers@openai-curated-remote.enabled=false"
    assert flag in _scope("codex", (), repo)
    _ = (stub / "claude").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    with pytest.raises(plugin_scope_launch.CatalogError, match="plugin"):
        _ = _scope("claude", (), repo)
    bad = tmp_path / "claude-bad"
    bad.mkdir()
    path = bad / "settings.json"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(bad))

    def boom() -> None:
        with pytest.raises(plugin_scope_launch.CatalogError, match=r"settings\.json"):
            _ = _scope("claude", (), repo)

    for body in ("{", '{"enabledPlugins":[]}'):
        _ = path.write_text(body, encoding="utf-8")
        boom()
    _ = path.write_bytes(b"\xff\xfe")
    boom()
    _ = path.write_text("{}", encoding="utf-8")
    path.chmod(0)
    boom()
    path.chmod(0o644)
    cache = tmp_path / "codex/plugins/cache"
    cache.chmod(0)
    with pytest.raises(plugin_scope_launch.CatalogError, match="cache"):
        _ = _scope("codex", (), repo)
    cache.chmod(0o755)


def test_dispatch_start_fallback_env_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, "python")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _claude(tmp_path / "claude", {"outlook@local": True})
    _codex(tmp_path / "codex", {"outlook@local": True})

    def start(kind: str) -> list[str]:
        calls: list[list[str]] = []
        opts = dispatch_worker.DispatchOptions(str(repo), "logs", "investigate", kind)
        result = dispatch_worker.dispatch_worker(opts, runner=_fake_herdr(calls))
        assert not result.error
        return next(cmd for cmd in calls if cmd[:2] == ["agent", "start"])

    claude = start("claude")
    settings = Path(claude[claude.index("--settings") + 1])
    payload = json.loads(settings.read_text(encoding="utf-8"))
    assert payload["enabledPlugins"]["outlook@local"] is False
    assert "plugins.outlook@local.enabled=false" in start("codex")
    monkeypatch.setattr(
        codex_fallback, "check_pane", lambda *_a: (HookCheck(untrusted=("hook",)), repo)
    )
    picker = tmp_path / "bin" / "agent-practice-quota-select"
    picker.parent.mkdir()
    body = '#!/bin/sh\necho \'{"kind":"claude"}\'\n'
    _ = picker.write_text(body, encoding="utf-8")
    picker.chmod(picker.stat().st_mode | 0o111)
    monkeypatch.setenv("PATH", f"{picker.parent}:{os.environ['PATH']}")
    fallback = start("codex")
    assert fallback[fallback.index("--kind") + 1] == "claude"
    assert "--settings" in fallback
    assert "plugins.outlook@local.enabled=false" not in fallback
    launch = plugin_scope_launch.ScopeLaunch(
        "claude", (), "build", repo, "", "d-env", environ={"HOME": str(tmp_path / "p")}
    )
    assert "--settings" in plugin_scope_launch.scope_launch_args(launch)
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "ops-state"))
    assert str(tmp_path / "ops-state") in _scope("claude", (), repo)[-1]
    monkeypatch.setattr(codex_fallback, "check_pane", lambda *_a: (HookCheck(), repo))
    panes = iter(("w1:p1", "w1:p2"))
    monkeypatch.setattr(
        dispatch_context, "open_pane", lambda *_a: ("w1", next(panes), "")
    )
    _ = (tmp_path / "claude/settings.json").write_text("{", encoding="utf-8")
    calls: list[list[str]] = []
    inner = _fake_herdr(calls)

    def late(argv: list[str]) -> CommandResult:
        args = list(argv)
        starts = [cmd for cmd in calls if cmd[:2] == ["agent", "start"]]
        kind = starts[-1][starts[-1].index("--kind") + 1] if starts else ""
        hook = args[:2] == ["agent", "read"] and kind == "codex"
        if args[:2] == ["pane", "get"] or hook:
            calls.append(args)
            pane = json.dumps({"result": {"pane": {"cwd": str(repo)}}})
            return CommandResult(0, pane if args[1] == "get" else "hooks need review\n")
        return inner(args)

    opts = dispatch_worker.DispatchOptions(str(repo), "logs", "investigate", "codex")
    result = dispatch_worker.dispatch_worker(opts, runner=late)
    assert result.error
    assert ["pane", "close", "w1:p2"] in calls
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)
    stale = tmp_path / "state/agent-ops/plugin-scope/d-old-claude.json"
    stale.parent.mkdir(parents=True, exist_ok=True)
    _ = stale.write_text("{}\n", encoding="utf-8")
    stamp = time.time() - 40 * 86400.0
    os.utime(stale, (stamp, stamp))
    clean = cleanup.CleanupOptions(False, True, state_dir=stale.parents[1])
    _ = cleanup.run_cleanup(clean)
    assert not stale.exists()


def _claude_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> Path:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    stub, calls = tmp_path / "bin", tmp_path / "calls"
    stub.mkdir()
    body = f"#!/bin/sh\necho x >>'{calls}'\ncalls=$(wc -l <'{calls}')\n{script}\n"
    _ = (stub / "claude").write_text(body, encoding="utf-8")
    (stub / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub}:{os.environ['PATH']}")
    monkeypatch.setattr(plugin_scope_catalog, "CLAUDE_LIST_PAUSE", 0.0)
    return calls


def test_claude_listing_retries_a_slow_first_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _claude_stub(
        tmp_path,
        monkeypatch,
        '[ "$calls" -gt 1 ] || exec sleep 30\necho \'[{"id":"a@b","enabled":true}]\'',
    )
    monkeypatch.setattr(plugin_scope_catalog, "CLAUDE_LIST_TIMEOUTS", (0.5, 10.0))
    got = plugin_scope_catalog.live_claude_catalog(
        {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}
    )
    assert got == {"a@b": True}
    assert calls.read_text(encoding="utf-8").count("x") == 2


@pytest.mark.parametrize(
    ("body", "cause"),
    [
        ("echo broken >&2\nexit 3", r"exit 3: broken"),
        ("exec sleep 30", r"exit 124: claude: no answer in 0\.5s"),
    ],
)
def test_claude_listing_error_names_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, cause: str
) -> None:
    _ = _claude_stub(tmp_path, monkeypatch, body)
    monkeypatch.setattr(plugin_scope_catalog, "CLAUDE_LIST_TIMEOUTS", (0.5,))
    with pytest.raises(plugin_scope_launch.CatalogError, match=cause):
        _ = plugin_scope_catalog.live_claude_catalog(
            {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}
        )


def test_claude_listing_gives_up_after_its_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _claude_stub(tmp_path, monkeypatch, "echo broken >&2\nexit 1")
    with pytest.raises(plugin_scope_launch.CatalogError, match=r"3 attempts.*broken"):
        _ = plugin_scope_catalog.live_claude_catalog(
            {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}
        )
    assert calls.read_text(encoding="utf-8").count("x") == 3
    assert sum(plugin_scope_catalog.CLAUDE_LIST_TIMEOUTS) <= 60


def test_claude_listing_ignores_an_open_parent_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pipe runner leaves stdin open; the listing must not wait on it."""
    _ = _claude_stub(
        tmp_path, monkeypatch, 'cat >/dev/null\necho \'[{"id":"a@b","enabled":false}]\''
    )
    monkeypatch.setattr(plugin_scope_catalog, "CLAUDE_LIST_TIMEOUTS", (5.0,))
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        got = plugin_scope_catalog.live_claude_catalog(
            {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}
        )
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)
    assert got == {"a@b": False}
