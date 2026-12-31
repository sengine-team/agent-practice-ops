"""Regression coverage for the preloaded recurring tick runner."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import host_os, tick_runner

# macOS starts a new interpreter per step instead; see the last test.
forks = pytest.mark.skipif(host_os.DARWIN, reason="only Linux preloads and forks")

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import NoReturn


@forks
def test_steps_run_in_order_and_preserve_the_last_status(tmp_path: Path) -> None:
    record = tmp_path / "steps"

    def command(argv: Sequence[str]) -> int:
        with record.open("a", encoding="utf-8") as stream:
            _ = stream.write(" ".join(sys.argv[1:]) + "\n")
        return 4 if argv == ("two",) else 0

    results = tick_runner.run_steps(
        (tick_runner.Step("one", ("one",)), tick_runner.Step("two", ("two",))),
        command,
    )
    assert record.read_text(encoding="utf-8").splitlines() == ["one", "two"]
    assert [(result.outcome, result.code) for result in results] == [
        ("exit", 0),
        ("exit", 4),
    ]
    assert all(result.elapsed_ms >= 0 for result in results)
    assert all(result.cpu_ms >= 0 for result in results)
    assert all(result.max_rss_kib > 0 for result in results)


@forks
def test_signalled_child_is_reported() -> None:
    def command(_argv: Sequence[str]) -> int:
        os.kill(os.getpid(), signal.SIGTERM)
        return 0

    (result,) = tick_runner.run_steps((tick_runner.Step("term", ("term",)),), command)
    assert (result.outcome, result.code) == ("signal", 143)
    assert "step=term outcome=signal code=143" in tick_runner._line(result)


def test_division_report_remains_the_only_suppressed_step() -> None:
    hidden = [step.name for step in tick_runner.STEPS if step.discard_output]
    assert hidden == ["divisions"]


@forks
def test_preload_once_and_preserve_schedule(tmp_path: Path) -> None:
    record = tmp_path / "schedule"
    scripts = Path(tick_runner.__file__).resolve().parents[1]
    probe = (
        "from pathlib import Path\n"
        "from agent_ops import tick_runner\n"
        f"record = Path({str(record)!r})\n"
        "loads = []\n"
        "def command(argv):\n"
        "    with record.open('a', encoding='utf-8') as s:\n"
        "        s.write(' '.join(argv) + '\\n')\n"
        "    return 3 if argv[0] == 'clean' else 0\n"
        "def load():\n"
        "    loads.append(1)\n"
        "    return command\n"
        "assert tick_runner.main(load) == 0\n"
        "assert loads == [1]\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        env={**os.environ, "PYTHONPATH": str(scripts)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert record.read_text(encoding="utf-8").splitlines() == [
        "codex-hook-incidents",
        "executor-recovery",
        "decisions tick",
        "tick-schedule",
        "clean --include-done",
        "dispatch-queue drain",
        "layout --no-home",
        "divisions --report --refresh",
        "handoff deliver --timed",
    ]


def test_macos_runs_each_step_in_a_new_interpreter_without_forking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    record = tmp_path / "schedule"
    launcher = tmp_path / "launcher.py"
    _ = launcher.write_text(
        "import sys\n"
        f"with open({str(record)!r}, 'a') as stream:\n"
        "    print(*sys.argv[1:], file=stream)\n"
        "print('ran', sys.argv[1])\n"
        "raise SystemExit(3 if sys.argv[1] == 'handoff' else 0)\n",
        encoding="utf-8",
    )

    def forbidden() -> NoReturn:
        pytest.fail("macOS must not preload or fork")

    assert tick_runner.LAUNCHER.is_file()
    monkeypatch.setattr(host_os, "DARWIN", True)
    monkeypatch.setattr(tick_runner, "LAUNCHER", launcher)
    monkeypatch.setattr(os, "fork", forbidden)

    assert tick_runner.main(forbidden) == 3
    assert record.read_text(encoding="utf-8").splitlines() == [
        " ".join(step.argv) for step in tick_runner.STEPS
    ]
    out = capfd.readouterr().out
    assert "ran handoff" in out
    assert "ran divisions" not in out
