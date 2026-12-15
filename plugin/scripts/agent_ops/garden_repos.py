"""Report and queue the refactor work discovered by a Garden Sprawl check."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    divisions,
    garden_report,
    garden_sprawl,
    wake,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult


def _collect(
    repo: Path,
    check_json: str | None,
    *,
    division: str,
    now: float,
    preview: bool,
) -> list[str]:
    """File stable handoff receipts and report detection or filing errors."""
    try:
        debts = garden_sprawl.refactor_handoffs(
            repo,
            division=division,
            today=datetime.fromtimestamp(now, UTC).date(),
            check_json=check_json,
        )
    except (OSError, ValueError) as exc:
        return [f"{repo.name}: could not read Sprawl debt ({exc})"]
    found: list[str] = []
    for debt in debts:
        title = f"[{debt.priority} priority] {debt.title}"
        if not preview:
            try:
                item = wake.queue_handoff(
                    wake.HandoffInput(
                        division=debt.division,
                        repo=debt.repo,
                        title=title,
                        message=(
                            f"{debt.message} Verify that the debt still applies, then "
                            "plan and execute an authorized bounded refactor."
                        ),
                        priority=debt.priority,
                    ),
                    now=now,
                    receipt=debt.dedup_key,
                )
            except (OSError, ValueError) as exc:
                found.append(f"{repo.name}: could not queue {title} ({exc})")
                continue
            if item.done is not None:
                continue
        state = "intake candidate" if preview else "intake"
        found.append(
            f"{repo.name}: Sprawl {state} for {division}: {title} ({debt.dedup_key})"
        )
    return found


_SPRAWL_FAIL_RE = re.compile(r"(\d+)\s+fail,\s+(\d+)\s+warn")
type CheckRunner = Callable[[Sequence[str], Path | None], CommandResult]


class RepoScan(NamedTuple):
    findings: list[str]
    sprawl_json: str | None = None


def check_sprawl(repo: Path, run: CheckRunner) -> RepoScan:
    result = run(
        ["agent-practice-sprawl", "check", "--no-update", "--format", "json"], repo
    )
    try:
        rows = garden_sprawl.check_findings(result.stdout)
    except ValueError:
        match = _SPRAWL_FAIL_RE.search(result.stdout + "\n" + result.stderr)
        if match is None:
            return RepoScan(
                [f"{repo.name}: Sprawl check unavailable (exit {result.returncode})"]
            )
        fails, warns = map(int, match.groups())
        report = None
    else:
        fails = sum(row.get("severity") == "fail" for row in rows)
        warns = sum(row.get("severity") == "warn" for row in rows)
        report = result.stdout
    items = [f"{repo.name}: sprawl {fails} fail, {warns} warn"] if fails else []
    return RepoScan(items, report)


@dataclass(frozen=True)
class IntakePolicy:
    now: float
    allowed: frozenset[str] | None
    dry_run: bool


def scan_repos(
    target_repos: tuple[Path, ...],
    loaded: dict[str, divisions.Division],
    scan_one: Callable[[Path], RepoScan],
    policy: IntakePolicy,
) -> tuple[list[str], dict[str, list[str]]]:
    """Collect Garden findings and file refactor work within the current scope."""
    repo_found: list[str] = []
    by_div: dict[str, list[str]] = {}
    preview = policy.dry_run or divisions.require_orchestrator(os.environ) is not None
    for repo, owners, scan in garden_report.scan_grouped(
        target_repos, loaded, scan_one
    ):
        repo_found.extend(scan.findings)
        for owner in sorted(owners):
            intake = (
                _collect(
                    repo,
                    scan.sprawl_json,
                    division=owner,
                    now=policy.now,
                    preview=preview,
                )
                if owner in loaded
                and (policy.allowed is None or owner in policy.allowed)
                else []
            )
            repo_found.extend(intake)
            if scan.findings or intake:
                by_div.setdefault(owner, []).extend([*scan.findings, *intake])
    return repo_found, by_div
