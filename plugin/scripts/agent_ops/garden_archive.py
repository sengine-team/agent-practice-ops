"""Read local archive refs without fetching, checking out or retiring work."""

from __future__ import annotations

import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

_LIMIT = 128
_INTERVAL = 86_400  # The garden timer runs once a day.
_REMOTE = "refs/remotes/origin/"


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


def _default_branch(repo: Path, deadline: float) -> str:
    """The branch ``origin/HEAD`` names, or master when it names none."""
    head = ("for-each-ref", "--format=%(symref)", _REMOTE + "HEAD")
    return _git(repo, deadline, *head).removeprefix(_REMOTE) or "master"


def _unpushed(
    repo: Path, deadline: float, key: str, found: dict[str, str | None]
) -> list[str]:
    """Report a default branch a day behind origin; record it, or that it is clean."""
    try:
        local = ("config", "--type=bool", "--default=false", "--get")
        if _git(repo, deadline, *local, "agent-ops.localOnly") == "true":
            found[key] = None
            return []
        branch = _default_branch(repo, deadline)
        ahead = f"{_REMOTE}{branch}..refs/heads/{branch}"
        times = _git(repo, deadline, "log", "--first-parent", "--format=%ct", ahead)
    except (OSError, subprocess.SubprocessError):
        return []  # No branch, no origin or no answer: neither behind nor clean.
    ages = [time.time() - int(line) for line in times.splitlines()]
    if max(ages, default=0) < _INTERVAL:
        found[key] = None
        return []
    row = f"unpushed ({repo.name}) {branch} is {len(ages)} commits ahead of origin; oldest unpushed commit is over a day old"
    found[key] = row
    return [row]


def _key(repo: Path, common: Path, skip: Callable[[Path], bool]) -> str | None:
    return None if skip(repo) or skip(common.parent) else str(common)


def _scan(
    repo: Path, deadline: float, key: str | None, found: dict[str, str | None]
) -> list[str]:
    unpushed = _unpushed(repo, deadline, key, found) if key else []
    return [*unpushed, *_archives(repo, deadline)]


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
        branch = _default_branch(repo, deadline)
        try:
            tip = f"{_REMOTE}{branch}^{{commit}}"
            origin = _git(repo, deadline, "rev-parse", "--verify", tip)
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
            f"archives ({repo.name}) local origin/{branch} {origin or 'unknown'}, {landed} ancestors, {len(refs[:_LIMIT]) - landed} need review",
            *rows,
        ]
    except (ValueError, OSError, subprocess.SubprocessError):
        return [f"archive incomplete ({repo.name}) unable to inspect local refs"]


def inventory(
    repos: Mapping[Path, str],
    grouped: dict[str, list[str]],
    unpushed: dict[str, str | None] | None = None,
    skip: Callable[[Path], bool] = lambda _: False,
) -> list[str]:
    """Scan each Git directory once; ``unpushed`` maps each to its row, or None."""
    found: dict[str, str | None] = {} if unpushed is None else unpushed
    deadline = time.monotonic() + 30
    groups: dict[Path, tuple[Path, set[str]]] = {}
    findings: list[str] = []
    for repo, owner in repos.items():
        try:
            find = ("rev-parse", "--path-format=absolute", "--git-common-dir")
            common = Path(_git(repo, deadline, *find)).resolve()
        except (ValueError, OSError, subprocess.SubprocessError):
            findings.append(f"archive incomplete ({repo.name}) no local Git inventory")
            continue
        groups.setdefault(common, (repo, set()))[1].add(owner)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [
            (
                repo,
                owners,
                pool.submit(
                    _scan,
                    repo,
                    deadline,
                    _key(repo, common, skip),
                    found,
                )
                if len(owners) == 1
                else None,
            )
            for common, (repo, owners) in groups.items()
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
