"""Command line for repository maintenance checks."""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from .http import UrllibClient
from .paths import Roots, config_path, default_roots
from .service import (
    RunOptions,
    StateRejected,
    acknowledge,
    config_files,
    dumps_reports,
    load_config_file,
    read_status,
    run_repo,
)
from .store import dump_state

if TYPE_CHECKING:
    import argparse

    from .core import MaintenanceConfig
    from .http import HttpClient
    from .service import RepoReport
    from .store import FindingRecord


def configure_parser(parser: argparse.ArgumentParser) -> None:
    """Register ``agent-ops maintenance`` subcommands."""
    sub = parser.add_subparsers(dest="maintenance_command", required=True)
    run = sub.add_parser("run", help="check configured repositories")
    choice = run.add_mutually_exclusive_group(required=True)
    choice.add_argument("--all", dest="all_repos", action="store_true")
    choice.add_argument("--repo")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--json", dest="json_out", action="store_true")
    status = sub.add_parser("status", help="print stored maintenance state")
    status.add_argument("--repo", required=True)
    status.add_argument("--json", dest="json_out", action="store_true")
    ack = sub.add_parser("ack", help="record review of one finding revision")
    ack.add_argument("--repo", required=True)
    ack.add_argument("--finding", required=True)
    ack.add_argument("--revision", required=True)


def cmd_args(
    args: argparse.Namespace,
    *,
    http: HttpClient | None = None,
    now: datetime | None = None,
    roots: Roots | None = None,
) -> int:
    """Run one maintenance command and return its exit code."""
    client = UrllibClient() if http is None else http
    moment = datetime.now(UTC) if now is None else now
    home = default_roots() if roots is None else roots
    try:
        return _command(args, http=client, now=moment, roots=home)
    except (ValueError, StateRejected) as exc:
        sys.stderr.write(f"agent-ops: {exc}\n")
        return 2


def _command(
    args: argparse.Namespace,
    *,
    http: HttpClient,
    now: datetime,
    roots: Roots,
) -> int:
    command = getattr(args, "maintenance_command", None)
    if command == "run":
        return _run(args, http=http, now=now, roots=roots)
    if command == "status":
        return _status(args, roots=roots)
    if command == "ack":
        return _ack(args, roots=roots)
    raise ValueError("maintenance needs run, status, or ack")


def _run(
    args: argparse.Namespace,
    *,
    http: HttpClient,
    now: datetime,
    roots: Roots,
) -> int:
    configs = _configs(args, roots)
    reports = tuple(
        run_repo(
            config,
            RunOptions(
                roots=roots,
                http=http,
                token=_token(),
                now=now,
                dry_run=bool(getattr(args, "dry_run", False)),
            ),
        )
        for config in configs
    )
    if bool(getattr(args, "json_out", False)):
        sys.stdout.write(dumps_reports(reports))
    else:
        _write_human(reports)
    return 0


def _configs(args: argparse.Namespace, roots: Roots) -> tuple[MaintenanceConfig, ...]:
    if bool(getattr(args, "all_repos", False)):
        return tuple(load_config_file(path) for path in config_files(roots))
    repo = getattr(args, "repo", None)
    if not isinstance(repo, str) or not repo:
        raise ValueError("maintenance run needs --repo or --all")
    return (load_config_file(config_path(roots, repo)),)


def _status(args: argparse.Namespace, *, roots: Roots) -> int:
    if not bool(getattr(args, "json_out", False)):
        raise ValueError("maintenance status needs --json")
    repo = _repo(args)
    sys.stdout.write(dump_state(read_status(repo, roots=roots)))
    return 0


def _ack(args: argparse.Namespace, *, roots: Roots) -> int:
    finding = getattr(args, "finding", None)
    revision = getattr(args, "revision", None)
    if not isinstance(finding, str) or not isinstance(revision, str):
        raise ValueError("maintenance ack needs --finding and --revision")
    record = acknowledge(_repo(args), finding, revision, roots=roots)
    sys.stdout.write(_ack_text(record))
    return 0


def _repo(args: argparse.Namespace) -> str:
    repo = getattr(args, "repo", None)
    if not isinstance(repo, str) or not repo:
        raise ValueError("maintenance needs --repo")
    return repo


def _token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None


def _write_human(reports: tuple[RepoReport, ...]) -> None:
    for report in reports:
        sha = report.sha or "-"
        sys.stdout.write(f"{report.repo_id} sha={sha}\n")
        for item in report.findings:
            label = "action" if item.actionable else "report"
            sys.stdout.write(f"{label} {item.kind} {item.subject} {item.status}\n")


def _ack_text(record: FindingRecord) -> str:
    payload = {
        "actionable": record.actionable,
        "evidence_ref": record.evidence_ref,
        "kind": record.kind,
        "revision": record.revision,
        "status": record.status,
        "subject": record.subject,
    }
    return json.dumps(payload, indent=1, sort_keys=True) + "\n"
