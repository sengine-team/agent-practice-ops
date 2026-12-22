"""Regression coverage for the preloaded recurring tick runner."""

from __future__ import annotations

import os
import signal
import sys
from typing import TYPE_CHECKING

from agent_ops import tick_runner

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path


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


def test_preload_once_and_preserve_schedule(tmp_path: Path) -> None:
    record = tmp_path / "schedule"
    loads: list[int] = []

    def command(argv: Sequence[str]) -> int:
        with record.open("a", encoding="utf-8") as stream:
            _ = stream.write(" ".join(argv) + "\n")
        return 3 if argv[0] == "clean" else 0

    def load() -> Callable[[Sequence[str]], int]:
        loads.append(1)
        return command

    assert tick_runner.main(load) == 0
    assert loads == [1]
    assert record.read_text().splitlines() == [
        "codex-hook-incidents",
        "executor-recovery",
        "decisions tick",
        "tick-schedule",
        "clean --include-done",
        "dispatch-queue drain",
        "layout --no-home",
        "divisions --report --refresh",
        "handoff deliver",
    ]
