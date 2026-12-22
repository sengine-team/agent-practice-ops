"""Opt-in, entry-to-exit process samples. Never capture arguments or payloads."""

from __future__ import annotations

import contextlib
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator

_PARENT: ContextVar[str] = ContextVar("invocation", default="")
# Match only these tick invocations. Never write raw arguments to the sampler.
TICK_COMMANDS: dict[tuple[str, ...], str] = {
    ("executor-recovery",): "executor-recovery",
    ("decisions", "tick"): "decisions-tick",
    ("dispatch-queue", "drain"): "dispatch-queue-drain",
    ("layout", "--no-home"): "layout-no-home",
    ("divisions", "--report", "--refresh"): "divisions-report",
    ("handoff", "deliver"): "handoff-deliver",
}
OPERATIONS = {
    "hook": {
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "SubagentStop",
        "SessionEnd",
        "PreCompact",
        "PostToolUseFailure",
        "Notification",
    },
    "cli": {"start", "status", "dispatch", "queue", "oversee", "dashboard", "tick"},
    "job": {
        *TICK_COMMANDS.values(),
        "tick-schedule",
        "tick-dispatches",
        "consolidate",
        "clean",
        "codex-hook-incidents",
    },
    "tick-step": {"integrate", "dispatch-pass"},
}
SOURCES = {"claude", "codex", "grok", "unknown", "agent-ops"}


@dataclass
class Result:
    code: int | None = None
    failed: bool = False


@contextlib.contextmanager
def measure(kind: str, op: str, source: str = "agent-ops") -> Generator[Result]:
    result = Result()
    if os.environ.get("AGENT_OPS_TELEMETRY") != "1" or op not in OPERATIONS.get(
        kind, set()
    ):
        yield result
        return
    try:
        import resource
        import secrets

        invocation = _PARENT.get() or secrets.token_hex(8)
        start = time.time_ns()
        mono = time.monotonic_ns()
        before = resource.getrusage(resource.RUSAGE_SELF)
    except Exception as exc:
        import logging

        diagnostic = RuntimeError(type(exc).__name__).with_traceback(exc.__traceback__)
        logging.getLogger(__name__).debug(
            "Sample initialization failed", exc_info=diagnostic
        )
        yield result
        return
    token = _PARENT.set(invocation)
    completed = False
    try:
        yield result
        completed = True
    finally:
        _PARENT.reset(token)
        with contextlib.suppress(Exception):
            after = resource.getrusage(resource.RUSAGE_SELF)
            elapsed = time.monotonic_ns() - mono
            from agent_ops import host_os
            from agent_ops.telemetry_store import append

            append(
                {
                    "v": 1,
                    "op": op,
                    "kind": kind,
                    "source": source if source in SOURCES else "unknown",
                    "division": "unknown",
                    "start_ns": start,
                    "elapsed_ns": elapsed,
                    "start_mono_ns": mono,
                    "user_us": round(1e6 * (after.ru_utime - before.ru_utime)),
                    "sys_us": round(1e6 * (after.ru_stime - before.ru_stime)),
                    "peak_rss_kib": None
                    if kind == "tick-step"
                    else host_os.peak_rss_kib(after),
                    "status": "error"
                    if not completed or result.failed or result.code
                    else "ok",
                    "exit_code": result.code,
                    "invocation": invocation,
                }
            )
