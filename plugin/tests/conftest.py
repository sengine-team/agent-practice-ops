"""Make the plugin's scripts folder importable and block live herdr/collie/codex in tests."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS = str(Path(__file__).parents[1] / "scripts")
_TOOLS = ("herdr", "collie", "agent-quota", "agent-practice-quota-select", "codex")
if SCRIPTS not in sys.path:
    sys.path.append(SCRIPTS)


@pytest.fixture(scope="session", autouse=True)
def _block_live_host_tools(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep pytest and mutmut isolated from the launching Agent Ops session."""
    from agent_ops.runs import SESSION_ENVS

    host = "HERDR_ENV HERDR_WORKSPACE_ID HERDR_PANE_ID CLAUDECODE CODEX_SANDBOX"
    host += " ANTIGRAVITY_AGENT ANTIGRAVITY_CONVERSATION_ID GROK_SESSION_ID GROK_CLI"
    bindings = (*SESSION_ENVS, *host.split())
    for name in tuple(os.environ):
        if name in bindings or name.startswith(("AGENT_OPS_", "AGENT_RUNS_")):
            del os.environ[name]
    stub_dir = tmp_path_factory.mktemp("blocked-bin")
    for name in _TOOLS:
        stub = stub_dir / name
        body = ""
        if name == "agent-quota":
            body = "if [ \"$*\" = 'override show --json --no-refresh' ]; then echo '{\"active\":false}'; exit 0; fi\n"
        _ = stub.write_text(
            f"#!/bin/sh\n{body}echo '{name} blocked in pytest' >&2\nexit 127\n"
        )
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    os.environ["AGENT_RUNS_NO_TICK"] = "1"
    os.environ["XDG_STATE_HOME"] = str(tmp_path_factory.mktemp("xdg-state"))
    os.environ["XDG_CONFIG_HOME"] = str(tmp_path_factory.mktemp("xdg-config"))
    os.environ["AGENT_OPS_TMP_ROOT"] = str(tmp_path_factory.mktemp("agent-ops-tmp"))
    os.environ["PATH"] = f"{stub_dir}{os.pathsep}{os.environ.get('PATH', '')}"


@pytest.fixture(autouse=True)
def _isolate_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each test a clean XDG state dir and clear inherited AGENT_OPS_STATE_DIR."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)


@pytest.fixture(autouse=True)
def _codex_hooks_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Codex launches see every hook trusted unless a test replaces this check."""
    from agent_ops import codex_fallback
    from agent_ops.codex_hook_gate import HookCheck

    monkeypatch.setattr(
        codex_fallback, "check_pane", lambda *_a: (HookCheck(), Path.cwd())
    )
