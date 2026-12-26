"""Importing the hook entry loads only the guard modules, not the CLI graph."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import agent_ops
import pytest
from agent_ops.hook import handle

SCRIPTS = Path(__file__).parents[1] / "scripts"
_PROBE = (
    "import json, sys; import agent_ops.hook; "
    "print(json.dumps(sorted(m for m in sys.modules if m.startswith('agent_ops'))))"
)
# Each was loaded at import time before the hook import was made lazy.
_HEAVY = (
    "agent_ops.cli",
    "agent_ops.token_usage",
    "agent_ops.token_usage_store",
    "agent_ops.dispatch_cli",
    "agent_ops.dispatch_gate",
    "agent_ops.desk_ready",
    "agent_ops.desk_wake",
    "agent_ops.oversee",
    "agent_ops.collide",
    "agent_ops.rotation_stop",
    "agent_ops.decision_records",
    "agent_ops.merge_holds",
    "agent_ops.fleet",
    "agent_ops.wake",
    "agent_ops.message",
)


@pytest.fixture(scope="module")
def loaded() -> set[str]:
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=SCRIPTS,
        capture_output=True,
        text=True,
        check=True,
    )
    names: list[str] = json.loads(done.stdout)
    return set(names)


@pytest.mark.parametrize("module", _HEAVY)
def test_hook_import_skips_heavy_module(loaded: set[str], module: str) -> None:
    assert module not in loaded


def test_hook_import_stays_small(loaded: set[str]) -> None:
    assert len(loaded) <= 45, sorted(loaded)


_EVENT_PROBE = (
    "import io, json, sys; from agent_ops.hook import main; "
    "out, sys.stdout = sys.stdout, io.StringIO(); main([sys.argv[1]]); "
    "sys.stdout = out; "
    "print(json.dumps(sorted(m for m in sys.modules if m.startswith('agent_ops.'))))"
)
# Module ceilings for one event of a session with no run, about three above the
# measured count. Raise one only when the event's own path needs the modules.
_CEILINGS = {
    "PreToolUse": 58,
    "PostToolUse": 43,
    "UserPromptSubmit": 64,
    "Stop": 75,
    "SessionStart": 52,
}


@pytest.mark.parametrize(("event", "ceiling"), _CEILINGS.items())
def test_event_loads_only_what_it_needs(
    tmp_path: Path, event: str, ceiling: int
) -> None:
    payload: dict[str, object] = {"session_id": "s1", "cwd": str(tmp_path)}
    if event.endswith("ToolUse"):
        payload |= {"tool_name": "Bash", "tool_input": {"command": "ls"}}
    if event == "UserPromptSubmit":
        payload["prompt"] = "hi"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "AGENT_RUNS_HOOK_HOST": "claude",
        "AGENT_RUNS_NO_TICK": "1",
    }
    done = subprocess.run(
        [sys.executable, "-c", _EVENT_PROBE, event],
        cwd=SCRIPTS,
        env=env,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    names: list[str] = json.loads(done.stdout)
    assert "agent_ops.cli" not in names
    assert len(names) <= ceiling, names
    log = list((tmp_path / "state").rglob("*.jsonl"))
    assert not any("hook-error" in path.read_text() for path in log)


ENTRY = Path("hooks/common/hook.py")
# CI names its Python 3.15 here, so the lazy cases fail there instead of skipping.
LAZY_ENV = "TEST_LAZY_PYTHON"
_HAS_LAZY = (
    "import sys; sys.exit(1) if sys.version_info < (3, 15) else print(sys.executable)"
)
# Standard library modules no tool call needs, with what each brings along.
_UNUSED_STDLIB = {
    "tempfile",  # shutil, random and the archive codecs
    "shutil",
    "random",
    "subprocess",  # threading, selectors, signal
    "sqlite3",
    "zoneinfo",
    "logging",
    "argparse",
}
# The same, once nothing loads before its first use.
_UNUSED_WHEN_LAZY = _UNUSED_STDLIB | {"hashlib", "secrets", "inspect", "datetime"}
# Agent Ops modules on Python 3.15, about three above the measured count.
_LAZY_CEILINGS = {
    "PreToolUse": 34,
    "PostToolUse": 22,
    "UserPromptSubmit": 25,
    "Stop": 36,
}


def _resolve_lazy(python: str | None) -> str | None:
    found = shutil.which(python) if python else None
    if not found:
        return None
    done = subprocess.run(
        [found, "-c", _HAS_LAZY],
        capture_output=True,
        text=True,
        check=False,
    )
    resolved = done.stdout.strip()
    return resolved if done.returncode == 0 and resolved else None


def _find_lazy_python(required: str | None) -> str:
    """A Python that can put off imports. ``required``, when set, must be one."""
    if required is not None:
        resolved = _resolve_lazy(required)
        if resolved is None:
            pytest.fail(f"{LAZY_ENV}={required!r} is not Python 3.15 or later")
        return resolved
    on_path = (
        shutil.which(name, path=folder)
        for name in ("python3.15", "python3")
        for folder in os.get_exec_path()
    )
    for python in (sys.executable, *on_path):
        resolved = _resolve_lazy(python)
        if resolved is not None:
            return resolved
    pytest.skip("needs Python 3.15 or later")


@pytest.fixture(scope="module")
def lazy_python() -> str:
    return _find_lazy_python(os.environ.get(LAZY_ENV))


@pytest.mark.parametrize("required", ["", "/missing/python3.15"])
def test_a_required_lazy_python_is_never_skipped(required: str) -> None:
    with pytest.raises(pytest.fail.Exception):
        _ = _find_lazy_python(required)


def test_the_required_lazy_python_reaches_the_tests(tmp_path: Path) -> None:
    """The test setup clears Agent Ops variables; this one has to survive it."""
    case = f"{Path(__file__)}::test_entry_denies_when_lazy"
    ran = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            f"--basetemp={tmp_path / 'inner'}",
            case,
        ],
        cwd=SCRIPTS.parents[1],
        env={**os.environ, LAZY_ENV: "/missing/python3.15"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 1, ran.stdout
    assert "is not Python 3.15 or later" in ran.stdout


def test_linux_ci_requires_a_lazy_python() -> None:
    workflow = SCRIPTS.parents[1] / ".github/workflows/ci.yml"
    steps = workflow.read_text(encoding="utf-8").split("\n      - name: ")
    (step,) = [text for text in steps if text.startswith("Pytest\n")]
    assert f"{LAZY_ENV}=" in step


def _run_entry(
    python: str,
    plugin: Path,
    home: Path,
    event: str,
    *flags: str,
    stdin: str | None = None,
    **environ: str,
) -> subprocess.CompletedProcess[str]:
    payload = {
        "session_id": "s1",
        "cwd": str(home),
        "prompt": "hi",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    return subprocess.run(
        [python, *flags, str(plugin / ENTRY), event],
        cwd=home,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "AGENT_RUNS_HOOK_HOST": "claude",
            "AGENT_RUNS_NO_TICK": "1",
            **environ,
        },
        input=json.dumps(payload) if stdin is None else stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def _loaded_by_entry(python: str, home: Path, event: str) -> set[str]:
    """Every module the shipped entry file loads on a session's second call."""
    _ = _run_entry(python, SCRIPTS.parent, home, event)
    done = _run_entry(python, SCRIPTS.parent, home, event, "-X", "importtime")
    lines = done.stderr.splitlines()
    return {ln.rpartition("|")[2].strip() for ln in lines if "import time:" in ln}


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse"])
def test_tool_call_skips_unused_stdlib(tmp_path: Path, event: str) -> None:
    unused = _UNUSED_STDLIB
    if event == "PreToolUse":
        unused = unused - {"random"}  # secrets, in the preemption store
    assert not _loaded_by_entry(sys.executable, tmp_path, event) & unused


@pytest.mark.parametrize(("event", "ceiling"), _LAZY_CEILINGS.items())
def test_entry_loads_modules_on_first_use(
    tmp_path: Path, lazy_python: str, event: str, ceiling: int
) -> None:
    names = _loaded_by_entry(lazy_python, tmp_path, event)
    ours = sorted(name for name in names if name.startswith("agent_ops."))
    assert "agent_ops.hook" in ours
    assert len(ours) <= ceiling, ours
    assert not names & _UNUSED_WHEN_LAZY


def _broken_copy(tmp_path: Path, module: str, text: str | None) -> Path:
    plugin = tmp_path / "plugin"
    skip = shutil.ignore_patterns("__pycache__")
    for name in ("scripts", "hooks"):
        _ = shutil.copytree(SCRIPTS.parent / name, plugin / name, ignore=skip)
    target = plugin / "scripts/agent_ops" / f"{module}.py"
    if text is None:
        target.unlink()
    else:
        _ = target.write_text(text)
    return plugin


_BROKEN_MODULES = pytest.mark.parametrize(
    "module",
    ["hook", "ops_telemetry", "decide", "config", "hosts", "isolation", "permissions"],
)
_BREAKAGES = pytest.mark.parametrize(
    "text",
    [None, "def broken(:\n", "raise NameError('x')\n"],
    ids=["missing", "syntax", "raises"],
)


def _assert_fails_open(done: subprocess.CompletedProcess[str]) -> None:
    assert done.returncode == 0
    assert not done.stdout
    assert done.stderr.startswith("agent-ops: cannot load the hook: ")


@_BROKEN_MODULES
@_BREAKAGES
def test_broken_install_fails_open(
    tmp_path: Path, module: str, text: str | None
) -> None:
    plugin = _broken_copy(tmp_path, module, text)
    _assert_fails_open(_run_entry(sys.executable, plugin, tmp_path, "PreToolUse"))


@_BROKEN_MODULES
@_BREAKAGES
def test_broken_install_fails_open_when_lazy(
    tmp_path: Path, lazy_python: str, module: str, text: str | None
) -> None:
    plugin = _broken_copy(tmp_path, module, text)
    _assert_fails_open(_run_entry(lazy_python, plugin, tmp_path, "PreToolUse"))


@pytest.mark.parametrize("stdin", ["{", "[]"])
def test_a_crash_says_why_on_stderr(tmp_path: Path, stdin: str) -> None:
    done = _run_entry(
        sys.executable, SCRIPTS.parent, tmp_path, "PreToolUse", stdin=stdin
    )
    assert done.returncode == 0
    assert not done.stdout
    assert done.stderr.startswith("agent-ops: the hook failed: ")


def test_entry_denies_when_lazy(tmp_path: Path, lazy_python: str) -> None:
    done = _run_entry(
        lazy_python,
        SCRIPTS.parent,
        tmp_path,
        "PreToolUse",
        stdin=json.dumps(
            {
                "session_id": "s1",
                "cwd": str(tmp_path),
                "tool_name": "Write",
                "tool_input": {"file_path": str(tmp_path / "x"), "content": "x"},
            }
        ),
        AGENT_OPS_DISPATCH_ID="d1",
        AGENT_OPS_MODE="investigate",
    )
    assert done.returncode == 0
    assert not done.stderr
    reply = json.loads(done.stdout)["hookSpecificOutput"]
    assert reply["permissionDecision"] == "deny"


def test_denial_stands_when_a_later_check_cannot_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(agent_ops, "guards", raising=False)
    monkeypatch.setitem(sys.modules, "agent_ops.guards", None)
    payload = {
        "session_id": "s1",
        "cwd": str(tmp_path),
        "tool_name": "Write",
        "tool_input": {"file_path": str(tmp_path / "x"), "content": "x"},
    }
    environ = {"AGENT_OPS_DISPATCH_ID": "d1", "AGENT_OPS_MODE": "investigate"}

    reply = handle("claude", "PreToolUse", payload, environ=environ, now=0.0)

    assert '"deny"' in reply
