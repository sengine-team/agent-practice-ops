"""Run Sprawl and test-audit and turn their JSON into findings."""

from __future__ import annotations

import json
import shutil
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeGuard

from agent_ops.prebrief_repo import CommandResult, default_run, find_test_audit

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.prebrief_repo import CommandRunner

SPRAWL_COMMAND = "agent-practice-sprawl"
SPRAWL_TOML = "agent-practice-sprawl.toml"
SourceStatus = Literal["pass", "fail", "skipped"]


@dataclass(frozen=True)
class Finding:
    """One pass/fail result from Sprawl, test-audit, or the audit itself."""

    source: str
    severity: Literal["fail", "warn"]
    identity: str
    detail: str


def fail_finding(source: str, identity: str, detail: str) -> Finding:
    return Finding(source, "fail", identity, detail)


def _isjson_object(value: object) -> TypeGuard[dict[str, object]]:
    # JSON object keys are strings. This narrows the decoder boundary.
    return isinstance(value, dict)


def json_object(value: object) -> dict[str, object] | None:
    if _isjson_object(value):
        return value
    return None


def _object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _rows(value: object) -> list[dict[str, object]] | None:
    if not _object_list(value):
        return None
    rows: list[dict[str, object]] = []
    for item in value:
        if not _isjson_object(item):
            return None
        rows.append(item)
    return rows


def _text(row: dict[str, object], key: str) -> str:
    value = row.get(key)
    if isinstance(value, str) or type(value) is int:
        return str(value)
    return ""


def deadline_runner(run: CommandRunner, deadline: float) -> CommandRunner:
    """Stop starting commands once ``deadline`` has passed."""

    def limited(argv: Sequence[str], *, cwd: Path, timeout: float) -> CommandResult:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return CommandResult(124, "", "timed out", timed_out=True)
        return run(argv, cwd=cwd, timeout=min(timeout, remaining))

    return limited


def write_stable_receipt(
    path: Path, before: str | None, after: str | None, payload: str
) -> None:
    """Write a receipt only when the tree still matches ``before``."""
    if before is None or before != after:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")
    except OSError:
        return


def _sprawl_findings(
    result: CommandResult,
) -> tuple[SourceStatus, tuple[Finding, ...], bool]:
    if result.timed_out:
        return (
            "fail",
            (
                fail_finding(
                    "sprawl", "timeout", "agent-practice-sprawl check timed out"
                ),
            ),
            True,
        )
    try:
        raw: object = json.loads(result.stdout)
    except json.JSONDecodeError:
        detail = result.stderr.strip() or "agent-practice-sprawl returned invalid JSON"
        return "fail", (fail_finding("sprawl", "output", detail[:300]),), False
    body = json_object(raw)
    rows = _rows(body.get("findings")) if body is not None else None
    if rows is None:
        return (
            "fail",
            (
                fail_finding(
                    "sprawl",
                    "output",
                    "agent-practice-sprawl returned an invalid report",
                ),
            ),
            False,
        )
    findings = [
        fail_finding(
            "sprawl", _text(row, "identity") or _text(row, "kind"), _text(row, "detail")
        )
        for row in rows
        if _text(row, "severity") == "fail"
    ]
    if result.returncode != 0 and not findings:
        findings.append(
            fail_finding(
                "sprawl", "exit", f"agent-practice-sprawl exited {result.returncode}"
            )
        )
    status: SourceStatus = "fail" if findings else "pass"
    return status, tuple(findings), False


def run_sprawl(
    root: Path, run: CommandRunner, seconds: float, *, trust_receipt: bool
) -> tuple[SourceStatus, tuple[Finding, ...], bool]:
    if not (root / SPRAWL_TOML).is_file():
        return "skipped", (), False
    if trust_receipt:
        return "pass", (), False
    command = SPRAWL_COMMAND if run is not default_run else shutil.which(SPRAWL_COMMAND)
    if command is None:
        return (
            "fail",
            (
                fail_finding(
                    "sprawl", SPRAWL_COMMAND, "agent-practice-sprawl is not on PATH"
                ),
            ),
            False,
        )
    result = run(
        (command, "check", "--no-update", "--format", "json", "--root", str(root)),
        cwd=root,
        timeout=seconds,
    )
    return _sprawl_findings(result)


def _audit_rows(result: CommandResult) -> tuple[SourceStatus, tuple[Finding, ...]]:
    if result.timed_out:
        return "fail", (
            fail_finding("test-audit", "timeout", "test_audit.py timed out"),
        )
    try:
        raw: object = json.loads(result.stdout)
    except json.JSONDecodeError:
        detail = result.stderr.strip() or "test_audit.py returned invalid JSON"
        return "fail", (fail_finding("test-audit", "output", detail[:300]),)
    body = json_object(raw)
    rows = _rows(body.get("findings")) if body is not None else None
    if rows is None:
        return "fail", (
            fail_finding(
                "test-audit", "output", "test_audit.py returned an invalid report"
            ),
        )
    findings = tuple(
        fail_finding(
            "test-audit",
            f"{_text(row, 'path')}:{_text(row, 'line')}:{_text(row, 'kind')}",
            _text(row, "detail"),
        )
        for row in rows
    )
    if result.returncode != 0 and not findings:
        findings = (
            fail_finding(
                "test-audit", "exit", f"test_audit.py exited {result.returncode}"
            ),
        )
    status: SourceStatus = "fail" if findings or result.returncode != 0 else "pass"
    return status, findings


def run_test_audit(
    root: Path, changed: Sequence[str], run: CommandRunner, seconds: float
) -> tuple[SourceStatus, tuple[Finding, ...]]:
    script = find_test_audit(root, run)
    if script is None or not changed:
        return "skipped", ()
    result = run(
        (sys.executable, str(script), "--json", *changed),
        cwd=root,
        timeout=seconds,
    )
    return _audit_rows(result)
