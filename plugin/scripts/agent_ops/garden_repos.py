"""Read repository checks and Sprawl handoff candidates."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    divisions,
    divisions_match,
    garden_docs,
    garden_loop_health,
    garden_report,
    garden_sprawl,
    sprawl_approvals,
)
from agent_ops.commands import deadline_runner, make_runner
from agent_ops.garden_sprawl import CHECK_SECONDS
from agent_ops.garden_sprawl import sprawl_seconds as sprawl_seconds
from agent_ops.projects_root import main_checkout

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from agent_ops import briefs
    from agent_ops.commands import CommandResult
    from agent_ops.garden_scan import GardenScope


_SPRAWL_FAIL_RE = re.compile(r"(\d+)\s+fail,\s+(\d+)\s+warn")
# Base repo-scan budget for small passes (fits agent-garden.service
# TimeoutStartSec with headroom for `agent-ops clean`). Larger fleets scale
# with repo count so later repos are not starved with TIMED_OUT.
REPO_SCAN_SECONDS = 180.0
PER_REPO_SCAN_SECONDS = 15.0
type CheckRunner = Callable[[Sequence[str], Path | None], CommandResult]


def repo_scan_budget(repo_count: int) -> float:
    """Return the shared repo-scan budget in seconds for ``repo_count`` repos."""
    return max(REPO_SCAN_SECONDS, repo_count * PER_REPO_SCAN_SECONDS)


class RepoScan(NamedTuple):
    findings: list[str]
    sprawl_json: str | None = None


def repo_inbox_owners(divs: Mapping[str, divisions.Division]) -> dict[str, str]:
    """Map former standalone queue names to uniquely configured repo owners."""
    owners: dict[str, set[str]] = {}
    for div in divs.values():
        for repo in div.repos:
            owners.setdefault(repo.name, set()).add(div.name)
    return {
        queue: next(iter(matches))
        for queue, matches in owners.items()
        if len(matches) == 1
        and ":" not in queue
        and queue != divisions.OVERSEE_DIVISION
        and divisions.find_desk(queue, divs) is None
    }


def default_exec(argv: Sequence[str], cwd: Path | None) -> CommandResult:
    """Invoke a subprocess command, passing repo-root flags for Sprawl and Docs."""
    program, *args = argv
    if cwd is not None and program == "agent-practice-sprawl":
        args = [*args, "--root", str(cwd)]
        return make_runner(
            program,
            seconds=sprawl_seconds(cwd),
            env=sprawl_approvals.check_env(cwd, cwd),
            inherit_env=False,
        )(args)
    if cwd is not None and program == "agent-practice-docs":
        args = [*args, "--repo", str(cwd)]
    return make_runner(program, seconds=CHECK_SECONDS)(args)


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


def scan_repo(repo: Path, run: CheckRunner, *, now: float | None = None) -> RepoScan:
    """Run read-only Sprawl, Docs, and commit doc-drift checks on ``repo``."""
    scan = (
        check_sprawl(repo, run)
        if (repo / "agent-practice-sprawl.toml").is_file()
        else RepoScan([])
    )
    scan.findings.extend(garden_docs.scan_repo_docs(repo, run, now=now))
    return scan


class RepoFindings(NamedTuple):
    repo: Path
    owners: set[str]
    intake_owner: str
    findings: list[str]
    debt: garden_sprawl.RefactorHandoff | str | None


def collect_repos(
    scope: GardenScope,
    exec_fn: CheckRunner,
) -> Iterator[RepoFindings]:
    """Read repository checks and any in-scope Sprawl debt."""
    exec_fn = deadline_runner(
        exec_fn,
        time.monotonic() + repo_scan_budget(len(scope.repos)),
        label="garden repo budget",
    )
    for repo, owners, owner, scan in garden_report.scan_grouped(
        scope.repos, scope.loaded, lambda repo: scan_repo(repo, exec_fn, now=scope.now)
    ):
        debt: garden_sprawl.RefactorHandoff | str | None = None
        if owner in scope.loaded and (scope.allowed is None or owner in scope.allowed):
            try:
                debt = garden_sprawl.refactor_handoff(
                    repo,
                    today=datetime.fromtimestamp(scope.now, UTC).date(),
                    check_json=scan.sprawl_json,
                    canonical=_checkout(repo),
                    keep_cleared=True,
                )
            except (OSError, ValueError) as exc:
                debt = f"{repo.name}: could not read Sprawl debt ({exc})"
        yield RepoFindings(repo, owners, owner, scan.findings, debt)


def _checkout(repo: Path) -> Path:
    return main_checkout(repo) or repo.resolve()


def _registered_repos(scope: GardenScope) -> set[Path]:
    return {
        repo
        for div in scope.loaded.values()
        if scope.allowed is None or div.name in scope.allowed
        for repo in div.repos
    }


def scan_repairs(
    scope: GardenScope,
    run: CheckRunner,
    reports: Sequence[briefs.Brief],
    *,
    explicit: bool,
) -> tuple[list[str], dict[str, list[str]]]:
    reviews = garden_loop_health.reset_reviews(reports, scope.now, _checkout)
    findings: list[str] = []
    notes: dict[str, list[str]] = defaultdict(list)
    excluded: set[Path]
    try:
        excluded = garden_report.recurrence_exclusions()
    except (OSError, ValueError) as exc:
        excluded = set()
        owner = scope.target.name if scope.target else divisions.OVERSEE_DIVISION
        notes[owner].append(f"Recurrence exclusions unavailable ({exc})")
    candidates = set(scope.repos)
    if not explicit:
        candidates.update(_registered_repos(scope))
    repos = {
        checkout
        for repo in candidates
        if repo not in excluded
        and not garden_report.is_upstream(repo)
        and (checkout := _checkout(repo)) not in excluded
        and not garden_report.is_upstream(checkout)
    }
    for repo in sorted(repos):
        owner = divisions_match.resolve_division(repo, scope.loaded).name
        if scope.allowed is not None and owner not in scope.allowed:
            continue

        def git(args: Sequence[str], checkout: Path = repo) -> tuple[int, str]:
            result = run(["git", "-C", str(checkout), *args], checkout)
            return result.returncode, result.stdout

        classes, coverage = garden_loop_health.scan_recurrence(
            repo, reviews.get((owner, repo), ()), git
        )
        findings.extend(f"{REPAIR_PREFIX}{owner}] {line}" for line in classes)
        notes[owner].extend(coverage)
    return findings, notes


REPAIR_PREFIX = "Class-Level Architecture Finding ["
