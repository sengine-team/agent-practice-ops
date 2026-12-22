"""Audit Sprawl, tests, and install receipts before worker completion."""

from __future__ import annotations

import json
import math
import sys
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops.prebrief_repo import (
    changed_files,
    deadline_runner,
    default_run,
    filesystem_root,
    git_root,
    git_stdout,
    marker_tracked,
    merge_base,
)
from agent_ops.prebrief_sources import (
    Finding,
    SourceStatus,
    fail_finding,
    run_sprawl,
    run_test_audit,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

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


def audit(
    root: Path,
    options: AuditOptions | None = None,
    *,
    run: CommandRunner = default_run,
    deadline: float = math.inf,
) -> Report:
    """Audit ``root`` and return pass/fail findings for the changed files."""
    chosen = AuditOptions() if options is None else options
    from agent_ops.prebrief_receipt import tree_fingerprint, write_stable_receipt

    before = tree_fingerprint(root, run, deadline) if chosen.save_receipt else None
    listed = changed_files(root, run)
    findings: list[Finding] = []
    files: tuple[str, ...] = ()
    if listed is None:
        findings.append(fail_finding("prebrief", "git", "could not list changed files"))
    else:
        files = listed
    from agent_ops.prebrief_merge import merge_conflicts

    conflicts = merge_conflicts(root, run)
    if conflicts is None:
        findings.append(
            fail_finding(
                "prebrief",
                "merge",
                "could not test merge against the integration branch",
            )
        )
    elif conflicts:
        findings.append(
            fail_finding(
                "prebrief",
                "merge",
                "conflicts with the integration branch: " + ", ".join(conflicts),
            )
        )
    sprawl, sprawl_findings, timed_out = run_sprawl(
        root, run, chosen.sprawl_seconds, trust_receipt=chosen.trust_sprawl_receipt
    )
    test_status, test_findings = run_test_audit(root, files, run, chosen.test_seconds)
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
    if before is not None and sprawl == "pass" and not chosen.trust_sprawl_receipt:
        write_stable_receipt(
            root, before, tree_fingerprint(root, run, deadline), test_status
        )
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
        f"{item.severity} {item.source} {item.identity}: {item.detail}"
        for item in report.findings
    )
    return "\n".join(lines)


def report_payload(report: Report) -> dict[str, object]:
    """The JSON object ``check-worker --json`` prints."""
    return {
        "passed": report.passed,
        "sprawl": report.sprawl,
        "test_audit": report.test_audit,
        "changed_files": list(report.changed_files),
        "findings": [asdict(item) for item in report.findings],
    }


def stop_reason(
    cwd: str,
    environ: Mapping[str, str],
    *,
    run: CommandRunner = default_run,
) -> str:
    """Block text for an opted-in Stop, or empty when the audit passes."""
    deadline = STOP_DEADLINE.get()
    runner = deadline_runner(run, deadline)
    if not _opted_in(cwd, environ, runner):
        return ""
    root = git_root(cwd, runner)
    if root is None:
        return (
            "Pre-brief audit failed. The worktree could not be resolved. "
            "Run `agent-ops check-worker` before filing a completion brief."
        )
    from agent_ops.prebrief_receipt import receipt_sprawl_passes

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
        "check-worker", help="audit Sprawl, tests, and install receipts"
    )
    _ = check.add_argument("--root", default="", help="worktree to audit")
    _ = check.add_argument("--json", dest="json_out", action="store_true")


def cmd_args(
    args: object, cwd: str, *, verify: Callable[[Path, str, str], str], enforce: bool
) -> int:
    """Run the audit and save a Sprawl receipt."""
    root_arg: object = getattr(args, "root", "")
    root = Path(cwd) / (root_arg if isinstance(root_arg, str) else "")
    json_out = getattr(args, "json_out", False) is True
    if not root.is_dir():
        print(f"No directory {root}.", file=sys.stderr)
        return 2
    checkout = git_root(str(root.resolve()), default_run)
    if checkout is None:
        print(f"Could not resolve the worktree for {root}.", file=sys.stderr)
        return 1
    report = audit(checkout, AuditOptions(save_receipt=True))
    sha = (git_stdout(checkout, ("rev-parse", "HEAD"), default_run) or "").strip()
    base = merge_base(checkout, default_run, sha) if sha else None
    detail = (
        "could not resolve the worktree merge base"
        if base is None
        else verify(checkout, sha, base)
    )
    if detail:
        receipt = Finding(
            "receipts", "fail" if enforce else "warn", "verification-receipt", detail
        )
        report = replace(
            report,
            passed=report.passed and not enforce,
            findings=(*report.findings, receipt),
        )
    text = (
        json.dumps(report_payload(report), indent=2)
        if json_out
        else format_text(report)
    )
    print(text)
    return 0 if report.passed else 1
