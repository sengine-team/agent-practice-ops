"""Read local archive refs without fetching, checking out or retiring work."""

from __future__ import annotations

import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_LIMIT = 128
_INTERVAL = 86_400  # The garden timer runs once a day.
_ORIGIN = "refs/remotes/origin/master"


def _git(repo: Path, deadline: float, *args: str) -> str:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    result = subprocess.run(
        ["git", "--no-replace-objects", "--no-optional-locks", "-C", str(repo), *args],
        env={
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
        check=True,
        capture_output=True,
        text=True,
        timeout=min(10, remaining),
    )
    return result.stdout.strip()


def _archive_verdict(repo: Path, deadline: float, tip: str, origin: str) -> str:
    if not origin or not time.monotonic() < deadline:
        return "unknown"
    try:
        _ = _git(repo, deadline, "merge-base", "--is-ancestor", tip, origin)
    except subprocess.CalledProcessError as exc:
        return "review" if exc.returncode == 1 else "unknown"
    return "landed"


def _unpushed(repo: Path, deadline: float) -> list[str]:
    """Report a master whose oldest first-parent commit off origin is a day old."""
    try:
        local = ("config", "--type=bool", "--default=false", "--get")
        if _git(repo, deadline, *local, "agent-ops.localOnly") == "true":
            return []
        ahead = f"{_ORIGIN}..refs/heads/master"
        times = _git(repo, deadline, "log", "--first-parent", "--format=%ct", ahead)
    except (OSError, subprocess.SubprocessError):
        return []  # No master, no origin or no answer: nothing to compare.
    ages = [time.time() - int(line) for line in times.splitlines()]
    if not ages or max(ages) < _INTERVAL:
        return []
    count = len(ages)
    return [f"unpushed ({repo.name}) master is {count} commits ahead for over a day"]


def _scan(repo: Path, deadline: float) -> list[str]:
    return [*_unpushed(repo, deadline), *_archives(repo, deadline)]


def _archives(repo: Path, deadline: float) -> list[str]:
    try:
        refs = _git(
            repo,
            deadline,
            "for-each-ref",
            f"--count={_LIMIT + 1}",
            "--format=%(objectname) %(refname)",
            "refs/archive/",
        ).splitlines()
        if not refs:
            return []
        try:
            origin = _git(
                repo, deadline, "rev-parse", "--verify", _ORIGIN + "^{commit}"
            )
        except subprocess.CalledProcessError:
            origin = ""
        landed = 0
        rows: list[str] = []
        for line in refs[:_LIMIT]:
            tip, ref = line.split(" ", 1)
            verdict = _archive_verdict(repo, deadline, tip, origin)
            if verdict == "landed":
                landed += 1
                continue
            rows.append(f"archive {verdict} ({repo.name}) {ref} {tip}")
        if len(refs) > _LIMIT:
            rows.append(f"archive incomplete ({repo.name}) first {_LIMIT} refs only")
        return [
            f"archives ({repo.name}) local origin/master {origin or 'unknown'}, {landed} ancestors, {len(refs[:_LIMIT]) - landed} need review",
            *rows,
        ]
    except (ValueError, OSError, subprocess.SubprocessError):
        return [f"archive incomplete ({repo.name}) unable to inspect local refs"]


def inventory(repos: Mapping[Path, str], grouped: dict[str, list[str]]) -> list[str]:
    """Scan each common Git directory once. Only ancestry proves landing here."""
    deadline = time.monotonic() + 30
    groups: dict[Path, tuple[Path, set[str]]] = {}
    findings: list[str] = []
    for repo, owner in repos.items():
        try:
            common = Path(
                _git(
                    repo,
                    deadline,
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-common-dir",
                )
            ).resolve()
        except (ValueError, OSError, subprocess.SubprocessError):
            findings.append(f"archive incomplete ({repo.name}) no local Git inventory")
            continue
        groups.setdefault(common, (repo, set()))[1].add(owner)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [
            (
                repo,
                owners,
                pool.submit(_scan, repo, deadline) if len(owners) == 1 else None,
            )
            for repo, owners in groups.values()
        ]
        for repo, owners, job in jobs:
            rows = (
                job.result()
                if job
                else [f"archive incomplete ({repo.name}) ambiguous ownership"]
            )
            if rows:
                findings.extend(rows)
                for owner in owners:
                    grouped.setdefault(owner, []).extend(rows)
    return findings
