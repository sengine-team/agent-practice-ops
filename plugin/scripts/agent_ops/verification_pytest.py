"""Run a plan's pytest nodes as one batch and judge each node."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

from agent_ops.verification_scratch import (
    CheckResult,
    Outcome,
    clip,
    command,
    stopped_by_limit,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.verification_scratch import Clock, Scratch


def _pytest_argv(checkout: Path) -> list[str]:
    if importlib.util.find_spec("pytest") is not None:
        return [sys.executable, "-m", "pytest"]
    if (checkout / "uv.lock").is_file() and shutil.which("uv"):
        return ["uv", "run", "--locked", "pytest"]
    return [sys.executable, "-m", "pytest"]


def _missing_nodes(output: str, nodes: list[str]) -> set[str]:
    missing: set[str] = set()
    for line in output.splitlines():
        _, found, rest = line.partition("not found: ")
        if not found:
            continue
        named = rest.strip()
        missing.update(n for n in nodes if named == n or named.endswith(f"/{n}"))
    return missing


def _node_passed(output: str, node: str) -> bool:
    seen = False
    for line in output.splitlines():
        status, _, rest = line.partition(" ")
        item = rest.split(" - ", 1)[0].strip()
        if item != node and not item.startswith((f"{node}[", f"{node}::")):
            continue
        if status not in {"PASSED", "FAILED", "ERROR", "SKIPPED", "XFAIL", "XPASS"}:
            continue
        seen = True
        if status != "PASSED":
            return False
    return seen


def run_pytest(
    nodes: list[str], scratch: Scratch, clock: Clock
) -> dict[str, CheckResult]:
    if not nodes:
        return {}
    if (waiter := shutil.which("wait-for-cpu")) is not None:
        _ = subprocess.run(
            [waiter], env=scratch.env(), check=False, capture_output=True
        )
    results: dict[str, CheckResult] = {}
    pending = list(dict.fromkeys(nodes))
    base = [*_pytest_argv(scratch.checkout), "-q", "-rA", "-p", "no:cacheprovider"]
    while pending:
        code, output, seconds = command([*base, *pending], scratch, clock.budget())
        missing: set[str] = _missing_nodes(output, pending) if code == 4 else set()
        for node in sorted(missing):
            results[node] = CheckResult(
                "pytest", node, "fail", code, clip(output), seconds
            )
        pending = [n for n in pending if n not in missing]
        if missing:
            continue
        for node in pending:
            passed = code is not None and _node_passed(output, node)
            outcome: Outcome = "pass" if passed else "fail"
            results[node] = CheckResult(
                "pytest",
                node,
                outcome,
                code,
                clip(output),
                seconds,
                stopped_by_limit(code, output),
            )
        break
    return results
