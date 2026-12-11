"""Run Sprawl and test-audit before a build worker files a completion brief."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops.prebrief_repo import (
    changed_files,
    default_run,
    filesystem_root,
    git_root,
    marker_tracked,
    tree_fingerprint,
)
from agent_ops.prebrief_sources import (
    Finding,
    SourceStatus,
    deadline_runner,
    fail_finding,
    json_object,
    run_sprawl,
    run_test_audit,
    write_stable_receipt,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from agent_ops.prebrief_repo import CommandRunner


class _Subcommands(Protocol):
    """The argparse subcommand registrar ``agent-ops`` passes in."""

    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser:
        """Add one subcommand and return its parser."""
        ...


MARKER = ".claude/agent-ops-prebrief-audit.local"
ENV_OPT_IN = "AGENT_OPS_PREBRIEF_AUDIT"
CLI_SECONDS = 120.0
HOOK_SPRAWL_SECONDS = 4.0
HOOK_TEST_SECONDS = 2.0
HOOK_LIMIT_SECONDS = 8.0
STOP_DEADLINE: ContextVar[float] = ContextVar(
    "prebrief_stop_deadline", default=math.inf
)
_MAX_SHOWN = 20
_OPT_IN = frozenset({"1", "true", "yes"})


@dataclass(frozen=True)
class Report:
    """The structured result a worker fixes before filing a completion brief."""

    passed: bool
    findings: tuple[Finding, ...]
    changed_files: tuple[str, ...]
    sprawl: SourceStatus
    test_audit: SourceStatus
    sprawl_timed_out: bool = False


@dataclass(frozen=True)
class AuditOptions:
    """Timeouts and whether this run may record a Sprawl receipt."""

    sprawl_seconds: float = CLI_SECONDS
    test_seconds: float = CLI_SECONDS
    save_receipt: bool = False
    trust_sprawl_receipt: bool = False


def _runner(run: CommandRunner | None) -> CommandRunner:
    return default_run if run is None else run


def _state_dir() -> Path:
    override = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "agent-ops"


def _receipt_path(root: Path) -> Path:
    digest = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return _state_dir() / "prebrief" / f"{digest}.json"


def _load_receipt(root: Path) -> dict[str, object] | None:
    try:
        raw: object = json.loads(_receipt_path(root).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return json_object(raw)


def receipt_sprawl_passes(
    root: Path, run: CommandRunner, deadline: float = math.inf
) -> bool:
    """Whether a full check recorded a Sprawl pass for this exact tree."""
    stored = _load_receipt(root)
    if stored is None or stored.get("sprawl") != "pass":
        return False
    digest = tree_fingerprint(root, run, deadline)
    return digest is not None and stored.get("fingerprint") == digest


def _save_receipt(
    root: Path,
    report: Report,
    run: CommandRunner,
    before: str | None,
    deadline: float,
) -> None:
    if report.sprawl != "pass" or report.sprawl_timed_out:
        return
    digest = tree_fingerprint(root, run, deadline)
    payload = json.dumps(
        {
            "fingerprint": digest,
            "sprawl": report.sprawl,
            "test_audit": report.test_audit,
        }
    )
    write_stable_receipt(_receipt_path(root), before, digest, payload)


def audit(
    root: Path,
    options: AuditOptions | None = None,
    *,
    run: CommandRunner | None = None,
    deadline: float = math.inf,
) -> Report:
    """Audit ``root`` and return pass/fail findings for the changed files."""
    chosen = AuditOptions() if options is None else options
    runner = _runner(run)
    before = tree_fingerprint(root, runner, deadline) if chosen.save_receipt else None
    listed = changed_files(root, runner)
    findings: list[Finding] = []
    files: tuple[str, ...] = ()
    if listed is None:
        findings.append(fail_finding("prebrief", "git", "could not list changed files"))
    else:
        files = listed
    sprawl, sprawl_findings, timed_out = run_sprawl(
        root, runner, chosen.sprawl_seconds, trust_receipt=chosen.trust_sprawl_receipt
    )
    test_status, test_findings = run_test_audit(
        root, files, runner, chosen.test_seconds
    )
    findings.extend(sprawl_findings)
    findings.extend(test_findings)
    report = Report(
        passed=not any(item.severity == "fail" for item in findings),
        findings=tuple(findings),
        changed_files=files,
        sprawl=sprawl,
        test_audit=test_status,
        sprawl_timed_out=timed_out,
    )
    if chosen.save_receipt:
        _save_receipt(root, report, runner, before, deadline)
    return report


def _opted_in(cwd: str, environ: Mapping[str, str], run: CommandRunner) -> bool:
    if environ.get(ENV_OPT_IN, "").strip().lower() in _OPT_IN:
        return True
    root = filesystem_root(cwd)
    if root is None:
        return False
    marker = root / MARKER
    if not marker.is_file():
        return False
    return not marker_tracked(root, MARKER, run)


def format_reason(report: Report) -> str:
    """The Stop-hook text that tells the worker what failed."""
    lines = [
        "Pre-brief audit failed. Fix these findings, then run "
        "`agent-ops check-worker` before filing a completion brief."
    ]
    fails = [item for item in report.findings if item.severity == "fail"]
    lines.extend(
        f"{item.source} {item.identity}: {item.detail}" for item in fails[:_MAX_SHOWN]
    )
    extra = len(fails) - _MAX_SHOWN
    if extra > 0:
        lines.append(f"{extra} more finding(s).")
    return "\n".join(lines)


def format_text(report: Report) -> str:
    """The human-readable check-worker report."""
    state = "pass" if report.passed else "fail"
    lines = [
        f"prebrief audit: {state}",
        f"sprawl: {report.sprawl}",
        f"test-audit: {report.test_audit}",
        f"changed files: {len(report.changed_files)}",
    ]
    lines.extend(
        f"fail {item.source} {item.identity}: {item.detail}"
        for item in report.findings
        if item.severity == "fail"
    )
    return "\n".join(lines)


def report_payload(report: Report) -> dict[str, object]:
    """The JSON object ``check-worker --json`` prints."""
    return {
        "passed": report.passed,
        "sprawl": report.sprawl,
        "test_audit": report.test_audit,
        "changed_files": list(report.changed_files),
        "findings": [
            {
                "source": item.source,
                "severity": item.severity,
                "identity": item.identity,
                "detail": item.detail,
            }
            for item in report.findings
        ],
    }


def stop_reason(
    cwd: str,
    environ: Mapping[str, str],
    *,
    run: CommandRunner | None = None,
) -> str:
    """Block text for an opted-in Stop, or empty when the audit passes."""
    deadline = STOP_DEADLINE.get()
    runner = deadline_runner(_runner(run), deadline)
    if not _opted_in(cwd, environ, runner):
        return ""
    root = git_root(cwd, runner)
    if root is None:
        return (
            "Pre-brief audit failed. The worktree could not be resolved. "
            "Run `agent-ops check-worker` before filing a completion brief."
        )
    options = AuditOptions(
        sprawl_seconds=HOOK_SPRAWL_SECONDS,
        test_seconds=HOOK_TEST_SECONDS,
        trust_sprawl_receipt=receipt_sprawl_passes(root, runner, deadline),
    )
    report = audit(root, options, run=runner, deadline=deadline)
    if report.passed:
        return ""
    return format_reason(report)


def add_parser(sub: _Subcommands) -> None:
    """Register ``check-worker`` on the agent-ops command line."""
    check = sub.add_parser(
        "check-worker", help="audit Sprawl and tests before a completion brief"
    )
    _ = check.add_argument("--root", default="", help="worktree to audit")
    _ = check.add_argument("--json", dest="json_out", action="store_true")


def _attr_text(args: object, name: str) -> str:
    value: object = getattr(args, name, "")
    return value if isinstance(value, str) else ""


def cmd_args(args: object, cwd: str) -> int:
    """Run check-worker from the parsed agent-ops namespace."""
    root_text = _attr_text(args, "root")
    root = Path(root_text) if root_text else Path(cwd)
    flag: object = getattr(args, "json_out", False)
    return cmd_check_worker(root, json_out=flag is True)


def cmd_check_worker(root: Path, *, json_out: bool = False) -> int:
    """Run the audit, save a Sprawl receipt, and return 0 on pass."""
    if not root.is_dir():
        print(f"No directory {root}.", file=sys.stderr)
        return 2
    report = audit(root, AuditOptions(save_receipt=True))
    text = (
        json.dumps(report_payload(report), indent=2)
        if json_out
        else format_text(report)
    )
    print(text)
    return 0 if report.passed else 1
