"""Run the recurring tick commands from one preloaded Python process."""

from __future__ import annotations

import os
import resource
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import host_os
from agent_ops.tick_memory import Memory

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


@dataclass(frozen=True)
class Step:
    """A tick command and whether its command output is intentionally hidden."""

    name: str
    argv: tuple[str, ...]
    discard_output: bool = False


@dataclass(frozen=True)
class Result:
    """One child result, suitable for a short systemd journal line."""

    step: str
    outcome: str
    code: int
    elapsed_ms: int
    cpu_ms: int
    max_rss_kib: int
    memory: str = ""


STEPS = (
    Step("codex_hook_incidents", ("codex-hook-incidents",)),
    Step("executor_recovery", ("executor-recovery",)),
    Step("decisions", ("decisions", "tick")),
    Step("tick_schedule", ("tick-schedule",)),
    Step("clean", ("clean", "--include-done")),
    Step("dispatch_queue", ("dispatch-queue", "drain")),
    Step("layout", ("layout", "--no-home")),
    Step("divisions", ("divisions", "--report", "--refresh"), discard_output=True),
    Step("handoff", ("handoff", "deliver", "--timed")),
)
LAUNCHER = Path(__file__).resolve().parents[1] / "agent-ops"


def _milliseconds(value: float) -> int:
    return round(value * 1000)


def _result(
    step: Step,
    status: int,
    elapsed: float,
    usage: resource.struct_rusage,
    memory: Memory | None,
) -> Result:
    code = os.waitstatus_to_exitcode(status)
    outcome = "exit" if code >= 0 else "signal"
    return Result(
        step.name,
        outcome,
        code if code >= 0 else 128 - code,
        _milliseconds(elapsed),
        _milliseconds(usage.ru_utime + usage.ru_stime),
        host_os.peak_rss_kib(usage),
        memory.fields() if memory else "",
    )


def _line(result: Result) -> str:
    return (
        f"agent_ops_tick step={result.step} outcome={result.outcome} "
        f"code={result.code} elapsed_ms={result.elapsed_ms} "
        f"cpu_ms={result.cpu_ms} max_rss_kib={result.max_rss_kib}{result.memory}"
    )


def _spawn(step: Step) -> int:
    """Start a step in a new interpreter; macOS cannot safely fork a preloaded one."""
    quiet = (1, 2) if step.discard_output else ()
    return os.posix_spawn(
        sys.executable,
        [sys.executable, str(LAUNCHER), *step.argv],
        os.environ,
        file_actions=[
            (os.POSIX_SPAWN_OPEN, fd, os.devnull, os.O_WRONLY, 0) for fd in quiet
        ],
    )


def _run_step(step: Step, command: Callable[[Sequence[str]], int] | None) -> Result:
    started = time.monotonic()
    memory = Memory.start()
    pid = _spawn(step) if command is None else os.fork()
    if pid == 0 and command is not None:
        previous_argv = sys.argv
        try:
            sys.argv = ["agent-ops", *step.argv]
            if step.discard_output:
                with Path(os.devnull).open("w", encoding="utf-8") as sink:
                    _ = os.dup2(sink.fileno(), sys.stdout.fileno())
                    _ = os.dup2(sink.fileno(), sys.stderr.fileno())
                    code = command(step.argv)
            else:
                code = command(step.argv)
            _ = sys.stdout.flush()
            _ = sys.stderr.flush()
        except Exception as exc:
            import logging

            diagnostic = RuntimeError(type(exc).__name__).with_traceback(
                exc.__traceback__
            )
            logging.getLogger(__name__).debug("Tick step crashed", exc_info=diagnostic)
            print(
                f"Tick {step.name} failed: {type(exc).__name__}",
                file=sys.stderr,
                flush=True,
            )
            code = 70
        finally:
            sys.argv = previous_argv
        os._exit(code)
    if memory:
        memory.observe(pid)
    while True:
        try:
            _, status, usage = os.wait4(pid, 0)
            return _result(step, status, time.monotonic() - started, usage, memory)
        except InterruptedError:
            continue


def run_steps(
    steps: Sequence[Step], command: Callable[[Sequence[str]], int] | None
) -> list[Result]:
    """Run sequential, isolated child commands and return their resource samples."""
    results: list[Result] = []
    for step in steps:
        result = _run_step(step, command)
        results.append(result)
        print(_line(result), file=sys.stderr, flush=True)
    return results


def main(load: Callable[[], Callable[[Sequence[str]], int]]) -> int:
    """Import once, then fork each command from a single-threaded process.

    macOS skips the import and starts each command in a new interpreter.
    """
    if host_os.DARWIN:
        return run_steps(STEPS, None)[-1].code
    started = time.monotonic()
    memory = Memory.start()
    before = resource.getrusage(resource.RUSAGE_SELF)
    command = None
    try:
        command = load()
        if sum(1 for _ in Path("/proc/self/task").iterdir()) != 1:
            command = None
    except Exception as exc:
        import logging

        diagnostic = RuntimeError(type(exc).__name__).with_traceback(exc.__traceback__)
        logging.getLogger(__name__).debug("Tick preload failed", exc_info=diagnostic)
        print(f"Tick preload failed: {type(exc).__name__}", file=sys.stderr)
        command = None
    after = resource.getrusage(resource.RUSAGE_SELF)
    preload = Result(
        "preload",
        "error" if command is None else "exit",
        70 if command is None else 0,
        _milliseconds(time.monotonic() - started),
        _milliseconds(
            after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        ),
        host_os.peak_rss_kib(after),
        memory.fields() if memory else "",
    )
    print(_line(preload), file=sys.stderr, flush=True)
    if command is None:
        return preload.code
    return run_steps(STEPS, command)[-1].code
