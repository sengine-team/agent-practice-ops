"""Run a contract's checks in a scratch checkout with an empty scratch HOME."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.verification_pytest import run_pytest
from agent_ops.verification_receipt import last_verdicts
from agent_ops.verification_scratch import (
    CheckResult,
    Clock,
    Limits,
    clip,
    command,
    stopped_by_limit,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.verification_checks import Check
    from agent_ops.verification_contract import UnitContract
    from agent_ops.verification_scratch import Scratch


def _cli(check: Check, scratch: Scratch, clock: Clock) -> CheckResult:
    argv = [str(scratch.checkout / check.argv[0]), *check.argv[1:]]
    code, output, seconds = command(argv, scratch, clock.budget())
    passed = code == check.exit and check.expect in output
    return CheckResult(
        "cli",
        " ".join(check.argv),
        "pass" if passed else "fail",
        code,
        clip(output),
        seconds,
        stopped_by_limit(code, output),
    )


def _live(check: Check, binary: Path, scratch: Scratch, clock: Clock) -> CheckResult:
    argv = [str(binary), *check.argv[1:]]
    # A live check has its own limit: earlier checks must not use it up.
    code, output, seconds = command(argv, scratch, clock.limits.check_seconds)
    passed = code == check.exit and check.expect in output
    return CheckResult(
        "live",
        " ".join(check.argv),
        "pass" if passed else "fail",
        code,
        clip(output),
        seconds,
        stopped_by_limit(code, output),
    )


def _single(
    check: Check, scratch: Scratch, clock: Clock, live_binary: Path | None
) -> CheckResult:
    if check.kind == "path":
        found = (scratch.checkout / check.path).exists()
        return CheckResult("path", check.path, "pass" if found else "fail")
    if check.kind == "cli":
        return _cli(check, scratch, clock)
    if check.kind == "live" and live_binary is not None:
        return _live(check, live_binary, scratch, clock)
    target = " ".join(check.argv) if check.kind == "live" else check.reviewer
    return CheckResult(check.kind, target, "not-run")


def owed_before(
    history: list[dict[str, object]], mode: str, commit: str
) -> dict[str, str]:
    """A live run answers to its own commit's live receipts, a sha run to all."""
    if mode == "live":
        history = [
            r for r in history if r.get("mode") == mode and r.get("commit") == commit
        ]
    return last_verdicts(history)


def run_checks(
    units: tuple[UnitContract, ...],
    scratch: Scratch,
    limits: Limits,
    *,
    live_binary: Path | None = None,
) -> dict[str, tuple[CheckResult, ...]]:
    """Run each runnable check; pytest nodes run as one batch for the plan."""
    clock = Clock(limits)
    nodes = [c.node for u in units for c in u.checks if c.kind == "pytest"]
    batch = run_pytest(nodes, scratch, clock)
    return {
        unit.id: tuple(
            batch[c.node]
            if c.kind == "pytest"
            else _single(c, scratch, clock, live_binary)
            for c in unit.checks
        )
        for unit in units
    }
