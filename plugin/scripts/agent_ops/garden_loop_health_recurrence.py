"""Count distinct repair commits by exact path or explicit failure signature."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_FIX = re.compile(
    r"^(?:fix(?:es|ed)?|bugfix|repair)(?:\([^)]*\))?(?:[ :]|$)", re.IGNORECASE
)
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}")
_FORMAT = (
    "%x00%H%x00%s%x00%(trailers:key=Garden-Failure,valueonly,separator=%x1f)"
    "%x00%(trailers:key=Garden-Incident,valueonly,separator=%x1f)"
)
# Bound memory and runtime: a long upstream-style history once drove Garden past
# its 5-minute unit timeout at 43 GB. Older repairs are out of scope for review.
HISTORY_LIMIT = 500
SHOWN_REVISIONS = 10
FINDINGS_PER_REPO = 50
type Git = Callable[[Sequence[str]], tuple[int, str]]


class Reset(NamedTuple):
    key: str
    commit: str
    review: str


class Repair(NamedTuple):
    revision: str
    subject: str
    signatures: str
    incidents: str
    paths: tuple[str, ...]

    def class_keys(self) -> tuple[str, ...]:
        if self.signatures:
            return tuple(f"failure:{key}" for key in identifiers(self.signatures))
        return (
            tuple(f"path:{path}" for path in self.paths)
            if _FIX.match(self.subject)
            else ()
        )


def identifiers(field: str) -> tuple[str, ...]:
    return tuple(sorted({key for key in field.split("\x1f") if _KEY.fullmatch(key)}))


def _repairs(output: str) -> Iterator[Repair]:
    fields = iter(output.split("\0"))
    _ = next(fields, "")
    while _SHA.fullmatch(revision := next(fields, "")):
        subject, signatures, incidents = (next(fields, "") for _ in range(3))
        paths: list[str] = []
        for path in fields:
            if not path:
                break
            paths.append(path.removeprefix("\n") if not paths else path)
        yield Repair(revision, subject, signatures, incidents, tuple(paths))


def _reset_matches(reset: Reset, commit: Repair) -> bool:
    if not commit.paths:
        return False
    if reset.key.startswith("path:"):
        return reset.key.removeprefix("path:") in commit.paths
    return reset.key.startswith("failure:") and bool(
        identifiers(reset.key.removeprefix("failure:"))
    )


def _reviewed_history(
    repo: Path, commits: dict[str, Repair], reviews: Sequence[Reset], git: Git
) -> tuple[dict[str, list[str]], dict[str, set[str]], list[str]]:
    resets: dict[str, list[str]] = defaultdict(list)
    excluded: dict[str, set[str]] = defaultdict(set)
    gaps: list[str] = []
    for row in reviews:
        if (commit := commits.get(row.commit)) is None or not _reset_matches(
            row, commit
        ):
            gaps.append(f"{repo}: could not verify structural review {row.review}")
            continue
        status, ancestors = git(
            ("rev-list", f"--max-count={HISTORY_LIMIT}", row.commit, "--")
        )
        if status or row.commit not in ancestors.splitlines():
            gaps.append(
                f"{repo}: ancestry unavailable for structural review {row.review}"
            )
            continue
        resets[row.key].append(row.review)
        excluded[row.key].update(ancestors.splitlines())
    return resets, excluded, gaps


def _class_finding(repo: Path, key: str, repairs: Sequence[Repair]) -> str:
    ordered = sorted(row.revision for row in repairs)
    shown = ordered[:SHOWN_REVISIONS]
    if extra := len(ordered) - len(shown):
        shown.append(f"+{extra} more")
    revisions = ", ".join(shown)
    incidents = sorted({i for row in repairs for i in identifiers(row.incidents)})
    evidence = f"commits {revisions}"
    if incidents:
        evidence += f"; incidents {', '.join(incidents)}"
    return f"{str(repo)!r} {key!r} | {evidence}"


def _class_lines(
    repo: Path, output: str, reviews: Sequence[Reset], git: Git
) -> tuple[list[str], list[str]]:
    commits = {row.revision: row for row in _repairs(output)}
    grouped: dict[str, list[Repair]] = defaultdict(list)
    for row in commits.values():
        for key in row.class_keys():
            grouped[key].append(row)
    resets, excluded, gaps = _reviewed_history(repo, commits, reviews, git)
    if len(commits) >= HISTORY_LIMIT:
        gaps.append(
            f"{repo}: repair history limited to the last {HISTORY_LIMIT} commits"
        )
    findings: list[tuple[int, str]] = []
    for key, repairs in sorted(grouped.items()):
        active = [row for row in repairs if row.revision not in excluded[key]]
        prior = sorted(row.revision for row in repairs if row.revision in excluded[key])
        if prior:
            history = ", ".join(prior)
            sources = ", ".join(sorted(resets[key]))
            gaps.append(f"{repo} {key}: prior repairs {history}; reviewed by {sources}")
        if len(active) >= 3:
            findings.append((len(active), _class_finding(repo, key, active)))
    findings.sort(key=lambda item: -item[0])
    if (dropped := len(findings) - FINDINGS_PER_REPO) > 0:
        gaps.append(f"{repo}: {dropped} smaller repair classes omitted")
    return [line for _, line in findings[:FINDINGS_PER_REPO]], gaps


def scan_recurrence(
    repo: Path, reviews: Sequence[Reset], git: Git
) -> tuple[list[str], list[str]]:
    """Return current findings and coverage or preserved review history."""
    if not (repo / ".git").exists():
        return [], [f"{repo}: Git checkout unavailable"]
    status, shallow = git(("rev-parse", "--is-shallow-repository"))
    code, output = git(
        (
            "log",
            "--no-merges",
            f"--max-count={HISTORY_LIMIT}",
            f"--format={_FORMAT}",
            "--name-only",
            "-z",
            "HEAD",
            "--",
        )
    )
    if status or code or shallow.strip() not in {"true", "false"}:
        return [], [f"{repo}: Git repair history unavailable"]
    findings, notes = _class_lines(repo, output, reviews, git)
    if shallow.strip() == "true":
        notes.append(f"{repo}: shallow Git history; repair counts are lower bounds")
    return findings, notes
