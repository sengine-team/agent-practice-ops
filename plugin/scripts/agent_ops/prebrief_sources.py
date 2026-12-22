"""Run Sprawl and test-audit and turn their JSON into findings."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.prebrief_repo import CommandResult, CommandRunner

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


def _report_rows(
    result: CommandResult, source: str
) -> list[dict[str, object]] | Finding:
    if result.timed_out:
        return fail_finding(source, "timeout", f"{source} timed out")
    try:
        raw: object = json.loads(result.stdout)
    except json.JSONDecodeError:
        detail = result.stderr.strip() or f"{source} returned invalid JSON"
        return fail_finding(source, "output", detail[:300])
    body = json_object(raw)
    rows = _rows(body.get("findings")) if body is not None else None
    if rows is None:
        return fail_finding(source, "output", f"{source} returned an invalid report")
    return rows


def _sprawl_findings(
    result: CommandResult,
) -> tuple[SourceStatus, tuple[Finding, ...], bool]:
    rows = _report_rows(result, "sprawl")
    if isinstance(rows, Finding):
        return "fail", (rows,), result.timed_out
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
    import shutil

    command = shutil.which(SPRAWL_COMMAND)
    if command is None:
        finding = fail_finding(
            "sprawl", SPRAWL_COMMAND, f"{SPRAWL_COMMAND} is not on PATH"
        )
        return "fail", (finding,), False
    result = run(
        (command, "check", "--no-update", "--format", "json", "--root", str(root)),
        cwd=root,
        timeout=seconds,
    )
    return _sprawl_findings(result)


def _audit_rows(result: CommandResult) -> tuple[SourceStatus, tuple[Finding, ...]]:
    rows = _report_rows(result, "test-audit")
    if isinstance(rows, Finding):
        return "fail", (rows,)
    findings = tuple(
        fail_finding(
            "test-audit",
            f"{_text(row, 'path')}:{_text(row, 'line')}:{_text(row, 'kind')}",
            _text(row, "detail"),
        )
        for row in rows
    )
    if result.returncode and not findings:
        findings = (
            fail_finding("test-audit", "exit", f"auditor exited {result.returncode}"),
        )
    status: SourceStatus = "fail" if findings else "pass"
    return status, findings


def run_test_audit(
    root: Path, changed: Sequence[str], run: CommandRunner, seconds: float
) -> tuple[SourceStatus, tuple[Finding, ...]]:
    from agent_ops.prebrief_discovery import find_test_audit, test_candidate

    script = find_test_audit(root, run)
    if script is not None and script.name == "audit_tests.py":
        changed = [
            name
            for name in changed
            if not (root / name).is_symlink() and test_candidate(root, Path(name))
        ]
    if script is None or not changed:
        return "skipped", ()
    result = run(
        (sys.executable, str(script), "--json", "--", *changed),
        cwd=root,
        timeout=seconds,
    )
    return _audit_rows(result)
